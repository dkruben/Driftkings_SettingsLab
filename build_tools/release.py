"""Release manager: the single operator entry point for one stable or beta release.

  status  <version>                       read-only: what exists, the next step, and what blocks it.
  prepare <version>                       point release data at the version (stable: promote_release prepare;
                                          beta: the same for the beta channel). Tracked files change; commit them.
  build   <version> --target T            unsigned build plus the artifact suite. A valid unsigned build of this
                                          commit and target is reused, never rebuilt.
  sign    <version> [--confirm PHRASE]    offline signing. Prepares the candidate, signs only after the owner passes
                                          the printed phrase, then finalizes and promotes the signed folder.
  verify  <version>                       read-only: release and inventory signatures, artifacts and manifest.
  validate <version> [--run-suites] [--k2]
                                          drafts the validation record under build/validation/<version>/: identity,
                                          CI and signature evidence, suite evidence bound to the candidate commit,
                                          regional build and input evidence, and the K2 row. Valid evidence for the
                                          exact candidate is reused; --run-suites runs missing suites and --k2 runs
                                          the isolated K2 executor. Regional decisions, the K2 state and the final
                                          decision stay for the owner; validate never approves.
  publish <version> [--approved | --confirm TOKEN]
                                          preview by default: never public. The preview prints the owner review and,
                                          for a stable release whose record is complete, dispatches the protected
                                          promotion gate once (a dispatch is never an approval). --approved executes
                                          a stable publication authorized by a fresh stable-release environment
                                          approval of this exact candidate; the approval is checked again right
                                          before the release is made public. The legacy stable --confirm TOKEN still
                                          requires the same approval. A beta is not published here: status and
                                          publish print the publish_release.py command that publishes it.
  resume  <version> [--target T] [--confirm X] [--approved]
                                          runs the next local step that needs no authorization (build, signing
                                          preparation, finalization) and reconciles drafts. It never publishes
                                          unless --approved (stable) is passed.

The existing tools stay operational and remain the implementation: promote_release.py, sign_candidate.py,
sign_release.py, publish_release.py. State under build/release_state is advisory: every decision is re-derived from
files, signatures, GitHub and approvals. Mutating commands hold the repository lock and the version lock.
"""
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import publish_release as publisher  # noqa: E402
from build_tools import promote_release as promotion  # noqa: E402
from build_tools import release_state as state_store  # noqa: E402
from build_tools import k2_validation  # noqa: E402
from build_tools import sign_candidate  # noqa: E402
from build_tools import validation_record  # noqa: E402
from build_tools.compiler import sync_release_version, version_contract  # noqa: E402
from build_tools.package_tools import sha  # noqa: E402
from build_tools.publication_state import CANDIDATE_FROZEN, candidate_state  # noqa: E402
from build_tools.validate_build_data import read_json, report_target, target_spec  # noqa: E402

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
    (the stable authorization policy, asset verification, publication) is the existing promotion code.

    authorize replaces the GitHub approval read in tests only; production uses promote_release's policy."""
    def __init__(self, remote, tag, commit, persist, authorize=None):
        super(ManagedContext, self).__init__()
        self.remote, self.tag, self.commit, self.persist = remote, tag, commit, persist
        self.authorize = authorize

    def stable_authorization(self, version, commit, inventory_digest, record_sha256):
        if self.authorize is not None:
            return self.authorize()
        return super(ManagedContext, self).stable_authorization(version, commit, inventory_digest, record_sha256)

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
    """The approved environment run for this exact build (read-only). Stable: the full protected authorization."""
    if check.get('gate'):
        return check['gate'](version, facts)
    if facts['channel'] == 'stable':
        try:
            result = authorization(remote, facts)
        except ReleaseError as error:
            facts['approvalError'] = str(error)
            return None
        if result['status'] != 'approved':
            facts['approvalError'] = 'approval %s: %s' % (result['status'], result.get('reason', '-'))
        return result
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


# ------------------------------------------------------------------------------- stable publication authorization

GATE_PATH = promotion.GATE_PATH
GATE_VALIDATE_JOB = promotion.GATE_VALIDATE_JOB
APPROVAL_WINDOW = promotion.APPROVAL_WINDOW
DISPATCH_GRACE = 15 * 60             # a dispatched gate run may take this long to appear in the listing


def gate_title(facts):
    """The direct-route run-name: route, version, artifact commit, full inventory digest, full record digest."""
    return promotion.direct_gate_title(facts['version'], facts['commit'], facts['artifactsDigest'],
                                       facts['recordSha256'])


