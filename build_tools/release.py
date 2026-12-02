"""Release manager: the single operator entry point for one stable or beta release.

  status  <version>                       read-only: what exists, the next step, and what blocks it.
  prepare <version>                       point release data at the version (stable: promote_release prepare;
                                          beta: the same for the beta channel). Tracked files change; commit them.
  build   <version> --target T            unsigned build plus the artifact suite. A valid unsigned build of this
                                          commit and target is reused, never rebuilt.
  sign    <version> [--confirm PHRASE]    offline signing. Prepares the candidate, signs only after the owner passes
                                          the printed phrase, then finalizes and promotes the signed folder.
  verify  <version>                       read-only: release and inventory signatures, artifacts and manifest.
  publish <version> [--confirm TOKEN]     preview by default. With the token: one reconciled draft, full remote asset
                                          verification, then publication through the existing promotion checks.
  resume  <version> [--target T] [--confirm X]
                                          runs the next local step that needs no authorization (build, signing
                                          preparation, finalization). Stops before signing, publication, and owner
                                          steps (validation, environment approval), which need the printed
                                          phrase or token.

The existing tools stay operational and remain the implementation: promote_release.py, sign_candidate.py,
sign_release.py, publish_release.py. State under build/release_state is advisory: every decision is re-derived from
files, signatures, GitHub and approvals. Mutating commands hold the repository lock and the version lock.
"""
import argparse
import contextlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import publish_release as publisher  # noqa: E402
from build_tools import promote_release as promotion  # noqa: E402
from build_tools import release_state as state_store  # noqa: E402
from build_tools import sign_candidate  # noqa: E402
from build_tools.compiler import sync_release_version, version_contract  # noqa: E402
from build_tools.package_tools import sha  # noqa: E402
from build_tools.publication_state import CANDIDATE_FROZEN, candidate_state  # noqa: E402
from build_tools.validate_build_data import read_json  # noqa: E402

STAGES = ('source', 'build', 'signing', 'signature', 'verification', 'validation', 'approval', 'draft', 'publication')
# Transient GitHub read failures: server errors, timeouts and connection problems. Anything else is final.
TRANSIENT_MARKERS = ('HTTP 500', 'HTTP 502', 'HTTP 503', 'HTTP 504', 'timed out', 'Connection', 'EOF', 'TLS',
                     'temporarily unavailable')
RETRY_DELAYS = (1, 2, 4, 8)          # bounded: at most four retries per read
VISIBILITY_DELAYS = (2, 4, 8, 16)    # waiting for a just-created draft to become visible
MAX_AUTOMATIC_STEPS = 6              # resume never loops further than this
DECISION = re.compile(r'(?m)^\| Decisão \| ([^|\n]+?) \|')


class ReleaseError(ValueError):
    """A release precondition failed. The message is shown to the operator unchanged."""


def channel_of(version):
    return 'beta' if version_contract().Version(version).prerelease else 'stable'


def is_transient(error):
    return any(marker in str(error) for marker in TRANSIENT_MARKERS)


def read_github(query, path, missing_ok=False, delays=RETRY_DELAYS, sleep=time.sleep):
    """Read one GitHub document with bounded retries for transient failures only. A 404 is a final answer."""
    attempt = 0
    while True:
        try:
            return query(path, missing_ok) if missing_ok else query(path)
        except ValueError as error:
            if not is_transient(error) or attempt >= len(delays):
                raise
            sleep(delays[attempt])
            attempt += 1


class RemoteReads(object):
    """GitHub access for this module. Every call goes through the bounded reader."""
    def __init__(self, repository, query=None, sleep=time.sleep):
        self.repository = repository
        self.raw = query or publisher.github_json
        self.sleep = sleep

    def query(self, path, missing_ok=False):
        return read_github(self.raw, path, missing_ok=missing_ok, sleep=self.sleep)

    def listed(self, tag):
        return publisher.releases_for_tag(self.repository, tag, lambda path: self.query(path))

    def visible(self, tag, expected_id=None, delays=()):
        """Releases of a tag. With delays, waits for an expected draft that the listing does not show yet.

        The listing and the release-ID endpoint can lag behind each other after creation, so an expected
        ID is also looked up directly; a match there counts once.
        """
        found = []
        for delay in (0,) + tuple(delays):
            if delay:
                self.sleep(delay)
            found = self.listed(tag)
            if expected_id is not None and not any(item['id'] == expected_id for item in found):
                direct = self.query('repos/%s/releases/%s' % (self.repository, expected_id), True)
                if direct is not None and direct.get('tag_name') == tag:
                    found = found + [direct]
            if found and (expected_id is None or any(item['id'] == expected_id for item in found)):
                return found
        return found


