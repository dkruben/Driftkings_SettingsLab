"""Unified release manager: the simulated lifecycle, interruption recovery and refusals, with synthetic keys.

What is real: the command layer, candidate verification and signing (sign_candidate, sign_release), finalization
(promote_release.finalize_candidate), the signature checks (publisher.verify_signature), and draft reconciliation.
What is stubbed at the external boundary: the compiler and installer (run_build writes a synthetic candidate), the
GitHub transport (FakeRemote), the existing publish call (run_publish, which mirrors only its draft steps), and the
git commands. The production signing key is never read: every signature uses a synthetic seed and a patched
TRUSTED_KEYS.
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import types
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import promote_release as promotion  # noqa: E402
from build_tools import publish_release as publisher  # noqa: E402
from build_tools import release as release  # noqa: E402
from build_tools import release_state as state_store  # noqa: E402
from build_tools import sign_candidate  # noqa: E402
from build_tools import sign_release  # noqa: E402
from build_tools.package_tools import sha  # noqa: E402

VERSION = '9.8.7'
COMMIT = 'c' * 40
TARGET = 'na1010'
WOTMOD = b'synthetic wotmod bytes'
SETUP_NAME = 'Driftkings-9.8.7-WoT-2.4.2.0-Setup.exe'
SETUP = b'MZ synthetic installer'
SYNTHETIC_SEED = bytes(range(32))
RECORD = '| Decisão | APPROVED |\n'
APPROVED = dict(status='approved', approvedBy=['owner'], run='https://example.invalid/run')


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode('utf-8'))


def fake_git(self, *args):
    if args[:2] == ('rev-parse', 'HEAD'):
        return COMMIT
    if args[:1] == ('status',):
        return ''
    raise AssertionError('unexpected git call: %r' % (args,))


class FakeRemote(object):
    """GitHub as the release manager sees it: a listing of releases, with a scripted draft-creation outcome."""
    repository = 'owner/repo'

    def __init__(self, tag):
        self.tag = tag
        self.releases = []
        self.next_id = 100
        self.create_mode = 'ok'     # ok | after (created, then the call fails) | before (fails, nothing created)
        self.create_calls = 0

    def listed(self, tag):
        return [dict(item) for item in self.releases if item['tag_name'] == tag]

    def visible(self, tag, expected_id=None, delays=()):
        return self.listed(tag)

    def query(self, path, missing_ok=False):
        raise AssertionError('unexpected GitHub read in this test: ' + path)

    def add_draft(self, commit=COMMIT):
        self.next_id += 1
        self.releases.append(dict(id=self.next_id, tag_name=self.tag, draft=True, target_commitish=commit))
        return self.next_id


class FakeContext(promotion.Context):
    """Only the promote step is replaced: the real finalize_candidate runs against it."""
    def __init__(self, root):
        self.root = root

    def promote(self, folder, version):
        destination = promotion.release_folder(version)
        shutil.copytree(folder, destination)
        return destination


class PipelineCase(unittest.TestCase):
    version, channel = VERSION, 'stable'

    def phrase(self):
        return sign_candidate.signing_phrase(self.version, self.channel, hashlib.sha256(WOTMOD).hexdigest())

    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix='dk-pipeline-'))
        self.addCleanup(shutil.rmtree, base, True)
        self.root = base / 'repo'
        self.state_dir = base / 'state'
        self.signing_root = base / 'signing'
        self.key = base / 'synthetic-release.key'
        self.key.write_text(SYNTHETIC_SEED.hex() + '\n', encoding='ascii')
        self.module = sign_release.load_signature()
        self.module.TRUSTED_KEYS = (self.module.public_key(SYNTHETIC_SEED).hex(),)
        write(self.root / 'build_data/release.json', json.dumps(dict(
            version=self.version, channel=self.channel, repository='owner/repo', version_source='VERSION')))
        write(self.root / 'build_data/build_config.json', json.dumps(dict(
            package=dict(release_root='build/releases'), targets={TARGET: dict(realm='NA', build='1')})))
        write(self.root / ('docs/releases/%s-validation.md' % self.version), RECORD)
        self.remote = FakeRemote('v' + self.version)
        self.lines = []
        self.say = self.lines.append
        self.verifiers = dict(gate=lambda version, facts: APPROVED)
        self.calls = Counter()
        self.runs = 0
        self.fail_finalize = False
        patches = [
            mock.patch.dict(os.environ, {'DK_SIGNING_ROOT': str(self.signing_root), 'DK_SIGNING_KEY': str(self.key)}),
            mock.patch.object(release, 'ROOT', self.root),
            mock.patch.object(promotion, 'ROOT', self.root),
            mock.patch.object(sign_candidate, 'ROOT', self.root),
            mock.patch.object(sign_candidate, 'LOCAL_CONFIG', self.root / 'build_data/signing.local.json'),
            mock.patch.object(state_store, 'STATE_DIRECTORY', self.state_dir),
            mock.patch.object(sign_release, 'load_signature', lambda: self.module),
            mock.patch.object(publisher, 'signature_module', lambda: self.module),
            mock.patch.object(publisher, 'prepare', lambda folder: None),   # manifest checks: publisher's own suite
            mock.patch.object(release, '_tag_commit', lambda tag: COMMIT),
            mock.patch.object(promotion.Context, 'git', fake_git),
            mock.patch.object(promotion.Context, 'publish_draft', lambda ctx, release_: self._mark_published(release_)),
            mock.patch.object(promotion, 'create_release', lambda command, files, manifest: self._create(command)),
            mock.patch.object(promotion, 'run_build', lambda context, args: self._run_build()),
            mock.patch.object(promotion, 'run_publish', lambda context, args: self._run_publish(context, args)),
            mock.patch.object(sign_candidate, 'subprocess', types.SimpleNamespace(
                run=lambda command, **kwargs: self._finalize_subprocess(command))),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    # ----------------------------------------------------------------- stand-ins at the external boundary

    def _run_build(self):
        self.calls['build'] += 1
        self.runs += 1
        run = self.root / 'build/runs' / ('20261202T1000%02dZ-b%07d' % (self.runs, self.runs))
        output, evidence = run / 'output', run / 'evidence'
        digest = hashlib.sha256(WOTMOD).hexdigest()
        write(output / 'driftkings.wotmod', WOTMOD)
        write(output / 'release.json', json.dumps(dict(schema=2, version=self.version, channel=self.channel,
                                                       gameVersion='2.4.2.0', sha256=digest)))
        write(output / SETUP_NAME, SETUP)
        report = dict(status='success', mode='release', profile='production', realm='NA', version=self.version,
                      channel=self.channel, gameVersion='2.4.2.0', target=TARGET, publishable=False,
                      verification_result='passed', git=dict(commit=COMMIT, dirty=False), tools={'python': 'local'},
                      output=str(output), evidence=str(evidence), workspace='local', logs='local', wotmod='local',
                      canonical='local',
                      artifacts={'driftkings.wotmod': dict(size=len(WOTMOD), sha256=digest),
                                 'release.json': dict(size=(output / 'release.json').stat().st_size,
                                                      sha256=sha(output / 'release.json'))})
        write(evidence / 'build-report.json', json.dumps(json.loads(json.dumps(report))))
        report['artifacts'][SETUP_NAME] = dict(size=len(SETUP), sha256=sha(output / SETUP_NAME))
        report['setupArchive'] = None
        write(output / 'build-report.json', json.dumps(report))
        names = sorted(set(report['artifacts']) | {'build-report.json'})
        write(output / 'SHA256SUMS.txt', ''.join('%s  %s\n' % (sha(output / n), n) for n in names))
        promotion.write_unsigned_evidence(output, self.version, TARGET, COMMIT, channel=self.channel)
        return output

    def _create(self, command):
        self.calls['create'] += 1
        self.remote.create_calls += 1
        if self.remote.create_mode == 'before':
            raise subprocess.CalledProcessError(1, command)
        self.remote.add_draft()
        if self.remote.create_mode == 'after':
            raise subprocess.CalledProcessError(1, command)

    def _mark_published(self, release_):
        self.calls['publish'] += 1
        interruption, self.interrupt_publish = getattr(self, 'interrupt_publish', None), None
        if interruption == 'before':                               # the PATCH never reached GitHub
            raise subprocess.CalledProcessError(1, ['gh', 'api', '-X', 'PATCH'])
        for item in self.remote.releases:
            if item['id'] == release_['id']:
                item['draft'] = False
        if interruption == 'after':                                # GitHub applied it, the reply was lost
            raise subprocess.CalledProcessError(1, ['gh', 'api', '-X', 'PATCH'])

    def _run_publish(self, context, args):
        """Mirrors the draft and stable authorization steps of promote_release.run_publish. The authorization is read
        through context.stable_authorization, as run_publish does; its GitHub policy has its own suite."""
        folder = promotion.release_folder(self.version)
        # As run_publish does: the provenance file is written before the confirmation check.
        (folder / 'promotion.json').write_text('{"provenance": "stub"}', encoding='utf-8')
        token = 'v%s@%s' % (self.version, promotion.artifacts_digest_full(folder)[:16])
        binding = (self.version, COMMIT, promotion.artifacts_digest_full(folder), 'r' * 64)
        if args.confirm is None:
            self.calls['preview'] += 1
            self.say('preview only; pass --confirm ' + token)
            return
        if args.stable:
            promotion.require_authorized(context.stable_authorization(*binding), self.version)
        if args.confirm != token:
            raise ValueError('--confirm must be exactly ' + token)
        if len(self.remote.listed('v' + self.version)) != 1:        # as run_publish: one existing draft is reused
            context.create_draft(['gh', 'release', 'create', 'v' + self.version], [], {})
        drafts = [item for item in self.remote.releases if item['draft']]
        if len(drafts) != 1:
            raise ValueError('Expected exactly one draft; found %d' % len(drafts))
        if args.stable:                                             # as run_publish: recheck before public
            promotion.require_authorized(context.stable_authorization(*binding), self.version)
        context.publish_draft(drafts[0])

    def _finalize_subprocess(self, command):
        self.calls['finalize'] += 1
        if self.fail_finalize:
            self.fail_finalize = False
            raise OSError('simulated interruption during finalization')
        folder = Path(command[command.index('--folder') + 1])
        commit = command[command.index('--commit') + 1]
        target = command[command.index('--target') + 1]
        try:
            promotion.finalize_candidate(FakeContext(self.root), folder,
                                         dict(version=self.version, channel=self.channel, commit=commit), target,
                                         signature=self.module)
        except ValueError as error:
            self.say('finalize refused: %s' % error)
            return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 0)

    # ---------------------------------------------------------------------------------------- command helpers

    def build(self, target=TARGET):
        return release.command_build(self.version, target, remote=self.remote, verifiers=self.verifiers, say=self.say)

    def sign(self, confirm=None):
        return release.command_sign(self.version, confirm=confirm, verifiers=self.verifiers, say=self.say)

    def publish(self, confirm=None):
        return release.command_publish(self.version, confirm=confirm, remote=self.remote, verifiers=self.verifiers,
                                       say=self.say)

    def resume(self, confirm=None, target=None):
        return release.command_resume(self.version, remote=self.remote, verifiers=self.verifiers, confirm=confirm,
                                      target=target, say=self.say)

    def promoted(self):
        return Path(promotion.release_folder(self.version))

    def token(self):
        return 'v%s@%s' % (self.version, promotion.artifacts_digest_full(self.promoted())[:16])

    def status(self):
        report, _, _, _ = release.build_report(self.version, self.remote, self.verifiers)
        return report

    def signed_and_finalized(self):
        self.build()
        with self.assertRaises(release.ReleaseError):
            self.sign()              # prepares the candidate and stops at the owner's phrase
        self.sign(confirm=self.phrase())
        self.assertTrue((self.promoted() / 'release.json.sig').is_file())


class LifecycleTests(PipelineCase):
    def test_simulated_lifecycle_prepare_build_sign_verify_preview_then_confirmed_publication(self):
        self.assertEqual(self.status()['nextKind'], 'build')
        self.build()
        self.assertEqual(self.calls['build'], 1)
        self.assertEqual(self.status()['nextKind'], 'sign-prepare')

        with self.assertRaisesRegex(release.ReleaseError, 'owner confirmation'):
            self.sign()
        self.assertFalse(any(self.key.name in line for line in self.lines))
        manifest = json.loads((self.signing_root / self.channel / (self.version + '.dk-candidate.json'))
                              .read_text(encoding='utf-8'))
        self.assertEqual(manifest['status'], 'prepared')
        self.assertFalse((self.signing_root / self.channel / self.version / 'release.json.sig').exists())

        self.sign(confirm=self.phrase())
        self.assertTrue((self.promoted() / 'release.json.sig').is_file())
        self.assertTrue((self.promoted() / '.promotion-build.json').is_file())

        self.assertEqual(release.command_verify(self.version, say=self.say), 0)
        self.assertTrue(any(line.startswith('release.json signature') and line.endswith('PASS')
                            for line in self.lines))

        self.assertEqual(self.publish(), 0)                       # preview
        self.assertEqual(self.remote.releases, [])                 # nothing created by a preview
        with self.assertRaisesRegex(release.ReleaseError, '--confirm must be exactly'):
            self.publish(confirm='v9.8.7@0000000000000000')
        self.assertEqual(self.remote.releases, [])

        self.publish(confirm=self.token())
        self.assertEqual(len(self.remote.releases), 1)
        self.assertFalse(self.remote.releases[0]['draft'])
        self.assertEqual(self.status()['next'], 'published; nothing to do')

        self.publish(confirm=self.token())                         # rerun: nothing is created again
        self.assertEqual(self.remote.create_calls, 1)
        self.assertEqual(self.calls['build'], 1)

    def test_a_valid_unsigned_build_is_reused_and_a_signed_candidate_is_never_signed_twice(self):
        self.build()
        self.build()                                               # the valid unsigned build is reused
        self.assertIn('Reusing the valid unsigned build', ' '.join(self.lines))
        self.assertEqual(self.calls['build'], 1)
        self.signed_and_finalized()
        self.assertEqual(self.calls['build'], 1)
        before = (self.promoted() / 'release.json.sig').read_bytes()
        self.assertEqual(release.command_sign(self.version, verifiers=self.verifiers, say=self.say), 0)
        self.assertIn('already signed and finalized', ' '.join(self.lines))
        self.assertEqual((self.promoted() / 'release.json.sig').read_bytes(), before)

    def test_state_records_stages_and_never_holds_key_material(self):
        self.signed_and_finalized()
        self.publish(confirm=None)
        state_text = (self.state_dir / (self.version + '.json')).read_text(encoding='utf-8')
        self.assertIn('"signing"', state_text)
        self.assertNotIn(SYNTHETIC_SEED.hex(), state_text)
        self.assertNotIn('signing_key', state_text)


class ImmutabilityTests(PipelineCase):
    def test_a_preview_never_rewrites_a_published_candidate(self):
        self.signed_and_finalized()
        self.publish(confirm=self.token())
        before = (self.promoted() / 'promotion.json').read_bytes()
        self.publish()                                             # published: the preview is refused, nothing written
        self.assertEqual((self.promoted() / 'promotion.json').read_bytes(), before)


class ResumeTests(PipelineCase):
    def test_resume_runs_local_steps_and_stops_at_each_owner_boundary(self):
        with self.assertRaisesRegex(release.ReleaseError, '--target'):
            self.resume()                                          # a build needs the target; nothing runs
        self.assertEqual(self.calls['build'], 0)

        self.assertEqual(self.resume(target=TARGET), 0)
        self.assertEqual(self.calls['build'], 1)
        self.assertTrue(any(line.startswith('Owner step: signing needs --confirm "%s"' % self.phrase())
                            for line in self.lines))
        self.assertFalse((self.promoted()).exists())

        self.resume(target=TARGET)                                 # again: still no signature without the phrase
        self.assertEqual(self.calls['build'], 1)
        self.assertFalse((self.promoted()).exists())

        self.resume(target=TARGET, confirm=self.phrase())               # signs, finalizes, previews, and stops
        self.assertTrue((self.promoted() / 'release.json.sig').is_file())
        self.assertEqual(self.remote.releases, [])
        self.assertIn('Ran: sign, finalize, publish preview', self.lines)

        self.resume(target=TARGET, confirm='wrong token')          # not the token: still no publication
        self.assertEqual(self.remote.releases, [])

        self.resume(target=TARGET, confirm=self.token())           # the token: one draft, then published
        self.assertEqual(len(self.remote.releases), 1)
        self.assertFalse(self.remote.releases[0]['draft'])
        self.assertEqual(self.calls['build'], 1)

    def test_interrupted_finalization_resumes_without_signing_again(self):
        self.build()
        with self.assertRaises(release.ReleaseError):
            self.sign()
        self.fail_finalize = True
        with mock.patch.object(sign_candidate, 'sign', wraps=sign_candidate.sign) as signer:
            with self.assertRaisesRegex(release.ReleaseError, 'simulated interruption'):
                self.sign(confirm=self.phrase())
            self.assertFalse(self.promoted().exists())
            self.resume(target=TARGET)                             # finalization only, automatic
            self.assertTrue(self.promoted().is_dir())
        self.assertEqual(signer.call_count, 1)                     # one signature, ever
        self.assertEqual(self.calls['build'], 1)

    def test_an_interrupted_build_is_not_counted_and_the_next_build_completes(self):
        def interrupted(context, args):
            write(self.root / 'build/runs/20261202T100000Z-dead0001/output/driftkings.wotmod', b'partial')
            raise OSError('simulated compiler crash')
        with mock.patch.object(promotion, 'run_build', interrupted):
            with self.assertRaisesRegex(release.ReleaseError, 'simulated compiler crash'):
                self.build()
        self.assertEqual(self.status()['nextKind'], 'build')       # the partial run has no evidence: not a build
        self.build()
        self.assertEqual(len(release.find_runs(self.version)), 1)       # only the completed run counts
        self.assertEqual(self.status()['nextKind'], 'sign-prepare')


class RefusalTests(PipelineCase):
    def test_missing_approval_blocks_a_confirmed_publication_and_creates_no_draft(self):
        self.signed_and_finalized()
        self.verifiers = dict(gate=lambda version, facts: None)
        self.assertEqual(self.status()['nextKind'], 'publish-preview')   # preview and approval request only
        with self.assertRaisesRegex(release.ReleaseError, 'fresh protected approval'):
            self.publish(confirm=self.token())                           # the legacy token never bypasses it
        self.assertEqual(self.remote.releases, [])
        self.assertEqual(self.remote.create_calls, 0)

    def test_an_invalid_signature_blocks_publication(self):
        self.signed_and_finalized()
        manifest = self.promoted() / 'release.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')         # a changed manifest breaks its signature
        self.verifiers = dict(gate=lambda version, facts: APPROVED)   # real signature check stays in force
        self.assertEqual(self.status()['nextKind'], 'manual')
        with self.assertRaisesRegex(release.ReleaseError, 'not finalized, signed and verified'):
            self.publish(confirm='v9.8.7@x')
        self.assertEqual(self.remote.releases, [])

    def test_a_changed_artifact_is_never_signed(self):
        self.build()
        run = release.find_runs(self.version)[-1]
        (run / 'output' / 'driftkings.wotmod').write_bytes(b'tampered after the suite')
        with self.assertRaisesRegex(release.ReleaseError, 'No valid unsigned build'):
            self.sign()
        self.assertFalse((self.signing_root / self.channel / (self.version + '.dk-candidate.json')).exists())

    def test_conflicting_drafts_prevent_publication_and_nothing_is_created(self):
        self.signed_and_finalized()
        self.remote.add_draft()
        self.remote.add_draft()
        with self.assertRaisesRegex(release.ReleaseError, 'already has 2 draft'):
            self.publish(confirm=self.token())
        self.assertEqual(self.remote.create_calls, 0)
        self.assertEqual(self.status()['nextKind'], 'manual')

    def test_a_draft_whose_creation_failed_after_the_call_is_reconciled_not_duplicated(self):
        self.signed_and_finalized()
        self.remote.create_mode = 'after'
        self.publish(confirm=self.token())                          # the draft exists; reconciled; published once
        self.assertEqual(self.remote.create_calls, 1)
        self.assertEqual(len(self.remote.releases), 1)
        self.assertFalse(self.remote.releases[0]['draft'])

    def test_a_creation_that_left_nothing_is_reported_unknown_and_not_retried(self):
        self.signed_and_finalized()
        self.remote.create_mode = 'before'
        with self.assertRaisesRegex(release.ReleaseError, 'outcome is unknown'):
            self.publish(confirm=self.token())
        self.assertEqual(self.remote.create_calls, 1)               # one attempt, no blind retry
        self.assertEqual(self.remote.releases, [])
        state = json.loads((self.state_dir / (self.version + '.json')).read_text(encoding='utf-8'))
        self.assertEqual(state['operation']['stage'], 'draft-create-unknown')


class LockAndDiagnosticsTests(PipelineCase):
    def test_a_repository_lock_held_by_another_version_blocks_mutation_but_not_status(self):
        with state_store.OperationLock(state_store.REPOSITORY_LOCK):
            with self.assertRaisesRegex(state_store.StateError, 'repository.lock'):
                self.build()
            self.assertEqual(self.status()['nextKind'], 'build')   # read-only status still answers

    def test_a_stale_lock_is_reported_with_its_owner_and_never_removed(self):
        lock = self.state_dir / (self.version + '.lock')
        self.state_dir.mkdir(parents=True)
        lock.write_text(json.dumps(dict(pid=4000000, host=socket.gethostname(), started='2026-12-01T00:00:00Z',
                                        token='stale')), encoding='utf-8')
        with self.assertRaisesRegex(state_store.StateError, 'no such process'):
            self.build()
        self.assertTrue(lock.is_file())                             # diagnosed, never removed

    def test_a_lock_from_another_host_is_reported_as_not_checkable(self):
        lock = self.state_dir / (self.version + '.lock')
        self.state_dir.mkdir(parents=True)
        lock.write_text(json.dumps(dict(pid=7, host='other-machine', started='2026-12-01T00:00:00Z', token='x')),
                        encoding='utf-8')
        with self.assertRaisesRegex(state_store.StateError, 'cannot be checked here'):
            self.build()
        self.assertTrue(lock.is_file())

    def test_missing_signing_configuration_is_reported_with_the_exact_setting(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            facts = release.observe(self.version)
        self.assertEqual(facts['signing']['status'], 'unconfigured')
        self.assertIn('signing_root', facts['signing']['reason'])

    def test_missing_or_unfound_signing_key_is_named_and_the_key_is_never_read(self):
        with mock.patch.dict(os.environ, {'DK_SIGNING_ROOT': str(self.signing_root)}, clear=True):
            self.assertEqual(release.observe(self.version)['signing']['key'], 'missing')
        with mock.patch.dict(os.environ, {'DK_SIGNING_ROOT': str(self.signing_root),
                                          'DK_SIGNING_KEY': str(self.signing_root / 'absent.key')}, clear=True):
            facts = release.observe(self.version)
        self.assertEqual(facts['signing']['key'], 'not found')
        self.assertNotIn(SYNTHETIC_SEED.hex(), json.dumps(facts, default=str))

    def test_local_signing_configuration_file_is_read_and_env_overrides_it(self):
        config = self.root / 'build_data/signing.local.json'
        write(config, json.dumps(dict(signing_root=str(self.signing_root), signing_key=str(self.key))))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(release.observe(self.version)['signing']['key'], 'configured')
            with mock.patch.dict(os.environ, {'DK_SIGNING_KEY': str(self.signing_root / 'other.key')}):
                self.assertEqual(release.observe(self.version)['signing']['key'], 'not found')


class RunSelectionTests(PipelineCase):
    """Which build run a signed candidate came from: exact identity, refusing ambiguity and mismatch."""
    def run_with(self, name, **identity):
        data = dict(schema=1, version=self.version, channel=self.channel, commit=COMMIT, target=TARGET,
                    wotmodSha256='w' * 64, inventorySha256='i' * 64)
        data.update(identity)
        write(self.root / 'build/runs' / name / 'evidence' / sign_candidate.UNSIGNED_EVIDENCE, json.dumps(data))
        return self.root / 'build/runs' / name

    def identity_of_run(self, run):
        meta = json.loads((run / 'evidence' / sign_candidate.UNSIGNED_EVIDENCE).read_text(encoding='utf-8'))
        return {key: meta[key] for key in ('commit', 'target', 'wotmodSha256', 'inventorySha256')}

    def test_same_commit_and_target_but_different_artifacts_selects_the_exact_candidate(self):
        self.build()
        good = release.find_runs(self.version)[-1]
        decoy = self.run_with('zz-decoy', wotmodSha256='e' * 64, inventorySha256='f' * 64)
        runs = [good, decoy]
        run, problem = release.signed_run(dict(runs=runs, signing=dict(data=self.identity_of_run(good))))
        self.assertEqual((run, problem), (good, None))
        run, problem = release.signed_run(dict(runs=runs, signing=dict(data=self.identity_of_run(decoy))))
        self.assertEqual((run, problem), (decoy, None))

    def test_two_runs_with_identical_identity_are_ambiguous_and_nothing_is_chosen(self):
        self.build()
        good = release.find_runs(self.version)[-1]
        twin = self.run_with('zz-twin', wotmodSha256=self.identity_of_run(good)['wotmodSha256'],
                             inventorySha256=self.identity_of_run(good)['inventorySha256'])
        run, problem = release.signed_run(dict(runs=[good, twin], signing=dict(data=self.identity_of_run(good))))
        self.assertIsNone(run)
        self.assertIn('ambiguous', problem)

    def test_a_candidate_without_a_matching_run_is_refused(self):
        self.build()
        good = release.find_runs(self.version)[-1]
        data = dict(self.identity_of_run(good), wotmodSha256='0' * 64)
        run, problem = release.signed_run(dict(runs=[good], signing=dict(data=data)))
        self.assertIsNone(run)
        self.assertIn('no build run has the signed candidate', problem)


class BetaCase(PipelineCase):
    """The beta route: build, sign and publish a beta. Beta-to-stable promotion is not a release-manager command."""
    version, channel = '9.8.7-beta.1', 'beta'

    HANDOFF = 'publish_release.py build/releases/beta/9.8.7-beta.1 --approval docs/releases/9.8.7-beta.1-validation.md'

    def test_beta_build_sign_verify_then_hand_off_publication(self):
        self.build()
        self.assertEqual(self.status()['nextKind'], 'sign-prepare')
        with self.assertRaisesRegex(release.ReleaseError, 'owner confirmation'):
            self.sign()
        self.assertTrue(self.phrase().startswith('SIGN 9.8.7-beta.1 beta '))
        with self.assertRaisesRegex(release.ReleaseError, 'owner confirmation'):
            self.sign(confirm='SIGN 9.8.7-beta.1 stable ' + self.phrase().split()[-1])   # a stable phrase is refused
        self.sign(confirm=self.phrase())
        promoted = self.promoted()
        self.assertEqual(promoted.parent.name, 'beta')
        self.assertTrue((promoted / 'release.json.sig').is_file())
        self.assertEqual(release.command_verify(self.version, say=self.say), 0)
        # promote_release.py --beta is the beta-to-stable route; a beta is published by publish_release.py.
        self.assertEqual(self.status()['nextKind'], 'manual')
        self.assertIn(self.HANDOFF, self.status()['next'])
        self.publish()                                             # preview: the exact publication command
        self.assertTrue(any(self.HANDOFF in line for line in self.lines))
        with self.assertRaisesRegex(release.ReleaseError, 'does not publish betas'):
            self.publish(confirm=self.token())
        self.assertEqual((self.remote.releases, self.calls['preview']), ([], 0))   # promote_release never called
        self.assertEqual(self.calls['build'], 1)

    def test_beta_resume_stops_at_the_owner_boundaries(self):
        self.resume(target=TARGET)
        self.assertFalse(self.promoted().exists())
        self.resume(target=TARGET, confirm=self.phrase())
        self.assertTrue((self.promoted() / 'release.json.sig').is_file())
        self.assertEqual(self.remote.releases, [])
        self.resume(target=TARGET, confirm=self.token())          # the release manager never publishes a beta
        self.assertEqual(self.remote.releases, [])
        self.assertEqual(self.calls['build'], 1)

    def test_beta_refuses_approved_and_names_the_beta_publication(self):
        self.signed_and_finalized()
        with self.assertRaisesRegex(release.ReleaseError, '--approved applies to stable'):
            release.command_publish(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                                    approved=True)
        self.assertEqual(self.remote.create_calls, 0)
        self.assertIn(self.HANDOFF, self.status()['next'])


class AuthorizationFlowTests(PipelineCase):
    """Stable publication: preview, one approval request, publication only with the fresh protected approval."""

    def setUp(self):
        super(AuthorizationFlowTests, self).setUp()
        self.dispatched = []
        self.answers = []
        self.verifiers = dict(gate=self._gate)

    def _gate(self, version, facts):
        return self.answers.pop(0) if len(self.answers) > 1 else (self.answers[0] if self.answers else APPROVED)

    def approved_publish(self):
        return release.command_publish(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                                       approved=True, dispatch=lambda *args: self.dispatched.append(args))

    def preview(self):
        return release.command_publish(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                                       dispatch=lambda *args: self.dispatched.append(args))

    def test_complete_stable_path_from_preview_to_post_publication(self):
        """prepare/build/sign/finalize -> owner review -> one approval request -> pending -> approved -> published."""
        self.signed_and_finalized()                                 # build, owner phrase, signature, finalization
        self.assertEqual(release.command_verify(self.version, say=self.say), 0)
        self.answers = [dict(status='missing', reason='no gate run')]
        self.assertEqual(self.status()['nextKind'], 'publish-preview')
        with mock.patch.object(release, 'owner_review', lambda facts, remote=None: ('review', True)):
            self.preview()                                          # owner review and the single approval request
            self.answers = [dict(status='pending', reason='waiting for the reviewer')]
            self.assertEqual(self.status()['nextKind'], 'manual')
            self.preview()                                          # a waiting run: no second request
        self.assertEqual(len(self.dispatched), 1)
        self.assertEqual(self.remote.releases, [])
        self.answers = [APPROVED]
        self.assertEqual(self.status()['next'], 'publish %s --approved' % self.version)
        self.approved_publish()
        self.assertFalse(self.remote.releases[0]['draft'])
        self.assertEqual(self.status()['next'], 'published; nothing to do')   # post-publication observation
        self.approved_publish()                                     # already published: nothing is touched
        self.assertEqual((self.remote.create_calls, self.calls['publish'], self.calls['build']), (1, 1, 1))

    def test_an_interrupted_publication_request_resumes_on_the_same_draft(self):
        self.signed_and_finalized()
        self.interrupt_publish = 'before'
        with self.assertRaises(release.ReleaseError):
            self.approved_publish()
        self.assertTrue(self.remote.releases[0]['draft'])           # still a draft, still recoverable
        state = json.loads((self.state_dir / (self.version + '.json')).read_text(encoding='utf-8'))
        self.assertEqual(state['operation']['stage'], 'publish-started')
        self.assertIn('recovers the existing draft', self.status()['next'])
        release.command_resume(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                               approved=True)
        self.assertFalse(self.remote.releases[0]['draft'])
        self.assertEqual(self.remote.create_calls, 1)               # never a second draft

    def test_a_publication_applied_despite_a_lost_reply_is_recognised_and_not_repeated(self):
        self.signed_and_finalized()
        self.interrupt_publish = 'after'
        with self.assertRaises(release.ReleaseError):
            self.approved_publish()
        self.assertFalse(self.remote.releases[0]['draft'])
        self.assertEqual(self.status()['next'], 'published; nothing to do')
        release.command_resume(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                               approved=True)
        self.assertEqual((self.remote.create_calls, self.calls['publish']), (1, 1))

    def test_publish_approved_publishes_with_the_protected_approval_and_no_token(self):
        self.signed_and_finalized()
        self.assertEqual(self.status()['nextKind'], 'publish')
        self.assertEqual(self.status()['next'], 'publish %s --approved' % self.version)
        self.approved_publish()
        self.assertEqual(len(self.remote.releases), 1)
        self.assertFalse(self.remote.releases[0]['draft'])
        self.assertEqual(self.dispatched, [])

    def test_the_approval_is_checked_again_before_publication_and_the_draft_stays_recoverable(self):
        self.signed_and_finalized()
        expired = dict(status='expired', reason='approved more than seven days ago')
        # observe, early refusal check, run_publish before the draft, then its recheck before public
        self.answers = [APPROVED, APPROVED, APPROVED, expired]
        with self.assertRaisesRegex(release.ReleaseError, 'fresh protected approval'):
            self.approved_publish()
        self.assertEqual(len(self.remote.releases), 1)
        self.assertTrue(self.remote.releases[0]['draft'])          # never made public
        self.assertEqual(self.calls['publish'], 0)
        self.answers = [APPROVED]
        self.assertIn('recovers the existing draft', self.status()['next'])
        self.approved_publish()                                     # the existing draft is recovered, not recreated
        self.assertEqual(self.remote.create_calls, 1)
        self.assertFalse(self.remote.releases[0]['draft'])

    def test_missing_expired_rejected_or_pending_approval_never_publishes(self):
        self.signed_and_finalized()
        for status in ('missing', 'expired', 'rejected', 'pending'):
            self.answers = [dict(status=status, reason='synthetic')]
            with self.assertRaisesRegex(release.ReleaseError, 'fresh protected approval'):
                self.approved_publish()
            with self.assertRaisesRegex(release.ReleaseError, 'fresh protected approval'):
                self.publish(confirm=self.token())                  # the legacy token never bypasses it
        self.assertEqual(self.remote.releases, [])

    def test_a_published_release_is_never_overwritten(self):
        self.signed_and_finalized()
        self.approved_publish()
        self.approved_publish()
        self.assertEqual(self.remote.create_calls, 1)
        self.assertEqual(self.calls['publish'], 1)

    def test_preview_is_never_public_and_an_incomplete_record_dispatches_nothing(self):
        self.signed_and_finalized()
        self.answers = [dict(status='missing', reason='no gate run')]
        self.preview()
        self.assertEqual(self.remote.releases, [])
        self.assertEqual(self.dispatched, [])
        self.assertIn('Gate not dispatched: complete the validation decisions first.', self.lines)
        self.assertTrue(any(line.startswith('Owner review for 9.8.7') for line in self.lines))

    def test_a_complete_record_dispatches_the_gate_once_and_never_duplicates_it(self):
        self.signed_and_finalized()
        self.answers = [dict(status='missing', reason='no gate run')]
        with mock.patch.object(release, 'owner_review', lambda facts, remote=None: ('review', True)):
            self.preview()
            self.preview()                                          # within the grace period: no second dispatch
        self.assertEqual(len(self.dispatched), 1)
        repository, inputs = self.dispatched[0]
        self.assertEqual(repository, 'owner/repo')
        self.assertEqual((inputs['route'], inputs['version'], inputs['stable_commit']), ('direct', VERSION, COMMIT))
        self.assertEqual(inputs['request_approval'], 'true')
        self.assertEqual(self.remote.releases, [])                  # a dispatch is never an approval

    def test_no_dispatch_while_a_run_waits_is_approved_or_cannot_be_read(self):
        self.signed_and_finalized()

        def unreadable(version, facts):
            facts['approvalError'] = 'listing unreadable'
            return None
        with mock.patch.object(release, 'owner_review', lambda facts, remote=None: ('review', True)):
            for answer in (dict(status='pending', reason='waiting'), APPROVED):
                self.answers = [answer]
                self.preview()
            self.verifiers = dict(gate=unreadable)
            self.preview()
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.remote.releases, [])

    def test_resume_never_publishes_or_dispatches_without_approved(self):
        self.signed_and_finalized()
        with mock.patch.object(release, 'default_dispatch', side_effect=AssertionError('dispatch')):
            self.resume()
        self.assertEqual(self.remote.releases, [])
        release.command_resume(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                               approved=True)
        self.assertEqual(len(self.remote.releases), 1)
        self.assertFalse(self.remote.releases[0]['draft'])

    def test_resume_approved_without_a_fresh_approval_publishes_nothing(self):
        self.signed_and_finalized()
        self.answers = [dict(status='expired', reason='synthetic')]
        release.command_resume(self.version, remote=self.remote, verifiers=self.verifiers, say=self.say,
                               approved=True)
        self.assertIn('--approved: no fresh protected approval of this candidate yet; nothing was published.',
                      self.lines)
        self.assertEqual(self.remote.releases, [])


class HelperFormatTests(unittest.TestCase):
    """The shared helpers keep the formats the existing tools have always printed and accepted."""
    def test_publication_token_format_is_unchanged(self):
        self.assertEqual(promotion.publication_token('v9.8.7', 'a' * 64), 'v9.8.7@' + 'a' * 16)

    def test_signing_phrase_format_is_unchanged(self):
        self.assertEqual(sign_candidate.signing_phrase('9.8.7', 'stable', 'b' * 64), 'SIGN 9.8.7 stable bbbbbbbb')


class PrepareAndVerifyTests(PipelineCase):
    def test_stable_prepare_uses_the_existing_promotion_prepare(self):
        with mock.patch.object(promotion, 'run_prepare') as run_prepare:
            self.assertEqual(release.command_prepare('9.8.8', say=self.say), 0)
        self.assertEqual(run_prepare.call_args.args[1].stable, '9.8.8')

    def test_beta_prepare_refuses_a_dirty_checkout(self):
        with mock.patch.object(promotion.Context, 'git', lambda self, *a: ' M build_data/release.json'
                               if a[:1] == ('status',) else COMMIT):
            with self.assertRaisesRegex(release.ReleaseError, 'Commit or set aside'):
                release.command_prepare('9.8.8-beta.1', say=self.say)

    def test_verify_refuses_when_nothing_is_finalized(self):
        with self.assertRaisesRegex(release.ReleaseError, 'Nothing is finalized'):
            release.command_verify(self.version, say=self.say)


if __name__ == '__main__':
    unittest.main()
