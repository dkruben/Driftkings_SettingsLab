"""Release manager (build_tools/release.py) and its advisory state: mocked GitHub, disposable folders only.

No test creates a release, a tag, a draft or a signature, and none reads the real repository state.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import release as manager
from build_tools import release_state as store
from build_tools import promote_release as promotion

REPOSITORY = 'owner/project'
COMMIT = 'a' * 40
OTHER = 'b' * 40
VERSION = '9.9.9'
TAG = 'v9.9.9'


def listing_item(item_id, draft, commit=COMMIT, tag=TAG):
    return {'id': item_id, 'tag_name': tag, 'draft': draft, 'prerelease': False, 'target_commitish': commit,
            'name': 'driftkings 9.9.9', 'assets': []}


class FakeGitHub(object):
    """Mocked GitHub read API. listing: releases of the tag; direct: release by ID; failures: queued exceptions."""
    def __init__(self, listing=None, direct=None):
        self.listing = list(listing or [])
        self.direct = dict(direct or {})
        self.calls = []
        self.failures = []

    def __call__(self, path, missing_ok=False):
        self.calls.append(path)
        if self.failures:
            raise ValueError(self.failures.pop(0))
        if '/releases?' in path:
            return list(self.listing) if 'page=1' in path else []
        if '/releases/' in path:
            identifier = int(path.rsplit('/', 1)[1])
            if identifier in self.direct:
                return self.direct[identifier]
            if missing_ok:
                return None
            raise ValueError('GitHub query failed for %s: HTTP 404' % path)
        raise AssertionError('unexpected GitHub path: ' + path)


class Quiet(object):
    """Replaces time.sleep so retries run instantly and their waits are recorded."""
    def __init__(self):
        self.waits = []

    def __call__(self, seconds):
        self.waits.append(seconds)


def remote_for(github, sleeper):
    return manager.RemoteReads(REPOSITORY, query=github, sleep=sleeper)


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='dk-state-'))
        self.directory = self.root / 'state'   # does not exist yet: missing-state tests rely on that

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def state(self, **changes):
        data = store.new_state(VERSION, 'stable', COMMIT, 'eu1011', 'c' * 64, 'd' * 64)
        data.update(changes)
        return data

    def test_missing_state_is_reported_and_nothing_is_written(self):
        self.assertEqual(store.read_state(VERSION, self.directory), ('missing', None))
        self.assertFalse(self.directory.exists())

    def test_corrupt_state_is_detected_and_quarantined_not_deleted(self):
        path = store.state_path(VERSION, self.directory)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'{"schema": 1, "truncated')
        self.assertEqual(store.read_state(VERSION, self.directory)[0], 'corrupt')
        moved = store.quarantine(VERSION, self.directory)
        self.assertFalse(path.exists())
        self.assertEqual(moved.read_bytes(), b'{"schema": 1, "truncated')

    def test_state_for_another_version_or_schema_is_corrupt(self):
        store.write_state(VERSION, dict(self.state(), version='8.8.8'), self.directory)
        self.assertEqual(store.read_state(VERSION, self.directory)[0], 'corrupt')
        store.write_state(VERSION, dict(self.state(), schema=99), self.directory)
        self.assertEqual(store.read_state(VERSION, self.directory)[0], 'corrupt')

    def test_interrupted_atomic_write_keeps_previous_state(self):
        store.write_state(VERSION, self.state(), self.directory)
        before = store.state_path(VERSION, self.directory).read_bytes()
        with patch.object(store.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                store.write_state(VERSION, self.state(commit=OTHER), self.directory)
        self.assertEqual(store.state_path(VERSION, self.directory).read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), [VERSION + '.json'])

    def test_changed_identity_is_stale_and_unobserved_fields_are_not(self):
        data = self.state()
        self.assertEqual(store.stale_fields(data, dict(commit=OTHER, inventorySha256=None)), ['commit'])
        self.assertEqual(store.stale_fields(data, dict(commit=COMMIT)), [])

    def test_invalid_version_never_reaches_the_filesystem(self):
        for bad in ('../escape', '1.2', 'v1.2.3', '1.2.3-alpha.1', ''):
            with self.assertRaises(store.StateError):
                store.state_path(bad, self.directory)

    def test_concurrent_operation_is_refused_and_owner_lock_survives(self):
        with store.OperationLock(VERSION, self.directory) as first:
            with self.assertRaises(store.StateError) as refused:
                with store.OperationLock(VERSION, self.directory):
                    pass
            self.assertIn('Another release operation holds', str(refused.exception))
            self.assertTrue(first.owned())
        self.assertFalse((self.directory / (VERSION + '.lock')).exists())


class GitHubResilienceTests(unittest.TestCase):
    def test_transient_read_failure_is_retried_within_bounds(self):
        github, sleeper = FakeGitHub(), Quiet()
        github.failures = ['GitHub query failed for x: HTTP 503', 'connection timed out']
        self.assertEqual(manager.read_github(github, 'repos/x/releases?per_page=100&page=1', sleep=sleeper), [])
        self.assertEqual(sleeper.waits, [1, 2])
        self.assertEqual(len(github.calls), 3)

    def test_not_found_is_final_and_not_retried(self):
        github, sleeper = FakeGitHub(), Quiet()
        github.failures = ['GitHub query failed for x: HTTP 404']
        with self.assertRaises(ValueError):
            manager.read_github(github, 'repos/x', sleep=sleeper)
        self.assertEqual(len(github.calls), 1)
        self.assertEqual(sleeper.waits, [])

    def test_retry_budget_is_bounded(self):
        github, sleeper = FakeGitHub(), Quiet()
        github.failures = ['HTTP 502'] * 20
        with self.assertRaises(ValueError):
            manager.read_github(github, 'repos/x', sleep=sleeper)
        self.assertEqual(len(github.calls), 1 + len(manager.RETRY_DELAYS))

    def test_delayed_listing_visibility_is_waited_for(self):
        sleeper = Quiet()
        github = FakeGitHub()
        calls = {'n': 0}
        original = github.__call__

        def lagging(path, missing_ok=False):
            if '/releases?' in path and 'page=1' in path:
                calls['n'] += 1
                github.listing = [listing_item(7, True)] if calls['n'] >= 3 else []
            return original(path, missing_ok)
        remote = remote_for(lagging, sleeper)
        found = remote.visible(TAG, delays=(2, 4, 8))
        self.assertEqual([item['id'] for item in found], [7])
        self.assertEqual(sleeper.waits, [2, 4])

    def test_expected_draft_is_recovered_by_direct_release_id_when_listing_lags(self):
        github = FakeGitHub(listing=[], direct={42: listing_item(42, True)})
        remote = remote_for(github, Quiet())
        found = remote.visible(TAG, expected_id=42, delays=(1,))
        self.assertEqual([item['id'] for item in found], [42])

    def test_successful_creation_records_the_draft_id_immediately(self):
        github = FakeGitHub(listing=[])
        persisted = []
        create = mock.Mock(side_effect=lambda: setattr(github, 'listing', [listing_item(42, True)]))
        result = manager.create_draft(remote_for(github, Quiet()), TAG, COMMIT, create,
                                      lambda stage, draft: persisted.append((stage, draft)))
        self.assertEqual(result, 42)
        create.assert_called_once_with()
        self.assertEqual(persisted[-1], ('draft-created', dict(id=42, tag=TAG, targetCommit=COMMIT)))

    def test_ambiguous_creation_is_reconciled_with_the_existing_draft(self):
        github = FakeGitHub(listing=[])

        def created_then_failed():
            github.listing = [listing_item(42, True)]
            raise subprocess.CalledProcessError(1, 'gh')
        create = mock.Mock(side_effect=created_then_failed)
        persisted = []
        result = manager.create_draft(remote_for(github, Quiet()), TAG, COMMIT, create,
                                      lambda stage, draft: persisted.append(stage))
        self.assertEqual(result, 42)
        self.assertEqual(create.call_count, 1)
        self.assertEqual(persisted[-1], 'draft-created')

    def test_ambiguous_creation_without_a_draft_is_never_retried_blindly(self):
        github, sleeper = FakeGitHub(listing=[]), Quiet()
        create = mock.Mock(side_effect=subprocess.CalledProcessError(1, 'gh'))
        persisted = []
        with self.assertRaises(manager.ReleaseError) as error:
            manager.create_draft(remote_for(github, sleeper), TAG, COMMIT, create,
                                 lambda stage, draft: persisted.append(stage))
        self.assertIn('Nothing was retried', str(error.exception))
        self.assertEqual(create.call_count, 1)
        self.assertEqual(persisted[-1], 'draft-create-unknown')
        self.assertEqual(sleeper.waits, list(manager.VISIBILITY_DELAYS))

    def test_multiple_conflicting_drafts_stop_creation_before_any_call(self):
        github = FakeGitHub(listing=[listing_item(1, True), listing_item(2, True)])
        create = mock.Mock()
        with self.assertRaises(manager.ReleaseError):
            manager.create_draft(remote_for(github, Quiet()), TAG, COMMIT, create, lambda stage, draft: None)
        create.assert_not_called()

    def test_published_release_is_never_recreated(self):
        github = FakeGitHub(listing=[listing_item(5, False)])
        create = mock.Mock()
        with self.assertRaises(manager.ReleaseError) as error:
            manager.create_draft(remote_for(github, Quiet()), TAG, COMMIT, create, lambda stage, draft: None)
        self.assertIn('never recreated', str(error.exception))
        create.assert_not_called()

    def test_creation_that_yields_two_drafts_is_refused_and_nothing_is_deleted(self):
        github = FakeGitHub(listing=[])
        create = mock.Mock(side_effect=lambda: setattr(github, 'listing',
                                                       [listing_item(1, True), listing_item(2, True)]))
        persisted = []
        with self.assertRaises(manager.ReleaseError):
            manager.create_draft(remote_for(github, Quiet()), TAG, COMMIT, create,
                                 lambda stage, draft: persisted.append(stage))
        self.assertEqual(persisted[-1], 'draft-create-unconfirmed')
        create.assert_called_once_with()


class RemoteAssetTests(unittest.TestCase):
    def test_remote_asset_digest_mismatch_blocks_publication(self):
        folder = Path(tempfile.mkdtemp(prefix='dk-assets-'))
        try:
            local = folder / 'driftkings.wotmod'
            local.write_bytes(b'approved bytes')

            class Context(object):
                def download(self, asset, target):
                    Path(target).write_bytes(b'different bytes!')
            release = dict(assets=[dict(name='driftkings.wotmod', size=len(b'approved bytes'), id=1)])
            with self.assertRaises(ValueError) as refused:
                promotion.verify_remote_assets(Context(), release, [local])
            self.assertIn('digest differs', str(refused.exception))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class ApprovalTests(unittest.TestCase):
    def gate_context(self, runs, jobs=(), approvals=()):
        responses = {
            'runs': dict(workflow_runs=runs),
            'jobs': dict(jobs=list(jobs)),
            'approvals': list(approvals),
        }

        class Context(object):
            repository = REPOSITORY

            def query(self, path, missing_ok=False):
                if 'workflows/' in path:
                    return responses['runs']
                if path.endswith('/jobs'):
                    return responses['jobs']
                if path.endswith('/approvals'):
                    return responses['approvals']
                return None
        return Context()

    def test_missing_owner_approval_is_reported(self):
        title = 'Promotion direct 9.9.9 @ %s # %s %s' % (COMMIT, 'e' * 64, 'f' * 64)
        with self.assertRaises(ValueError) as refused:
            promotion.find_gate(self.gate_context([]), VERSION, COMMIT, 'e' * 64, False, title=title, direct=True)
        self.assertIn('No approved', str(refused.exception))

    def test_gate_run_without_an_approval_is_not_accepted(self):
        title = 'Promotion direct 9.9.9 @ %s # %s %s' % (COMMIT, 'e' * 64, 'f' * 64)
        runs = [dict(display_title=title, head_branch='main', run_number=1, id=9, html_url='u')]
        jobs = [dict(name='Environment approval', conclusion='success')]
        with self.assertRaises(ValueError):
            promotion.find_gate(self.gate_context(runs, jobs, approvals=[]), VERSION, COMMIT, 'e' * 64, False,
                                title=title, direct=True)


class StatusAndResumeTests(unittest.TestCase):
    """status and resume over a disposable promoted-folder layout."""
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='dk-release-'))
        self.state_root = Path(tempfile.mkdtemp(prefix='dk-state-'))
        self.state_dir = self.state_root / 'state'   # absent until a resume writes it
        (self.folder / 'build-report.json').write_text(json.dumps(
            dict(version=VERSION, channel='stable', git=dict(commit=COMMIT, dirty=False), target='eu1011')))
        (self.folder / 'SHA256SUMS.txt').write_text('abc  driftkings.wotmod\n')
        (self.folder / 'driftkings.wotmod').write_bytes(b'package')
        self.patches = [patch.object(promotion, 'release_folder', return_value=self.folder),
                        patch.object(manager, '_tag_commit', return_value=None),
                        patch.object(manager, 'source_ready', return_value=True),
                        patch.object(manager, 'signing_state', return_value=dict(status='none', key='missing',
                                                                                 root=None)),
                        patch.object(store, 'STATE_DIRECTORY', self.state_dir)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        shutil.rmtree(self.folder, ignore_errors=True)
        shutil.rmtree(self.state_root, ignore_errors=True)

    def signed(self, ok=True):
        (self.folder / 'release.json.sig').write_text('sig')

        def signature(folder):
            if not ok:
                raise ValueError('Release manifest signature is not valid for a trusted key')
        return dict(signature=signature, prepare=lambda folder: None)

    def test_status_is_read_only_and_reports_an_unsigned_candidate(self):
        remote = remote_for(FakeGitHub(), Quiet())
        report, status, _, _ = manager.build_report(VERSION, remote, verifiers={})
        self.assertEqual(status, 'missing')
        self.assertEqual(report['stages']['build']['status'], 'done')
        self.assertEqual(report['stages']['signature']['status'], 'pending')
        # A promoted folder without signatures is broken: it must never be signed over.
        self.assertTrue(report['next'].startswith('the promoted folder is not signed'))
        self.assertEqual(list(self.state_dir.iterdir()) if self.state_dir.exists() else [], [])

    def test_status_reports_a_signed_candidate_through_verification(self):
        remote = remote_for(FakeGitHub(), Quiet())
        report, _, _, _ = manager.build_report(VERSION, remote, verifiers=self.signed())
        self.assertEqual(report['stages']['signature']['status'], 'done')
        self.assertEqual(report['stages']['verification']['status'], 'done')
        self.assertIn('validation', report['next'])

    def test_invalid_signature_is_a_blocker_not_a_pass(self):
        remote = remote_for(FakeGitHub(), Quiet())
        report, _, _, _ = manager.build_report(VERSION, remote, verifiers=self.signed(ok=False))
        self.assertEqual(report['stages']['signature']['status'], 'blocked')
        self.assertTrue(any(item.startswith('signature') for item in report['blockers']))

    def test_conflicting_drafts_are_blockers_and_nothing_is_deleted(self):
        github = FakeGitHub(listing=[listing_item(1, True), listing_item(2, True)])
        report, _, _, _ = manager.build_report(VERSION, remote_for(github, Quiet()), verifiers={})
        self.assertTrue(any('2 drafts' in item for item in report['blockers']))
        self.assertIn('resolve the 2 drafts', report['next'])
        self.assertTrue(all('/releases' in path for path in github.calls))  # reads only

    def test_published_release_needs_nothing(self):
        github = FakeGitHub(listing=[listing_item(5, False)])
        report, _, _, _ = manager.build_report(VERSION, remote_for(github, Quiet()), verifiers=self.signed())
        self.assertEqual(report['stages']['publication']['status'], 'done')
        self.assertEqual(report['next'], 'published; nothing to do')

    def test_resume_records_the_observed_stages_and_the_draft(self):
        github = FakeGitHub(listing=[listing_item(42, True)])
        code = manager.command_resume(VERSION, remote=remote_for(github, Quiet()), verifiers=self.signed())
        self.assertEqual(code, 0)
        status, data = store.read_state(VERSION, self.state_dir)
        self.assertEqual(status, 'ok')
        self.assertEqual(data['draft']['id'], 42)
        self.assertIn('build', data['stages'])
        self.assertIn('signature', data['stages'])

    def test_resume_replaces_stale_state_when_the_artifact_identity_changed(self):
        stale = store.new_state(VERSION, 'stable', COMMIT, 'eu1011', 'c' * 64, None)
        store.write_state(VERSION, stale, self.state_dir)
        remote = remote_for(FakeGitHub(), Quiet())
        manager.command_resume(VERSION, remote=remote, verifiers={})
        _, data = store.read_state(VERSION, self.state_dir)
        self.assertNotEqual(data['inventorySha256'], 'c' * 64)

    def test_resume_moves_a_corrupt_state_aside_and_continues(self):
        path = store.state_path(VERSION, self.state_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('not json')
        manager.command_resume(VERSION, remote=remote_for(FakeGitHub(), Quiet()), verifiers={})
        self.assertTrue(any(p.name.startswith(VERSION + '.json.corrupt-') for p in self.state_dir.iterdir()))
        self.assertEqual(store.read_state(VERSION, self.state_dir)[0], 'ok')

    def test_resume_keeps_a_recorded_draft_that_is_not_visible_and_notes_it(self):
        store.write_state(VERSION, dict(store.new_state(VERSION, 'stable', COMMIT, 'eu1011', 'x', None),
                                        inventorySha256=None,
                                        draft=dict(id=77, tag=TAG, targetCommit=COMMIT)), self.state_dir)
        manager.command_resume(VERSION, remote=remote_for(FakeGitHub(listing=[]), Quiet()), verifiers={})
        _, data = store.read_state(VERSION, self.state_dir)
        self.assertEqual(data['draft']['id'], 77)
        self.assertEqual(data['draft']['status'], 'not visible on GitHub')

    def test_remote_error_is_reported_as_a_blocker_not_a_crash(self):
        class Broken(object):
            repository = REPOSITORY

            def listed(self, tag):
                raise ValueError('GitHub query failed for x: HTTP 401')
        report, _, _, _ = manager.build_report(VERSION, Broken(), verifiers={})
        self.assertTrue(any(item.startswith('GitHub:') for item in report['blockers']))


if __name__ == '__main__':
    unittest.main()