def authorization(remote, facts, now=None):
    """promote_release.stable_authorization for the observed candidate; unreadable evidence raises ReleaseError."""
    try:
        return promotion.stable_authorization(_GateContext(remote), facts['version'], facts['commit'],
                                              facts['artifactsDigest'], facts['recordSha256'], now)
    except ValueError as error:
        raise ReleaseError(str(error))


def authorize(remote, facts, check, now=None):
    """The exact, fresh protected approval, or ReleaseError. check['gate'] replaces GitHub in tests."""
    if facts['decision'] != 'APPROVED':
        raise ReleaseError('The validation record is not APPROVED; publication refuses')
    result = check['gate'](facts['version'], facts) if check.get('gate') else authorization(remote, facts, now)
    try:
        return promotion.require_authorized(result, facts['version'])
    except ValueError as error:
        raise ReleaseError(str(error))


def default_dispatch(repository, inputs):
    """Dispatch the protected promotion gate on main. A dispatch requests an approval; it never grants one."""
    with tempfile.TemporaryDirectory(prefix='dk-gate-') as folder:
        body = Path(folder) / 'dispatch.json'
        body.write_text(json.dumps(dict(ref=promotion.STABLE_BRANCH, inputs=inputs)), encoding='utf-8')
        subprocess.run(['gh', 'api', '-X', 'POST', 'repos/%s/actions/workflows/%s/dispatches'
                        % (repository, promotion.GATE_WORKFLOW), '--input', str(body)],
                       cwd=str(ROOT), check=True, stdout=subprocess.DEVNULL)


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


def beta_publication(facts):
    """The beta (prerelease) publication command. promote_release.py --beta is the beta-to-stable route, so a beta
    itself is published by publish_release.py: signed build, APPROVED record, clean checkout at the build commit,
    green CI and an unused tag. It refuses stable releases."""
    folder = Path(facts['folder'] or '.')
    try:
        folder = folder.relative_to(ROOT)
    except ValueError:
        pass
    return ('beta publication (owner): python -B build_tools/publish_release.py %s --approval %s --publish --live '
            '(from a clean checkout of the built commit %s, passing a copy of the approved record kept outside the '
            'tracked tree; preview without --publish; add --prerelease-k2-pending only with the documented K2 '
            'exception)' % (folder.as_posix(), Path(facts['recordPath'] or 'docs/releases/%s-validation.md'
                                                    % facts['version']).as_posix(), (facts['commit'] or '-')[:12]))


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
    stable = facts['channel'] == 'stable'
    if not stable:
        return 'manual', beta_publication(facts)
    if not (facts['approval'] and facts['approval'].get('status') == 'approved'):
        if stable:
            status = (facts['approval'] or {}).get('status', 'missing')
            if status == 'pending':
                return 'manual', 'approval: approve the pending promotion gate run in stable-release (owner action)'
            return 'publish-preview', ('publish %s: owner review and protected approval request (approval %s)'
                                       % (version, status))
        return 'manual', ('approval: dispatch promotion-gate.yml with request_approval and approve it in '
                          'stable-release (owner action)')
    if stable:
        return 'publish', 'publish %s --approved%s' % (version, ' (recovers the existing draft)'
                                                       if facts['drafts'] else '')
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


def _publish(facts, confirm, remote, persist, say, approved=False, check=None):
    """Preview (never public) unless execution intent is given: --approved (stable) or the token.

    A stable publication always needs the fresh protected approval of this exact candidate, whichever flag is
    used, and it is checked again immediately before the draft is made public. Beta keeps the token semantics.
    """
    check = check or {}
    token = publication_token(facts)
    if facts['published']:
        say('%s is already published; nothing to do.' % facts['tag'])
        return False
    if not (facts['folderExists'] and facts['signed'] and facts['verified']):
        raise ReleaseError('The candidate is not finalized, signed and verified; publication refuses. %s'
                           % next_step(facts)[1])
    stable = facts['channel'] == 'stable'
    if approved and not stable:
        raise ReleaseError('--approved applies to stable releases; ' + beta_publication(facts))
    if not stable:
        # promote_release.run_publish --beta is the beta-to-stable route and always refuses a beta commit, so the
        # release manager never calls it for a beta: it hands the publication to publish_release.py.
        if confirm is not None:
            raise ReleaseError('The release manager does not publish betas; ' + beta_publication(facts))
        say(beta_publication(facts))
        return False
    if confirm is not None and confirm != token:
        raise ReleaseError('--confirm must be exactly %s' % token)
    execute = approved or confirm is not None
    if stable and execute:
        authorize(remote, facts, check)   # early refusal; promote_release.run_publish enforces it again, twice
    elif execute and not (facts['approval'] and facts['approval'].get('status') == 'approved'):
        # Defence in depth: promote_release.run_publish enforces the same gate, but a draft is never created without it.
        raise ReleaseError('No approved environment run for this build; publication refuses. %s'
                           % next_step(facts)[1])
    args = argparse.Namespace(
        stable=facts['version'] if stable else None, beta=None if stable else facts['version'],
        record=str(ROOT / facts['recordPath']) if stable and facts['recordPath'] else None,
        commit=facts['commit'], target=facts['target'], confirm=token if execute else None,
        waive_environment_review=False)
    context = ManagedContext(remote, facts['tag'], facts['commit'], persist,
                             (lambda: check['gate'](facts['version'], facts)) if check.get('gate') else None)
    guarded(promotion.run_publish, context, args)
    if execute:
        say('Published %s from %s.' % (facts['tag'], facts['commit'][:12]))
    return execute