def create_draft(remote, tag, commit, create, persist, delays=VISIBILITY_DELAYS):
    """One draft creation. Never blindly retried; the outcome is reconciled with GitHub first.

    create(): performs the single mutating call and raises on failure.
    persist(stage, draft): stores the intent before the call and the draft ID as soon as it is known.
    """
    existing = remote.visible(tag)
    if any(not item['draft'] for item in existing):
        raise ReleaseError('%s is already published; a published release is never recreated or overwritten' % tag)
    if existing:
        raise ReleaseError('%s already has %d draft(s); reuse the one recorded in the state, do not create another'
                           % (tag, len(existing)))
    persist('draft-create-started', None)
    try:
        create()
    except (subprocess.CalledProcessError, ValueError, OSError) as error:
        found = [item for item in remote.visible(tag, delays=delays) if item['draft']
                 and item['target_commitish'] == commit]
        if len(found) == 1:
            persist('draft-created', dict(id=found[0]['id'], tag=tag, targetCommit=commit))
            return found[0]['id']
        persist('draft-create-unknown', None)
        raise ReleaseError('Draft creation outcome is unknown (%s) and no draft was found after waiting. Nothing '
                           'was retried. Run resume to reconcile before any new attempt.' % error)
    found = [item for item in remote.visible(tag, delays=delays) if item['draft'] and item['target_commitish'] == commit]
    if len(found) != 1:
        persist('draft-create-unconfirmed', None)
        raise ReleaseError('Expected exactly one draft of %s on %s after creation; found %d. Nothing is deleted.'
                           % (tag, commit[:12], len(found)))
    persist('draft-created', dict(id=found[0]['id'], tag=tag, targetCommit=commit))
    return found[0]['id']


class ManagedContext(promotion.Context):
    """The existing promotion context, with three changes: GitHub reads use the bounded reader, draft creation is
    reconciled, and every draft operation is recorded in the advisory state before it is attempted. Everything else
    (gate checks, asset verification, publication) is the existing promotion code."""
    def __init__(self, remote, tag, commit, persist):
        super(ManagedContext, self).__init__()
        self.remote, self.tag, self.commit, self.persist = remote, tag, commit, persist

    def query(self, path, missing_ok=False):
        return self.remote.query(path, missing_ok)

    def create_draft(self, command, files, manifest):
        create_draft(self.remote, self.tag, self.commit,
                     lambda: promotion.create_release(command + ['--draft'], files, manifest), self.persist)

    def publish_draft(self, release):
        draft = dict(id=release['id'], tag=self.tag, targetCommit=self.commit)
        self.persist('publish-started', draft)
        super(ManagedContext, self).publish_draft(release)   # a single PATCH; never retried here
        self.persist('publish-acknowledged', draft)


# ---------------------------------------------------------------------------------------------------- observation

def observe(version, remote=None, verifiers=None):
    """Everything that can be established without changing a file or a remote resource.

    verifiers: optional {'prepare', 'signature', 'gate'} callables for tests; the defaults are the existing checks.
    """
    check = dict(verifiers or {})
    channel = channel_of(version)
    tag = 'v' + version
    folder = promotion.release_folder(version)
    facts = dict(version=version, channel=channel, tag=tag, folder=str(folder), folderExists=folder.is_dir(),
                 remoteChecked=remote is not None)
    facts['sourceReady'] = source_ready(version, channel)
    facts['runs'] = find_runs(version)
    facts['run'] = newest_valid_run(facts['runs'])
    facts['signing'] = signing_state(version, channel)
    facts['frozen'] = folder.is_dir() and candidate_state(folder) == CANDIDATE_FROZEN
    report = None
    if (folder / 'build-report.json').is_file():
        report = json.loads((folder / 'build-report.json').read_text(encoding='utf-8'))
    facts['commit'] = report.get('git', {}).get('commit') if report else None
    facts['target'] = report.get('target') if report else None
    facts['inventorySha256'] = sha(folder / 'SHA256SUMS.txt') if (folder / 'SHA256SUMS.txt').is_file() else None
    facts['wotmodSha256'] = sha(folder / 'driftkings.wotmod') if (folder / 'driftkings.wotmod').is_file() else None
    facts['signed'] = False
    facts['signatureError'] = None
    if (folder / 'release.json.sig').is_file():
        try:
            (check.get('signature') or (lambda f: publisher.verify_signature(f, publisher.signature_module())))(folder)
            facts['signed'] = True
        except (ValueError, OSError, KeyError) as error:
            facts['signatureError'] = str(error)
    facts['verified'] = False
    facts['verifyError'] = None
    if facts['signed']:
        try:
            (check.get('prepare') or publisher.prepare)(folder)
            facts['verified'] = True
        except (ValueError, OSError, KeyError, TypeError) as error:
            facts['verifyError'] = str(error)
    record_path = ROOT / promotion.record_location(version)
    facts['recordPath'] = str(record_path.relative_to(ROOT)) if record_path.is_file() else None
    facts['recordSha256'] = None
    facts['decision'] = None
    if record_path.is_file():
        text = record_path.read_text(encoding='utf-8')
        facts['recordSha256'] = promotion.record_digest(text)
        match = DECISION.search(text)
        facts['decision'] = match.group(1).strip() if match else None
    facts['artifactsDigest'] = promotion.artifacts_digest_full(folder) if facts['inventorySha256'] else None
    facts['remoteError'] = None
    facts['drafts'], facts['published'], facts['tagCommit'] = [], [], None
    facts['approval'] = None
    facts['approvalError'] = None
    if remote is not None:
        try:
            listed = remote.listed(tag)
            facts['drafts'] = [dict(id=i['id'], targetCommit=i['target_commitish']) for i in listed if i['draft']]
            facts['published'] = [dict(id=i['id'], targetCommit=i['target_commitish'])
                                  for i in listed if not i['draft']]
            facts['tagCommit'] = _tag_commit(tag)
            if facts['commit'] and facts['artifactsDigest'] and facts['recordSha256'] and facts['decision'] == 'APPROVED':
                facts['approval'] = _gate(remote, version, facts, check)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            facts['remoteError'] = str(error)
    return facts