def owner_review(facts, remote=None):
    """One consolidated view for the owner's final review, from the committed record and the validation draft."""
    lines = ['Owner review for %s (%s)' % (facts['version'], facts['channel']),
             'Candidate: commit %s, package %s, inventory %s' % (facts['commit'], facts['wotmodSha256'],
                                                                 facts['inventorySha256'])]
    record_text = None
    if facts['recordPath']:
        record_text = (ROOT / facts['recordPath']).read_text(encoding='utf-8')
        lines.append('Validation record: %s (sha256 %s), decision %s' % (facts['recordPath'], facts['recordSha256'],
                                                                         facts['decision']))
        try:
            tables = validation_record.parse(record_text)
            lines.append('Regions: ' + '; '.join('%s %s' % (row[0], row[1]) for row in tables['Regiões']))
            lines.append('Automated: ' + '; '.join('%s %s' % (row[0], row[2]) for row in tables['Testes automáticos']))
            lines.append('Known issues: ' + ('; '.join('%s %s %s' % (row[0], row[1], row[2])
                                                       for row in tables['Problemas conhecidos']) or 'none'))
        except (ValueError, KeyError, IndexError) as error:
            lines.append('Record cannot be parsed: %s' % error)
    else:
        lines.append('Validation record: none committed')
    summary = VALIDATION_ROOT / facts['version'] / 'validation-summary.json'
    if summary.is_file():
        data = json.loads(summary.read_text(encoding='utf-8'))
        lines.append('K2 evidence: %s' % (data.get('k2') or {}).get('text', '-'))
        impact = data.get('impact') or {}
        if impact:
            lines.append('Change impact: %s' % impact.get('summary', '-'))
    lines.append('Known limitations: ' + ' '.join(OWNER_LIMITATIONS))
    problems = []
    if record_text is not None:
        try:
            validation_record.evaluate(record_text, facts['version'], facts['version'], facts['commit'],
                                       impact=record_impact(facts, remote=remote))
        except ValueError as error:
            problems = [str(error)]
    lines.append('Decisions still required: ' + ('; '.join(problems) if problems else
                                                  ('none' if record_text is not None else 'the validation record')))
    approval = facts['approval'] or {}
    lines.append('Protected approval: %s%s' % (approval.get('status', 'missing'),
                                               (' (%s)' % approval['run']) if approval.get('run') else ''))
    return '\n'.join(lines), (record_text is not None and not problems)


def _request_approval(facts, remote, dispatch, say, recent):
    """Dispatch the protected gate once for a complete record; never when a matching run waits or is approved."""
    status = (facts['approval'] or {}).get('status')
    title = gate_title(facts)
    if status in ('approved', 'pending'):
        say('Protected approval is %s; no gate dispatch.' % status)
        return None
    if recent is not None and recent.get('title') == title and time.time() - recent.get('at', 0) < DISPATCH_GRACE:
        say('A gate run for this candidate was dispatched at %s and may not be listed yet; no second dispatch.'
            % time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(recent['at'])))
        return None
    if facts['approvalError'] and status is None:
        say('Protected approval cannot be read (%s); no gate dispatch.' % facts['approvalError'])
        return None
    text = (ROOT / facts['recordPath']).read_text(encoding='utf-8')
    inputs = dict(route='direct', version=facts['version'], stable_commit=facts['commit'],
                  artifacts_digest=facts['artifactsDigest'], record_digest=facts['recordSha256'], record=text,
                  request_approval='true')
    dispatch(remote.repository, inputs)
    say('Dispatched %s for %s. Approve it in %s; then run: publish %s --approved'
        % (promotion.GATE_WORKFLOW, title, promotion.GATE_ENVIRONMENT, facts['version']))
    return dict(title=title, at=time.time())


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