def source_ready(version, channel):
    try:
        data = read_json(ROOT / 'build_data/release.json')
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return data.get('version') == version and data.get('channel') == channel


def find_runs(version):
    """Run folders whose unsigned evidence names this version, oldest first. Read-only."""
    runs = ROOT / 'build' / 'runs'
    if not runs.is_dir():
        return []
    found = []
    for evidence in sorted(runs.glob('*/evidence/' + sign_candidate.UNSIGNED_EVIDENCE)):
        try:
            meta = read_json(evidence)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if meta.get('version') == version:
            found.append(evidence.parent.parent)
    return found


def newest_valid_run(runs):
    """The newest run that still verifies as an unsigned, complete candidate. Read-only."""
    for run in reversed(runs):
        try:
            candidate = sign_candidate.unsigned_candidate(run)
        except (sign_candidate.Refused, OSError, ValueError, KeyError):
            continue
        return dict(run=str(run), output=str(candidate['output']), commit=candidate['commit'],
                    target=candidate['target'])
    return None


def signing_state(version, channel):
    """Owner signing configuration and the candidate's state in the signing root. Never reads a key's content."""
    key = sign_candidate.settings()['signing_key']
    key_state = 'missing' if not key else ('configured' if Path(key).is_file() else 'not found')
    try:
        root = sign_candidate.signing_root()
    except sign_candidate.Refused as error:
        return dict(status='unconfigured', reason=str(error), root=None, key=key_state)
    path = sign_candidate.manifest_location(root, version, channel)
    if not path.is_file():
        return dict(status='none', root=str(root), path=str(path), key=key_state)
    data = read_json(path)
    return dict(status=data.get('status', 'unknown'), root=str(root), path=str(path), key=key_state, data=data)


def publication_token(facts):
    """What `publish --confirm` must equal: the shared helper promote_release uses for its own check."""
    if not facts['inventorySha256']:
        return None
    return promotion.publication_token(facts['tag'], facts['inventorySha256'])


def sign_phrase(data, version, channel):
    """What `sign --confirm` must equal: the shared helper sign_candidate uses for its own check."""
    return sign_candidate.signing_phrase(version, channel, data['wotmodSha256'])