def command_publish(version, confirm=None, remote=None, verifiers=None, say=print, approved=False, dispatch=None):
    """Preview (default), or publication with explicit intent: --approved (stable) or --confirm TOKEN.

    The stable preview prints the owner review and, when the committed record evaluates clean, dispatches the
    protected promotion gate once. The dispatch is recorded in the advisory state to avoid a duplicate."""
    remote = remote_or_default(remote)
    check = dict(verifiers or {})
    notes = []
    with locked(version):
        facts = observe(version, remote, verifiers)
        executed = _publish(facts, confirm, remote, persist_operation(version, identity_of(facts), notes), say,
                            approved=approved, check=check)
        if not executed and facts['channel'] == 'stable' and not facts['published'] and facts['verified']:
            review, complete = owner_review(facts, remote)
            say(review)
            if complete:
                status, data = state_store.read_state(version)
                recent = (data or {}).get('gateDispatch') if status == 'ok' else None
                sent = _request_approval(facts, remote, dispatch or default_dispatch, say, recent)
                if sent is not None:
                    update_state(version, identity_of(facts), lambda state: state.update(gateDispatch=sent), notes)
            else:
                say('Gate not dispatched: complete the validation decisions first.')
        save_observation(version, observe(version, remote, verifiers), notes)
    return 0


def command_resume(version, remote=None, verifiers=None, confirm=None, target=None, say=print, approved=False):
    """Run the next steps that need no authorization, one at a time, re-observing after each.

    Stops before signing (needs the printed phrase), publication and owner steps. It never publishes unless the
    execution intent is explicit: --approved (stable, with the fresh protected approval) or the token (beta).
    It never dispatches the promotion gate.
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
                persist = persist_operation(version, identity_of(facts), notes)
                if approved and kind == 'publish':
                    _publish(facts, None, remote, persist, say, approved=True, check=dict(verifiers or {}))
                    ran.append('publish')
                elif confirm is not None and confirm == publication_token(facts):
                    _publish(facts, confirm, remote, persist, say, check=dict(verifiers or {}))
                    ran.append('publish')
                else:
                    _publish(facts, None, remote, persist, say, check=dict(verifiers or {}))
                    ran.append('publish preview')
                    if approved:
                        say('--approved: no fresh protected approval of this candidate yet; nothing was published.')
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


VALIDATION_ROOT = ROOT / 'build' / 'validation'
SUITES = (   # automatic rows backed by a suite; each runs only with --run-suites, at the candidate commit
    ('auto.build', ('tests/run_python.py', '--suite', 'build')),
    ('auto.runtime', ('tests/run_python.py', '--suite', 'runtime')),
    ('auto.frontend', ('npm', '--prefix', 'build_tools/javascript', 'test')),
    ('auto.artifacts', ('tests/run_python.py', '--suite', 'artifacts', '--wotmod', '{wotmod}')),
)
SUITE_SCHEMA = 1
OWNER_LIMITATIONS = (
    'Automatic rows prove only what they name, at the candidate commit and tree; a PASS here is not a game test.',
    'Regional rows carry build, source and installed-client input evidence only; every regional decision stays '
    'PENDING for the owner. Runtime verification and waivers are never inferred.',
    'K2 is isolated only: no live discovery from the client, no in-game update, no interruption during partial '
    'replacement, no reversal after replacement; the game is never started.',
)


def _cell(text):
    """One table cell: a line break or a pipe would break the record table."""
    return ' '.join(str(text).replace('|', '/').split())[:600] or '-'


def _git(*args):
    return subprocess.run(['git'] + list(args), cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True).stdout.strip()


def _git_checked(*args):
    """git output, raising on failure (the impact classifier then applies the full policy)."""
    return subprocess.run(['git'] + list(args), cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, universal_newlines=True, encoding='utf-8').stdout


def record_impact(facts, run_git=None, published=None, remote=None):
    """Change impact of this candidate against the previous published stable release; None when unknown (full
    policy). published(tag) defaults to a GitHub read of the release of that tag."""
    if not facts.get('commit'):
        return None
    if published is None:
        remote = remote_or_default(remote)
        published = promotion.published_stable(remote.query, remote.repository)
    return validation_record.change_impact(facts['version'], facts['commit'], run_git or _git_checked, published)


def checkout_identity():
    """(commit, tree, clean) of the checkout the suites would run in.

    Clean means no tracked change and no untracked file: an untracked module or test is outside the tree hash but
    can still be imported or collected by a suite, so its presence makes the result unattributable to the commit.
    """
    return (_git('rev-parse', 'HEAD'), _git('rev-parse', 'HEAD^{tree}'),
            _git('status', '--porcelain', '--untracked-files=all') == '')


def _blob(commit, path):
    """Blob id of a tracked file at a commit, or None when the commit does not contain it."""
    if not commit:
        return None
    completed = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', '%s:%s' % (commit, path)], cwd=str(ROOT),
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    return (completed.stdout.strip() or None) if completed.returncode == 0 else None


def run_command(argv):
    """Default suite runner: (exit code, combined output)."""
    resolved = shutil.which(argv[0]) or argv[0]
    completed = subprocess.run([resolved] + list(argv[1:]), cwd=str(ROOT), stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, universal_newlines=True, errors='replace')
    return completed.returncode, completed.stdout


def _signed_build_report(facts):
    """The candidate build report, only when the signed inventory lists exactly these bytes."""
    folder = Path(facts['folder'])
    if not (facts['signed'] and facts['verified'] and (folder / 'build-report.json').is_file()):
        return None
    try:
        if k2_validation.read_inventory(folder).get('build-report.json') != sha(folder / 'build-report.json'):
            return None
        return json.loads((folder / 'build-report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _suite_binding(name, command, facts, checkout):
    commit, tree, _ = checkout
    binding = dict(check=name, command=list(command), commit=commit, tree=tree, candidateCommit=facts['commit'])
    if name == 'auto.artifacts':
        binding['wotmodSha256'] = facts['wotmodSha256']
    return binding


def _suite_row(name, record, folder):
    """PASS only for exit 0 with a recognised test summary; FAIL for a recorded failure."""
    summary = record.get('summary') or 'no test summary'
    text = 'exit %s; %s; commit %s; tree %s; evidence=%s' % (
        record['exitCode'], summary, record['commit'][:12], record['tree'][:12],
        (folder / ('%s.json' % name)).relative_to(ROOT).as_posix() if str(folder).startswith(str(ROOT))
        else str(folder / ('%s.json' % name)))
    if record['exitCode'] == 0 and record.get('summary'):
        return validation_record.PASS, _cell(text)
    if record['exitCode'] == 0:   # exit 0 without a test summary proves nothing about the suite
        return validation_record.NOT_TESTED, _cell('unrecognised output: ' + text)
    return validation_record.FAIL, _cell(text)


def summary_of(output):
    """The unittest or node summary line; None when the output carries no recognisable result."""
    lines = [line.strip() for line in (output or '').splitlines()]
    ran = [line for line in lines if re.match(r'\ARan \d+ tests? in ', line)]
    if ran and any(re.match(r'\A(OK|FAILED)\b', line) for line in lines):
        verdict = [line for line in lines if re.match(r'\A(OK|FAILED)\b', line)][-1]
        return '%s, %s' % (ran[-1].split(' in ')[0], verdict)
    passed = [line for line in lines if re.match(r'\AFrontend suites executed: [1-9]\d*\Z', line)]
    return passed[-1] if passed else None


def _suites(facts, run_suites, suite_runner, python, folder, checkout):
    """Automatic suite rows from evidence bound to the candidate commit, tree, command and package digest.

    Existing evidence with the same binding is reused; other evidence is stale and ignored. Suites run only with
    --run-suites, and only when the checkout is the candidate commit with no tracked changes.
    """
    results, notes, references = {}, [], {}
    commit, tree, clean = checkout
    package = Path(facts['folder']) / 'driftkings.wotmod'
    for name, template in SUITES:
        command = tuple(str(package) if part == '{wotmod}' else part for part in template)
        binding = _suite_binding(name, command, facts, checkout)
        path = folder / ('%s.json' % name)
        stored = None
        if path.is_file():
            try:
                stored = json.loads(path.read_text(encoding='utf-8'))
            except ValueError:
                stored = None
        reusable = (stored is not None and stored.get('schema') == SUITE_SCHEMA and
                    {key: stored.get(key) for key in binding} == binding and
                    stored.get('outputSha256') == hashlib.sha256((stored.get('outputTail') or '').encode('utf-8')).hexdigest())
        if reusable and not run_suites:
            results[name] = _suite_row(name, stored, folder)
            references[name] = dict(path=str(path), status=results[name][0], reused=True)
            continue
        if not run_suites:
            if stored is not None:
                notes.append('%s evidence is stale for this candidate or checkout; ignored' % name)
            continue
        if commit != facts['commit'] or not clean:
            results[name] = (validation_record.NOT_TESTED, _cell(
                'not run: checkout %s%s is not the candidate commit %s' % (
                    commit[:12], '' if clean else ' with tracked changes or untracked files',
                    (facts['commit'] or '-')[:12])))
            continue
        if name == 'auto.artifacts' and (not package.is_file() or sha(package) != facts['wotmodSha256']):
            results[name] = (validation_record.NOT_TESTED, 'not run: candidate package missing or changed')
            continue
        argv = list(command) if command[0] == 'npm' else [python, '-B'] + list(command)
        code, output = suite_runner(argv)
        if name == 'auto.artifacts' and sha(package) != facts['wotmodSha256']:
            code, output = 'package-changed', (output or '') + '\ncandidate package changed during the suite'
        tail = '\n'.join((output or '').splitlines()[-40:])
        record = dict(binding, schema=SUITE_SCHEMA, exitCode=code, summary=summary_of(output), outputTail=tail,
                      outputSha256=hashlib.sha256(tail.encode('utf-8')).hexdigest(),
                      finishedAt=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        results[name] = _suite_row(name, record, folder)
        references[name] = dict(path=str(path), status=results[name][0], reused=False)
    return results, notes, references


def _automated(facts, ci_query):
    """CI and signature rows: only real results. Anything not established stays NOT TESTED."""
    results = {}
    if facts['commit'] is None:
        results['auto.ci'] = (validation_record.NOT_TESTED, 'no build report: commit unknown')
    else:
        try:
            urls = publisher.require_green_ci(_repository(), facts['commit'], query=ci_query or publisher.github_json)
            results['auto.ci'] = (validation_record.PASS, _cell('newest push run green for commit %s: %s' % (
                facts['commit'][:12], ' '.join(urls))))
        except ValueError as error:
            results['auto.ci'] = (validation_record.FAIL, _cell(error))
        except (OSError, subprocess.SubprocessError) as error:
            results['auto.ci'] = (validation_record.NOT_TESTED, _cell('GitHub unavailable: %s' % error))
    if facts['signed'] and facts['verified']:
        results['auto.signature'] = (validation_record.PASS, _cell(
            'release.json.sig and SHA256SUMS.txt.sig verified with TRUSTED_KEYS; package %s; inventory %s' % (
                facts['wotmodSha256'], facts['inventorySha256'])))
    elif facts['signatureError'] or facts['verifyError']:
        results['auto.signature'] = (validation_record.FAIL, _cell(facts['signatureError'] or facts['verifyError']))
    return results


def validation_game(config, facts, report):
    '''Resolve the validation version without crediting unsigned source evidence.'''
    if report and 'source_client' in report:
        return report_target(config, report)['game_version']
    name = (report or {}).get('target') or facts.get('target')
    if not name:
        return (report or {}).get('gameVersion', config['game']['version'])
    selected = target_spec(config, name)
    if selected['development_only']:
        raise ReleaseError('Development-only target cannot be released: ' + name)
    game = selected['game_version']
    if report and report.get('gameVersion', game) != game:
        raise ReleaseError('Build report target mismatch: gameVersion')
    return game


def _regions(facts, game, report):
    """Regional build and compatibility evidence from trusted inputs; decisions are never set here.

    Inputs: the tracked build configuration (targets per realm), the build report the signed inventory lists, and
    the per-target inputs documents as they exist at the candidate commit (cited with their blob id). Only the
    signed build report is bound to the candidate, so only that evidence carries the candidate digest; an inputs
    document is cited as unbound technical evidence whose currency the owner must confirm. Nothing here sets a
    decision or a PASS.
    """
    config = read_json(ROOT / 'build_data/build_config.json')
    builds, evidence = {}, {}
    for region in validation_record.record_regions(game):
        targets = sorted((name, item['build']) for name, item in config.get('targets', {}).items()
                         if item.get('realm') == region and target_spec(config, name)['game_version'] == game)
        pieces = []
        source = (report or {}).get('source_client') or {}
        if targets:
            text = ', '.join('#%s' % build for _, build in targets)
            if source.get('realm') == region and source.get('revision'):
                text += ' / revisão %s' % source['revision']
            builds[region] = text
        if report and report.get('realm') == region and source.get('realm') == region:
            pieces.append('[automated build, bound to package %s] candidate built for %s from %s #%s sources '
                          '(signed build report)' % (facts['wotmodSha256'], report.get('target'), region,
                                                    source.get('build')))
        elif report and region in (report.get('evidence_realms', report.get('runtime_realms')) or ()):
            pieces.append('[automated build] %s listed in the signed input evidence (no gameplay claim)' % region)
        for name, _ in targets:
            relative = '%s/%s-%s-inputs.md' % (validation_record.RECORD_FOLDER, game, name)
            blob = _blob(facts['commit'], relative)
            if blob:
                pieces.append('[source / installed-client inputs, not bound to this candidate; owner confirms '
                              'currency] %s at %s blob %s' % (relative, facts['commit'][:12], blob[:12]))
        if not pieces:
            pieces.append('NOT TESTED: no build or input evidence')
        pieces.append('Decision: owner; runtime NOT TESTED')
        evidence[region] = _cell('; '.join(pieces))
    return builds, evidence


def _k2(facts, run_k2, execute, verify, folder):
    """The K2 row and its evidence reference. The state stays OPEN until the owner decides."""
    reference = dict(path=str(folder / k2_validation.RESULT_NAME))
    result, reason = verify(folder, facts['folder'])
    if result is None and run_k2:
        try:
            execute(facts['folder'], folder, _repository())
        except (k2_validation.K2Error, OSError, subprocess.SubprocessError) as error:
            reference.update(status='not tested', reason=str(error))
            return _cell('NOT TESTED: K2 could not run: %s' % error), reference
        result, reason = verify(folder, facts['folder'])
        reused = False
    else:
        reused = result is not None
    if result is None:
        reference.update(status='not tested' if reason == 'no K2 evidence' else 'refused', reason=reason)
        hint = '' if run_k2 else ' Run validate with --k2.'
        return _cell('%s: %s.%s' % ('NOT TESTED' if reason == 'no K2 evidence' else 'REFUSED', reason, hint)), reference
    reference.update(status='verified', reason=reason, reused=reused, run=result['run'],
                     sha256=sha(folder / k2_validation.RESULT_NAME))
    phases = '; '.join('%s passed' % item['phase'] for item in result['phases'])
    text = ('Isolated K2 evidence %s: %s -> %s; %s; helper %s from v%s. %s. Scope: %s. Owner sets FIXED after '
            'review.' % (reason, result['previous']['version'], facts['version'], phases,
                         result['helper']['sha256'][:16], result['previous']['version'],
                         'Reused' if reused else 'New run', k2_validation.SCOPE))
    return _cell(text), reference


def impact_notes(impact):
    """In-game row notes from the change impact. Notes only guide: every result stays NOT TESTED."""
    if impact is None:
        return {name: 'Impact unknown: full policy' for name in validation_record.ALL_ROWS}
    targeted = set(impact['targetedRows'])
    text = ', '.join(impact['categories']) or 'no change'
    return {name: ('Targeted by change impact (%s)' % text if name in targeted else
                   'Not targeted by change impact (%s); evaluator rules unchanged' % text)
            for name in validation_record.ALL_ROWS}


def _write_draft(facts, automated, k2_text, game, regions, impact=None):
    """Render and evaluate the draft. Returns (record text, problems): the decision is PENDING, so problems remain."""
    target = facts['version'] if facts['channel'] == 'stable' else validation_record.stable_target(facts['version'])
    issues = (('K2', 'BLOCKER', 'OPEN', 'updater.check, updater.apply', k2_text),)
    builds, evidence = regions
    text = validation_record.render(facts['version'], target, facts['commit'] or '<commit-completo>', game,
                                    facts['wotmodSha256'] or '<sha256-do-driftkings.wotmod>', automated=automated,
                                    region_builds=builds, region_evidence=evidence, issues=issues,
                                    notes=impact_notes(impact))
    try:
        validation_record.evaluate(text, facts['version'], target, facts['commit'], impact=impact)
        problems = []
    except ValueError as error:
        problems = [line for line in str(error).split('\n') if line.strip()] or [str(error)]
    return text, problems


def command_validate(version, verifiers=None, run_suites=False, run_k2=False, ci_query=None, suite_runner=None,
                     python=sys.executable, k2_execute=None, k2_verify=None, checkout=None, say=print,
                     impact_git=None, impact_published=None):
    """Draft the validation record of one candidate under build/validation/<version>. Approves nothing.

    Reuses suite and K2 evidence bound to this exact candidate; runs missing suites only with run_suites and K2
    only with run_k2. Evidence references are recorded in the advisory release state.
    """
    notes = []
    with locked(version):
        facts = observe(version, None, verifiers)
        if not facts['folderExists']:
            raise ReleaseError('No promoted candidate for %s: run build and sign first' % version)
        config = read_json(ROOT / 'build_data/build_config.json')
        report = _signed_build_report(facts)
        game = validation_game(config, facts, report)
        folder = VALIDATION_ROOT / version
        automated = _automated(facts, ci_query)
        suites, suite_notes, suite_refs = _suites(facts, run_suites, suite_runner or run_command, python,
                                                  folder / 'suites', checkout or checkout_identity())
        automated.update(suites)
        notes.extend(suite_notes)
        k2_text, k2_ref = _k2(facts, run_k2, k2_execute or k2_validation.execute,
                              k2_verify or k2_validation.verify_evidence, folder / 'k2')
        regions = _regions(facts, game, report)
        impact = record_impact(facts, impact_git, impact_published)
        text, problems = _write_draft(facts, automated, k2_text, game, regions, impact)
        folder.mkdir(parents=True, exist_ok=True)
        record = folder / 'validation-record.md'
        record.write_text(text, encoding='utf-8')
        digest = promotion.record_digest(text)
        summary = dict(version=version, channel=facts['channel'], identity=identity_of(facts), recordSha256=digest,
                       automated={name: list(item) for name, item in automated.items()}, suites=suite_refs,
                       k2=dict(k2_ref, text=k2_text), regions=regions[1], problems=problems, notes=notes,
                       impact=impact or dict(summary='unknown: no previous stable release or unreadable history; '
                                                     'full policy applies'),
                       generatedAt=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
        (folder / 'validation-summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False) + '\n',
                                                       encoding='utf-8')

        def mutate(state):
            state['evidence'] = dict(validationDraft=dict(path=str(record), sha256=digest),
                                     suites=suite_refs, k2=k2_ref, observedAt=summary['generatedAt'])
        update_state(version, identity_of(facts), mutate, notes)
    say(owner_summary(version, facts, automated, k2_text, problems, record, regions[1], notes, impact))
    return 0


def owner_summary(version, facts, automated, k2_text, problems, record, regions, notes=(), impact=None):
    names = [name for name, _ in validation_record.AUTOMATED]
    rows = ['%s %s' % (name, automated.get(name, (validation_record.NOT_TESTED, ''))[0]) for name in names]
    not_run = [name for name in names
               if automated.get(name, (validation_record.NOT_TESTED,))[0] != validation_record.PASS]
    suites_pending = any(name in not_run for name, _ in SUITES)
    k2_pending = not k2_text.startswith('Isolated K2 evidence')
    if suites_pending:
        action = 'check out the candidate commit, then validate %s --run-suites' % version
    elif k2_pending:
        action = 'validate %s --k2 (isolated K2 against the previous stable)' % version
    else:
        action = ('owner: fill the in-game results and regional decisions in the draft, set the K2 state, then copy '
                  'it to docs/releases after review')
    lines = ['Validation draft for %s (%s)' % (version, facts['channel']),
             'Identity: version %s, commit %s, package %s, inventory %s' % (
                 version, (facts['commit'] or '-')[:12], (facts['wotmodSha256'] or '-')[:16],
                 (facts['inventorySha256'] or '-')[:16]),
             'Automated: ' + '; '.join(rows),
             'Regional (decisions PENDING): ' + '; '.join('%s: %s' % item for item in sorted(regions.items())),
             'K2: ' + k2_text,
             'Change impact: ' + (impact['summary'] + '; targeted rows: %d of %d; regional: %s; negative tests: %s'
                                  % (len(impact['targetedRows']), len(validation_record.ALL_ROWS), impact['regional'],
                                     'required' if impact['negativeTests'] else 'not required')
                                  if impact else 'unknown; full policy applies'),
             'Not performed: ' + (', '.join(not_run) or 'none') + '; every in-game row (owner).',
             'Known limitations: ' + ' '.join(OWNER_LIMITATIONS),
             'Owner decisions: each regional decision, the K2 state, waivers, and the final decision. '
             'The draft holds PENDING.',
             'Open problems: ' + ('; '.join(problems) if problems else 'none'),
             'Draft: ' + str(record),
             'Next action: ' + action]
    lines.extend('note: ' + note for note in notes)
    return '\n'.join(lines)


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
    publish.add_argument('--confirm', help='legacy stable token <tag>@<inventory digest>; still needs the fresh protected approval')
    publish.add_argument('--approved', action='store_true',
                         help='stable: publish with the fresh protected approval of this exact candidate')
    validate = commands.add_parser('validate', help='draft the validation record; approves nothing')
    validate.add_argument('version')
    validate.add_argument('--run-suites', action='store_true',
                          help='run automatic suites that have no valid evidence (candidate commit checked out)')
    validate.add_argument('--k2', action='store_true', help='run isolated K2 when no valid evidence exists')
    resume = commands.add_parser('resume', help='run the next local step; stop at owner steps')
    resume.add_argument('version')
    resume.add_argument('--target', help='needed when the next step is a build')
    resume.add_argument('--confirm', help='the phrase for signing or the token for publication, when it is the next step')
    resume.add_argument('--approved', action='store_true',
                        help='stable: continue into an authorized publication when it is the next step')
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
        if args.command == 'validate':
            return command_validate(args.version, run_suites=args.run_suites, run_k2=args.k2)
        if args.command == 'publish':
            return command_publish(args.version, confirm=args.confirm, approved=args.approved)
        return command_resume(args.version, confirm=args.confirm, target=args.target, approved=args.approved)
    except (ReleaseError, state_store.StateError) as error:
        print('Stopped: %s' % error, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