def _tag_commit(tag):
    result = subprocess.run(['git', 'ls-remote', 'origin', 'refs/tags/' + tag, 'refs/tags/%s^{}' % tag], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode:
        raise OSError('git ls-remote failed: ' + result.stderr.strip())
    lines = [line.split() for line in result.stdout.splitlines() if line.strip()]
    peeled = [line[0] for line in lines if line[1].endswith('^{}')]
    direct = [line[0] for line in lines if not line[1].endswith('^{}')]
    return (peeled or direct or [None])[0]


def _gate(remote, version, facts, check):
    """The approved environment run for this exact build, through the existing gate lookup (read-only)."""
    if check.get('gate'):
        return check['gate'](version, facts)
    try:
        return promotion.find_gate(_GateContext(remote), version, facts['commit'], facts['artifactsDigest'], False,
                                   title=promotion.direct_gate_title(version, facts['commit'], facts['artifactsDigest'],
                                                                     facts['recordSha256']), direct=True)
    except ValueError as error:
        facts['approvalError'] = str(error)
        return None


class _GateContext(object):
    def __init__(self, remote):
        self.repository = remote.repository
        self.query = remote.query


def stage_results(facts):
    """Each stage as done, pending or blocked, with the reason. Blocked stages are reported as blockers."""
    stages = {}
    stages['source'] = (('done', 'release data is %s/%s' % (facts['version'], facts['channel'])) if facts['sourceReady']
                        else ('pending', 'release data is not this version: run prepare'))
    if facts['folderExists']:
        stages['build'] = ('done', facts['folder'])
    elif facts['run']:
        stages['build'] = ('done', facts['run']['run'])
    elif facts['runs']:
        stages['build'] = ('blocked', 'unsigned build evidence does not verify; rebuild')
    else:
        stages['build'] = ('pending', 'no build')
    signing = facts['signing']
    if facts['signed']:
        stages['signing'] = ('done', 'signature present in the promoted folder')
    elif signing['status'] == 'unconfigured':
        stages['signing'] = ('pending', 'not configured: ' + signing['reason'])
    elif signing['status'] == 'prepared':
        stages['signing'] = ('done', 'prepared for offline signing')
    elif signing['status'] == 'signed':
        stages['signing'] = ('done', 'signed in the signing root')
    else:
        stages['signing'] = ('pending', 'not prepared')
    if facts['signed']:
        stages['signature'] = ('done', 'release.json.sig verifies against a trusted key')
    elif facts['signatureError']:
        stages['signature'] = ('blocked', facts['signatureError'])
    else:
        stages['signature'] = ('pending', 'unsigned candidate' if facts['folderExists'] else 'not finalized')
    if facts['verified']:
        stages['verification'] = ('done', 'finalized and promoted; artifacts, checksums and modpack verified')
    elif facts['verifyError']:
        stages['verification'] = ('blocked', facts['verifyError'])
    else:
        stages['verification'] = ('pending', 'requires a signed, finalized candidate')
    if facts['decision'] == 'APPROVED':
        stages['validation'] = ('done', 'record APPROVED, digest %s' % facts['recordSha256'][:16])
    elif facts['recordPath']:
        stages['validation'] = ('blocked', 'record decision is %s' % facts['decision'])
    else:
        stages['validation'] = ('pending', 'no validation record')
    if facts['approval'] and facts['approval'].get('status') == 'approved':
        stages['approval'] = ('done', 'approved by %s' % ', '.join(facts['approval']['approvedBy']))
    elif facts['approvalError']:
        stages['approval'] = ('pending', facts['approvalError'].split('.')[0])
    else:
        stages['approval'] = ('pending', 'promotion-gate approval not checked')
    if facts['drafts']:
        stages['draft'] = ('done', '%d draft(s)' % len(facts['drafts']))
    elif facts['published']:
        stages['draft'] = ('done', 'consumed by the publication')
    else:
        stages['draft'] = ('pending', 'no draft')
    if facts['published']:
        stages['publication'] = ('done', 'published, id %s' % facts['published'][0]['id'])
    else:
        stages['publication'] = ('pending', 'not published')
    return stages


def next_step(facts):
    """(kind, text): the next operation. Kinds: done, manual, build, sign-prepare, sign, finalize, publish-preview,
    publish. Automatic kinds need no authorization; sign and publish need the printed phrase or token."""
    version, tag, token = facts['version'], facts['tag'], publication_token(facts)
    if facts['published']:
        return 'done', 'published; nothing to do'
    if len(facts['drafts']) > 1:
        return 'manual', 'resolve the %d drafts of %s by hand; nothing is deleted' % (len(facts['drafts']), tag)
    if not facts['sourceReady']:
        return 'manual', 'prepare: python -B build_tools/release.py prepare %s, then commit and push' % version
    if not facts['folderExists']:
        status = facts['signing']['status']
        if status == 'signed':
            run, problem = signed_run(facts)
            if run is None:
                return 'manual', 'signed candidate cannot be finalized: %s' % problem
            return 'finalize', 'finalize: promote the signed candidate (automatic)'
        if not facts['run']:
            return 'build', 'build %s --target <configured target>' % version
        if status == 'unconfigured':
            return 'manual', 'configure offline signing: ' + facts['signing']['reason']
        if status == 'none':
            return 'sign-prepare', 'prepare the candidate for offline signing (automatic)'
        if status == 'prepared':
            return 'sign', 'sign %s: owner confirmation with the phrase that sign prints' % version
        return 'manual', 'the signing state is %s; inspect it before continuing' % status
    if not facts['signed']:
        return 'manual', 'the promoted folder is not signed; do not sign over it'
    if not facts['verified']:
        return 'manual', 'verification failed: %s' % (facts['verifyError'] or facts['signatureError'] or 'see status')
    if facts['decision'] != 'APPROVED':
        return 'manual', 'validation: owner approval of the record is required'
    if not (facts['approval'] and facts['approval'].get('status') == 'approved'):
        return 'manual', ('approval: dispatch promotion-gate.yml with request_approval and approve it in '
                          'stable-release (owner action)')
    if not facts['drafts']:
        return 'publish-preview', 'publish preview; then publish --confirm %s' % token
    return 'publish', 'publish %s --confirm %s' % (version, token)


def blockers_and_next(facts, stages):
    blockers = [('%s: %s' % (name, reason)) for name, (kind, reason) in stages.items() if kind == 'blocked']
    if facts['remoteError']:
        blockers.append('GitHub: ' + facts['remoteError'].split('\n')[0])
    if len(facts['drafts']) > 1:
        blockers.append('%d drafts exist for %s; review them manually, nothing is deleted' % (len(facts['drafts']), facts['tag']))
    if facts['published'] and facts['tagCommit'] and facts['published'][0]['targetCommit'] != facts['commit']:
        blockers.append('published release targets another commit')
    kind, text = next_step(facts)
    return blockers, text, kind


def describe_state(status, data, facts):
    if status == 'missing':
        return 'missing (no state yet; derived from files and GitHub only)'
    if status == 'corrupt':
        return 'corrupt (ignored; resume moves it aside)'
    stale = state_store.stale_fields(data, identity_of(facts))
    if stale:
        return 'stale (differs from observed: %s)' % ', '.join(stale)
    return 'ok (updated %s)' % data.get('updatedAt')


def build_report(version, remote, verifiers=None):
    status, data = state_store.read_state(version)
    facts = observe(version, remote, verifiers)
    stages = stage_results(facts)
    blockers, text, kind = blockers_and_next(facts, stages)
    report = dict(version=version, channel=facts['channel'], tag=facts['tag'], commit=facts['commit'],
                  tagCommit=facts['tagCommit'], state=describe_state(status, data, facts),
                  stages={k: dict(status=v[0], detail=v[1]) for k, v in stages.items()},
                  drafts=facts['drafts'], published=facts['published'], blockers=blockers, next=text, nextKind=kind)
    return report, status, data, facts


# ------------------------------------------------------------------------------------------------- advisory state

def identity_of(facts):
    return dict(version=facts['version'], channel=facts['channel'], commit=facts['commit'], target=facts['target'],
                inventorySha256=facts['inventorySha256'], recordSha256=facts['recordSha256'])


def update_state(version, identity, mutate, notes):
    """Load the advisory state (quarantining a corrupt one, replacing a stale one), change it, and write it."""
    status, data = state_store.read_state(version)
    if status == 'corrupt':
        moved = state_store.quarantine(version)
        notes.append('corrupt state moved aside to %s' % (moved.name if moved else 'nothing to move'))
        data = None
    elif status == 'ok':
        stale = state_store.stale_fields(data, identity)
        if stale:
            notes.append('stale state replaced: %s' % ', '.join(stale))
            data = None
    else:
        data = None
    state = data or state_store.new_state(version, identity['channel'], identity['commit'], identity['target'],
                                          identity['inventorySha256'], identity['recordSha256'])
    mutate(state)
    state_store.write_state(version, state)
    return state


def save_observation(version, facts, notes):
    """Record what was observed now: completed stages, the draft, and the next step. Never authorizes anything."""
    def mutate(state):
        state['stages'] = {}
        for name, (kind, detail) in stage_results(facts).items():
            if kind == 'done':
                state_store.record_stage(state, name, dict(detail=detail))
        if facts['drafts']:
            state['draft'] = dict(id=facts['drafts'][0]['id'], tag=facts['tag'],
                                  targetCommit=facts['drafts'][0]['targetCommit'])
        elif facts['remoteChecked'] and state.get('draft') and not facts['published']:
            state['draft']['status'] = 'not visible on GitHub'
            notes.append('recorded draft %s is not visible; nothing is created or deleted' % state['draft']['id'])
        state['next'] = next_step(facts)[1]
    return update_state(version, identity_of(facts), mutate, notes)


def persist_operation(version, identity, notes):
    """The persist callback of ManagedContext: the intent is stored before each draft call, its outcome after."""
    def persist(stage, draft):
        def mutate(state):
            state['operation'] = dict(stage=stage, draft=draft, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
            if draft is not None:
                state['draft'] = draft
        update_state(version, identity, mutate, notes)
    return persist


@contextlib.contextmanager
def locked(version):
    """The repository lock is shared by all versions (one checkout, one build/runs, one signing root); the version
    lock keeps two operations on the same release apart. Both are held for every mutating command."""
    with state_store.OperationLock(state_store.REPOSITORY_LOCK), state_store.OperationLock(version):
        yield


def remote_or_default(remote):
    return remote or RemoteReads(_repository())


def _repository():
    return json.loads((ROOT / 'build_data/release.json').read_text(encoding='utf-8'))['repository']


def guarded(call, *args):
    """Run an existing tool function and report its refusals as release errors."""
    try:
        return call(*args)
    except (sign_candidate.Refused, ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        raise ReleaseError(str(error))


# ------------------------------------------------------------------------------------------------------ operations
# Inside these, no locking happens: the public commands take the locks once, and resume calls them in sequence.

def _build(facts, target, remote, persist, say):
    if not facts['sourceReady']:
        raise ReleaseError('The release data is not %s/%s: run prepare first' % (facts['version'], facts['channel']))
    context = ManagedContext(remote, facts['tag'], None, persist)
    head = guarded(context.git, 'rev-parse', 'HEAD')
    context.commit = head
    run = facts['run']
    if run and run['commit'] == head and run['target'] == target:
        say('Reusing the valid unsigned build %s; nothing was rebuilt.' % run['run'])
        return Path(run['output'])
    channel = facts['channel']
    args = argparse.Namespace(stable=facts['version'] if channel == 'stable' else None,
                              beta=facts['version'] if channel == 'beta' else None,
                              unsigned=True, key=None, target=target, record=None)
    return guarded(promotion.run_build, context, args)


def _sign_prepare(facts, say):
    if not facts['run']:
        raise ReleaseError('No valid unsigned build for %s: run build first' % facts['version'])
    guarded(sign_candidate.prepare, facts['run']['run'], say)


def _sign(facts, confirm, say):
    signing = facts['signing']
    if signing['key'] != 'configured':
        raise ReleaseError('Signing needs the private key on this machine: set signing_key in '
                           'build_data/signing.local.json or DK_SIGNING_KEY (key is %s). Nothing was signed.'
                           % signing['key'])
    candidate = sign_candidate.candidate_location(signing['root'], facts['version'], facts['channel'])
    phrase = []

    def confirmer(expected):
        phrase.append(expected)
        say('Confirmation phrase: ' + expected)
        return confirm == expected
    try:
        sign_candidate.sign(candidate, confirm=confirmer, out=say)
    except sign_candidate.Cancelled:
        raise ReleaseError('Signing needs owner confirmation: pass --confirm "%s". Nothing was signed; the key was not read.'
                           % (phrase[0] if phrase else '?'))
    except (sign_candidate.Refused, OSError, ValueError, KeyError) as error:
        raise ReleaseError(str(error))


def signed_run(facts):
    """(run, problem): the build run the signed candidate came from. Matched on its exact identity from the signing
    manifest: commit, target, WOTMOD digest and inventory digest. No match, or more than one, is a problem; the
    manager never guesses between runs."""
    data = facts['signing'].get('data')
    if not data:
        return None, 'there is no signing manifest for this candidate'
    identity = tuple(data.get(key) for key in ('commit', 'target', 'wotmodSha256', 'inventorySha256'))
    matches = []
    for run in facts['runs']:
        try:
            meta = read_json(run / 'evidence' / sign_candidate.UNSIGNED_EVIDENCE)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if tuple(meta.get(key) for key in ('commit', 'target', 'wotmodSha256', 'inventorySha256')) == identity:
            matches.append(run)
    if not matches:
        return None, 'no build run has the signed candidate\'s identity (commit %s, target %s, WOTMOD %s)' % (
            (data.get('commit') or '?')[:12], data.get('target'), (data.get('wotmodSha256') or '?')[:8])
    if len(matches) > 1:
        return None, 'ambiguous: %d build runs share the signed candidate\'s identity; nothing is chosen' % len(matches)
    return matches[0], None


def _finalize(facts, say):
    run, problem = signed_run(facts)
    if run is None:
        raise ReleaseError('Cannot finalize: ' + problem)
    code = guarded(sign_candidate.finalize, run, say)
    if code:
        raise ReleaseError('Finalization stopped with exit code %s; see the messages above' % code)


def _publish(facts, confirm, remote, persist, say):
    token = publication_token(facts)
    if facts['published']:
        say('%s is already published; nothing to do.' % facts['tag'])
        return
    if not (facts['folderExists'] and facts['signed'] and facts['verified']):
        raise ReleaseError('The candidate is not finalized, signed and verified; publication refuses. %s'
                           % next_step(facts)[1])
    if confirm is not None and confirm != token:
        raise ReleaseError('--confirm must be exactly %s' % token)
    approved = bool(facts['approval'] and facts['approval'].get('status') == 'approved')
    if confirm is not None and not approved:
        # Defence in depth: promote_release.run_publish enforces the same gate, but a draft is never created without it.
        raise ReleaseError('No approved environment run for this build; publication refuses. %s'
                           % next_step(facts)[1])
    stable = facts['channel'] == 'stable'
    args = argparse.Namespace(
        stable=facts['version'] if stable else None, beta=None if stable else facts['version'],
        record=str(ROOT / facts['recordPath']) if stable and facts['recordPath'] else None,
        commit=facts['commit'], target=facts['target'], confirm=confirm, waive_environment_review=False)
    context = ManagedContext(remote, facts['tag'], facts['commit'], persist)
    guarded(promotion.run_publish, context, args)
    if confirm is not None:
        say('Published %s from %s.' % (facts['tag'], facts['commit'][:12]))


# ------------------------------------------------------------------------------------------------------- commands

def command_status(version, output, remote=None, verifiers=None):
    """Read-only. Writes nothing and calls no mutating API."""
    remote = remote_or_default(remote)
    report, _, _, _ = build_report(version, remote, verifiers)
    print(json.dumps(report, indent=2, ensure_ascii=False) if output == 'json' else format_text(report))
    return 1 if report['blockers'] else 0


def command_prepare(version, say=print):
    channel = channel_of(version)
    with locked(version):
        context = promotion.Context()
        if channel == 'stable':
            guarded(promotion.run_prepare, context, argparse.Namespace(stable=version, beta=None))
            return 0
        if guarded(context.git, 'status', '--porcelain'):
            raise ReleaseError('Commit or set aside local changes first')
        sync_release_version(ROOT, read_json(ROOT / 'build_data/release.json'), version, 'beta')
        say('release.json and VERSION now say %s/beta; nothing was committed.' % version)
    return 0


def command_build(version, target, remote=None, verifiers=None, say=print):
    remote = remote_or_default(remote)
    notes = []
    with locked(version):
        facts = observe(version, remote, verifiers)
        folder = _build(facts, target, remote, persist_operation(version, identity_of(facts), notes), say)
        save_observation(version, observe(version, remote, verifiers), notes)
    say('Unsigned candidate ready in %s; its artifact suite passed. Nothing was signed or promoted.' % folder)
    return 0


def command_sign(version, confirm=None, verifiers=None, say=print):
    notes = []
    with locked(version):
        facts = observe(version, None, verifiers)
        if facts['folderExists'] and facts['signed']:
            say('%s is already signed and finalized; nothing was signed again.' % version)
            return 0
        if facts['signing']['status'] == 'unconfigured':
            raise ReleaseError('Offline signing is not configured: ' + facts['signing']['reason'])
        if facts['signing']['status'] == 'none':
            _sign_prepare(facts, say)
            facts = observe(version, None, verifiers)
        if facts['signing']['status'] == 'prepared':
            _sign(facts, confirm, say)
            facts = observe(version, None, verifiers)
        if facts['signing']['status'] == 'signed':
            _finalize(facts, say)
        save_observation(version, observe(version, None, verifiers), notes)
    return 0


def command_verify(version, say=print):
    """Read-only: the release and inventory signatures and the promoted artifacts, checked with the publisher's tools."""
    facts = observe(version)
    if not facts['folderExists']:
        raise ReleaseError('Nothing is finalized for %s; there is nothing to verify' % version)
    folder = Path(facts['folder'])
    module = publisher.signature_module()
    checks = (
        ('release.json signature', lambda: publisher.verify_signature(folder, module)),
        ('SHA256SUMS signature', lambda: publisher.verify_inventory_signature(folder, module)),
        ('artifacts and manifest', lambda: publisher.prepare(folder)),
    )
    failed = 0
    for label, check in checks:
        try:
            check()
            say('%-24s PASS' % label)
        except (ValueError, OSError, KeyError, TypeError) as error:
            failed += 1
            say('%-24s FAIL %s' % (label, error))
    return 1 if failed else 0


def command_publish(version, confirm=None, remote=None, verifiers=None, say=print):
    remote = remote_or_default(remote)
    notes = []
    with locked(version):
        facts = observe(version, remote, verifiers)
        _publish(facts, confirm, remote, persist_operation(version, identity_of(facts), notes), say)
        save_observation(version, observe(version, remote, verifiers), notes)
    return 0


def command_resume(version, remote=None, verifiers=None, confirm=None, target=None, say=print):
    """Run the next steps that need no authorization, one at a time, re-observing after each.

    Stops before signing (needs the printed phrase), publication (needs the printed token) and owner steps.
    """
    remote = remote_or_default(remote)
    notes, ran = [], []
    with locked(version):
        for _ in range(MAX_AUTOMATIC_STEPS):
            facts = observe(version, remote, verifiers)
            kind, text = next_step(facts)
            if kind == 'build':
                if not target:
                    raise ReleaseError('The next step is a local build (%s). Resume with --target <configured target>.'
                                       % text)
                _build(facts, target, remote, persist_operation(version, identity_of(facts), notes), say)
                ran.append('build')
            elif kind == 'sign-prepare':
                _sign_prepare(facts, say)
                ran.append('sign-prepare')
            elif kind == 'sign':
                phrase = sign_phrase(facts['signing']['data'], version, facts['channel'])
                if confirm != phrase:
                    say('Owner step: signing needs --confirm "%s". Stopped without signing.' % phrase)
                    break
                _sign(facts, confirm, say)
                confirm = None
                ran.append('sign')
            elif kind == 'finalize':
                _finalize(facts, say)
                ran.append('finalize')
            elif kind in ('publish', 'publish-preview'):
                if confirm is not None and confirm == publication_token(facts):
                    _publish(facts, confirm, remote, persist_operation(version, identity_of(facts), notes), say)
                    ran.append('publish')
                else:
                    _publish(facts, None, remote, persist_operation(version, identity_of(facts), notes), say)
                    ran.append('publish preview')
                break
            else:
                break
        else:
            say('Stopped after %d automatic steps; resume again to continue.' % MAX_AUTOMATIC_STEPS)
        save_observation(version, observe(version, remote, verifiers), notes)
    report, _, _, _ = build_report(version, remote, verifiers)
    report['notes'] = notes
    say('Ran: ' + (', '.join(ran) if ran else 'nothing (no automatic step is due)'))
    say(format_text(report))
    return 1 if report['blockers'] else 0


def format_text(report):
    lines = ['Release %s (%s)  tag %s' % (report['version'], report['channel'], report['tag']),
             'commit: %s   tag commit: %s' % (report['commit'] or '-', report['tagCommit'] or 'none'),
             'state:  %s' % report['state'], 'stages:']
    for name in STAGES:
        item = report['stages'][name]
        lines.append('  %-12s %-8s %s' % (name, item['status'], item['detail']))
    lines.append('drafts: %s' % (report['drafts'] or 'none'))
    lines.append('published: %s' % (report['published'] or 'none'))
    lines.append('blockers: %s' % ('; '.join(report['blockers']) if report['blockers'] else 'none'))
    lines.append('next: %s' % report['next'])
    for note in report.get('notes', []):
        lines.append('note: ' + note)
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    status = commands.add_parser('status', help='read-only status of one release')
    status.add_argument('version')
    status.add_argument('--format', choices=('text', 'json'), default='text')
    for name, text in (('prepare', 'point release data at the version'),
                       ('verify', 'read-only signature and artifact verification')):
        commands.add_parser(name, help=text).add_argument('version')
    build = commands.add_parser('build', help='unsigned build and artifact suite')
    build.add_argument('version')
    build.add_argument('--target', required=True, help='configured build target, for example na1010')
    sign = commands.add_parser('sign', help='offline signing, then finalization')
    sign.add_argument('version')
    sign.add_argument('--confirm', help='the phrase printed by sign')
    publish = commands.add_parser('publish', help='publication preview, or publication with --confirm')
    publish.add_argument('version')
    publish.add_argument('--confirm', help='<tag>@<inventory digest> printed by the preview')
    resume = commands.add_parser('resume', help='run the next local step; stop at owner steps')
    resume.add_argument('version')
    resume.add_argument('--target', help='needed when the next step is a build')
    resume.add_argument('--confirm', help='the phrase for signing or the token for publication, when it is the next step')
    args = parser.parse_args(argv)
    try:
        state_store.valid_version(args.version)
        if args.command == 'status':
            return command_status(args.version, args.format)
        if args.command == 'prepare':
            return command_prepare(args.version)
        if args.command == 'build':
            return command_build(args.version, args.target)
        if args.command == 'sign':
            return command_sign(args.version, confirm=args.confirm)
        if args.command == 'verify':
            return command_verify(args.version)
        if args.command == 'publish':
            return command_publish(args.version, confirm=args.confirm)
        return command_resume(args.version, confirm=args.confirm, target=args.target)
    except (ReleaseError, state_store.StateError) as error:
        print('Stopped: %s' % error, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
