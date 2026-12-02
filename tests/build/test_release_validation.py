"""Validation draft (release.py validate) and the isolated K2 executor, against synthetic fixtures.

Real: manifest and inventory signatures (the client signature module with a synthetic key in TRUSTED_KEYS),
previous-release discovery and verification, the K2 LocalRunner (disposable trees, stand-in parent, fault hold,
retry), the judge, evidence binding and re-verification, the validate command and the advisory state.
Synthetic: the GitHub listing and downloads, the Python 2.7 schedule worker and the helper (small Python scripts
honouring the same request and result contracts), the parent process, and suite output. No production key, no
network, no game, no real installation.
"""
import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import k2_validation as k2  # noqa: E402
from build_tools import release  # noqa: E402
from build_tools import release_state as state_store  # noqa: E402
from build_tools import sign_release  # noqa: E402
from build_tools import validation_record as record  # noqa: E402
from build_tools.compiler import version_contract  # noqa: E402

SEED, OTHER_SEED = bytes(range(32)), bytes(range(1, 33))
GAME = '2.4.2.1'
STABLE, BETA, PREVIOUS = '1.2.3', '1.2.3-beta.4', '1.2.2'
COMMIT, OTHER_COMMIT = 'a' * 40, 'd' * 40
HELPER = b'MZ synthetic helper for K2 tests'
PARSE = version_contract().Version


def digest(data):
    return hashlib.sha256(data).hexdigest()


def package(version, helper=HELPER):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('meta.xml', '<root><version>%s</version></root>' % version)
        archive.writestr(k2.HELPER_ENTRY, helper)
        archive.writestr(k2.HELPER_INFO, json.dumps(dict(schema=1, size=len(helper), sha256=digest(helper))))
    return buffer.getvalue()


def make_release(folder, module, version, channel='stable', commit=COMMIT, seed=SEED, manifest_version=None,
                 realm='EU', build='1011'):
    """A signed release folder: manifest, inventory, package, distribution and build report."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    wotmod = package(version)
    (folder / 'driftkings.wotmod').write_bytes(wotmod)
    distribution = 'Driftkings-%s-WoT-%s.zip' % (version, GAME)
    (folder / distribution).write_bytes(b'distribution ' + wotmod)
    (folder / 'build-report.json').write_text(json.dumps(dict(
        git=dict(commit=commit), target='%s%s' % (realm.lower(), build), realm=realm,
        source_client=dict(realm=realm, build=build, revision='2672068'), runtime_realms=['ASIA', 'CN', 'EU', 'NA'])),
        encoding='utf-8')
    manifest = dict(schema=2, version=manifest_version or version, channel=channel, gameVersion=GAME,
                    file='driftkings.wotmod', size=len(wotmod), sha256=digest(wotmod),
                    download='https://example.invalid/releases/download/v%s/driftkings.wotmod' % version)
    (folder / 'release.json').write_text(json.dumps(manifest), encoding='utf-8')
    names = sorted(path.name for path in folder.iterdir() if path.is_file() and not path.name.endswith('.sig'))
    (folder / 'SHA256SUMS.txt').write_text(''.join('%s  %s\n' % (digest((folder / name).read_bytes()), name)
                                                   for name in names if name != 'SHA256SUMS.txt'), encoding='utf-8')
    for name in ('release.json', 'SHA256SUMS.txt'):
        signed = base64.b64encode(module.sign(seed, (folder / name).read_bytes()))
        (folder / (name + '.sig')).write_bytes(signed)
    return folder


class SyntheticCase(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp(prefix='dk-k2-test-'))
        self.addCleanup(shutil.rmtree, str(self.temp), True)
        self.module = sign_release.load_signature()
        self.module.TRUSTED_KEYS = (self.module.public_key(SEED).hex(),)
        self.candidate = make_release(self.temp / 'candidate', self.module, STABLE)
        self.official = make_release(self.temp / 'official' / PREVIOUS, self.module, PREVIOUS)
        self.downloads = []
        self.releases = [self.listing('v' + STABLE), self.listing('v' + PREVIOUS, self.official),
                         self.listing('v1.2.1'), self.listing('v1.2.4-beta.1', prerelease=True),
                         self.listing('v1.2.9', draft=True)]

    def listing(self, tag, folder=None, prerelease=False, draft=False):
        assets = []
        if folder is not None:
            assets = [dict(name=name, size=(folder / name).stat().st_size) for name in k2.PREVIOUS_ASSETS]
        return dict(tag_name=tag, id=hash(tag) & 0xffff, prerelease=prerelease, draft=draft, assets=assets)

    def query(self, path):
        return self.releases if path.endswith('page=1') else []

    def download(self, repository, tag, name, destination):
        self.downloads.append((tag, name))
        shutil.copy(str(self.official / name), str(Path(destination) / name))


class PreviousDiscovery(SyntheticCase):
    def obtain(self, **changes):
        options = dict(repository='owner/repo', candidate_version=STABLE, folder=self.temp / 'previous',
                       signature=self.module, query=self.query, download=self.download, parse_version=PARSE)
        options.update(changes)
        return k2.obtain_previous(**options)

    def test_selects_newest_published_stable_below_candidate(self):
        chosen = k2.select_previous(self.releases, STABLE, PARSE)
        self.assertEqual(chosen['tag_name'], 'v' + PREVIOUS)

    def test_beta_candidate_upgrades_from_stable_below_its_release(self):
        self.assertEqual(k2.select_previous(self.releases, '1.2.4-beta.2', PARSE)['tag_name'], 'v' + STABLE)

    def test_no_eligible_stable_is_refused(self):
        with self.assertRaises(k2.K2Error):
            k2.select_previous(self.releases[2:3], '1.2.0', PARSE)

    def test_download_and_verification_establish_previous_identity(self):
        previous = self.obtain()
        self.assertEqual(previous['version'], PREVIOUS)
        self.assertEqual(previous['tag'], 'v' + PREVIOUS)
        self.assertEqual(previous['wotmodSha256'], digest((self.official / 'driftkings.wotmod').read_bytes()))
        self.assertEqual(sorted(name for _, name in self.downloads), sorted(k2.PREVIOUS_ASSETS))

    def test_verified_downloads_are_reused(self):
        self.obtain()
        self.downloads.clear()
        self.obtain()
        self.assertEqual(self.downloads, [])

    def test_download_failure_is_refused(self):
        def failing(*args):
            raise OSError('network down')
        with self.assertRaisesRegex(k2.K2Error, 'Download'):
            self.obtain(download=failing)

    def test_missing_official_asset_is_refused(self):
        self.releases[1]['assets'] = self.releases[1]['assets'][:-1]
        with self.assertRaisesRegex(k2.K2Error, 'lacks official assets'):
            self.obtain()

    def test_size_mismatch_is_refused(self):
        self.releases[1]['assets'][4]['size'] += 1
        with self.assertRaisesRegex(k2.K2Error, 'size'):
            self.obtain()

    def test_untrusted_signature_is_refused(self):
        make_release(self.official, self.module, PREVIOUS, seed=OTHER_SEED)
        self.releases[1] = self.listing('v' + PREVIOUS, self.official)
        with self.assertRaisesRegex(k2.K2Error, 'does not verify'):
            self.obtain()

    def test_manifest_naming_another_version_is_refused(self):
        make_release(self.official, self.module, PREVIOUS, manifest_version='1.2.1')
        self.releases[1] = self.listing('v' + PREVIOUS, self.official)
        with self.assertRaisesRegex(k2.K2Error, 'expected 1.2.2'):
            self.obtain()

    def test_tampered_package_is_refused(self):
        self.obtain()
        path = self.temp / 'previous' / PREVIOUS / 'driftkings.wotmod'
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(bytes(data))
        with self.assertRaises(k2.K2Error):
            k2.verify_release_folder(path.parent, self.module, version=PREVIOUS, channel='stable')


FAKE_WORKER = textwrap.dedent('''
    import hashlib, io, json, os, shutil, sys, zipfile
    request = json.load(open(sys.argv[1]))
    candidate, game = request['candidate'], request['game']
    manifest = json.load(open(os.path.join(candidate, 'release.json')))
    name = 'Driftkings-%s-WoT-%s.zip' % (manifest['version'], manifest['gameVersion'])
    stage = os.path.join(game, 'mods', 'configs', 'driftkings', 'cache', 'update', 'download-' + manifest['version'])
    os.makedirs(stage)
    ready = os.path.join(stage, 'driftkings.wotmod.ready')
    shutil.copy(os.path.join(candidate, 'driftkings.wotmod'), ready)
    shutil.copy(os.path.join(candidate, 'release.json'), os.path.join(stage, 'release.json'))
    helper = zipfile.ZipFile(request['previousWotmod']).read('res/gui/driftkings/updater/Driftkings.UpdateInstaller.exe')
    open(os.path.join(stage, 'Driftkings.UpdateInstaller.exe'), 'wb').write(helper)
    ticket = dict(schema=2, gameVersion=request['gameVersion'], version=manifest['version'],
                  installedVersion=request['installed'], owned=['mods/%s/driftkings.wotmod' % request['gameVersion']],
                  inventory=dict(files=[dict(path='driftkings.wotmod', sha256=manifest['sha256'])]))
    json.dump(ticket, open(os.path.join(stage, 'install.json'), 'w'))
    sha = lambda p: hashlib.sha256(open(p, 'rb').read()).hexdigest()
    distribution = os.path.join(candidate, name)
    print(json.dumps(dict(scheduled=True, launchArgs=['helper', stage, '1'], stage=stage, ticketSchema=2,
                          distribution=dict(name=name, sha256=sha(distribution), size=os.path.getsize(distribution)),
                          helperStagedSha256=sha(os.path.join(stage, 'Driftkings.UpdateInstaller.exe')))))
''')

# Honours the helper result contract: prepared, then installed or rolledBack/installFailed with exit 1.
FAKE_HELPER = textwrap.dedent('''
    import json, os, sys, time
    stage = sys.argv[1]
    def result(status, error=None):
        json.dump(dict(schema=1, status=status, error=error, helperPid=os.getpid()),
                  open(os.path.join(stage, 'result.json'), 'w'))
    result('prepared')
    time.sleep(1.0)
    ticket = json.load(open(os.path.join(stage, 'install.json')))
    game = os.path.abspath(os.path.join(stage, *(['..'] * 6)))
    target = os.path.join(game, 'mods', ticket['gameVersion'], 'driftkings.wotmod')
    staged = os.path.join(stage, 'new-0')
    data = open(os.path.join(stage, 'driftkings.wotmod.ready'), 'rb').read()
    open(staged, 'wb').write(data)
    try:
        os.replace(staged, target)
    except OSError:
        result('rolledBack', 'installFailed')
        sys.exit(1)
    receipt = os.path.join(game, 'mods', 'configs', 'driftkings', 'cache', 'update',
                           'ownership.%s.json' % ticket['gameVersion'])
    json.dump(dict(schema=1, inventory=ticket['inventory'], owned=ticket['owned']), open(receipt, 'w'))
    result('installed')
''')


class ExecutorCase(SyntheticCase):
    def setUp(self):
        super(ExecutorCase, self).setUp()
        scripts = self.temp / 'scripts'
        scripts.mkdir()
        (scripts / 'worker.py').write_text(FAKE_WORKER, encoding='utf-8')
        (scripts / 'helper.py').write_text(FAKE_HELPER, encoding='utf-8')
        (scripts / 'stand-in.exe').write_bytes(b'stand-in')
        self.scripts = scripts
        self.output = self.temp / 'k2'

    def local_runner(self):
        return k2.LocalRunner(worker=[sys.executable, str(self.scripts / 'worker.py')],
                              stand_in=self.scripts / 'stand-in.exe',
                              parent_command=lambda game: [sys.executable, '-c', 'import time; time.sleep(60)'],
                              helper_command=lambda helper: [sys.executable, str(self.scripts / 'helper.py')],
                              game_check=lambda: False, prepared_timeout=20, helper_timeout=60)

    def execute(self, runner=None, folder=None):
        return k2.execute(folder or self.candidate, self.output, 'owner/repo', runner=runner or self.local_runner(),
                          signature=self.module, query=self.query, download=self.download, parse_version=PARSE,
                          game_check=lambda: False)

    def verify(self, folder=None):
        return k2.verify_evidence(self.output, folder or self.candidate, signature=self.module, parse_version=PARSE)


@unittest.skipUnless(os.name == 'nt', 'the fault hold relies on Windows file sharing')
class LocalExecutor(ExecutorCase):
    """The actual executor and LocalRunner, run end to end against synthetic worker, helper and parent."""

    def test_install_failure_retry_pass_and_evidence_verifies(self):
        result = self.execute()
        self.assertTrue(result['passed'], result['phases'])
        self.assertEqual([item['phase'] for item in result['phases']], ['install', 'failure', 'retry'])
        self.assertEqual(result['previous']['version'], PREVIOUS)
        self.assertEqual(result['helper']['sha256'], digest(HELPER))
        verified, reason = self.verify()
        self.assertIsNotNone(verified, reason)
        failure = json.loads((self.output / 'evidence' / result['run'] / 'failure.json').read_text(encoding='utf-8'))
        self.assertEqual(failure['resultFinal']['status'], 'rolledBack')
        self.assertEqual(failure['targetSha256'], digest((self.official / 'driftkings.wotmod').read_bytes()))
        self.assertEqual(failure['configNow'], failure['configBefore'])
        retry = json.loads((self.output / 'evidence' / result['run'] / 'retry.json').read_text(encoding='utf-8'))
        self.assertEqual(retry['resultBefore']['status'], 'rolledBack')
        self.assertEqual(retry['receipt']['owned'], retry['ticket']['owned'])

    def test_tampered_phase_report_is_rejected(self):
        result = self.execute()
        path = self.output / 'evidence' / result['run'] / 'install.json'
        report = json.loads(path.read_text(encoding='utf-8'))
        report['targetSha256'] = 'f' * 64
        path.write_text(json.dumps(report), encoding='utf-8')
        verified, reason = self.verify()
        self.assertIsNone(verified)
        self.assertIn('changed', reason)

    def test_result_claiming_pass_over_failing_reports_is_rejected(self):
        result = self.execute()
        path = self.output / 'evidence' / result['run'] / 'retry.json'
        report = json.loads(path.read_text(encoding='utf-8'))
        report['helperExitCode'] = 1
        path.write_text(json.dumps(report), encoding='utf-8')
        stored = json.loads((self.output / k2.RESULT_NAME).read_text(encoding='utf-8'))
        stored['evidence']['evidence/%s/retry.json' % result['run']] = k2.sha(path)
        (self.output / k2.RESULT_NAME).write_text(json.dumps(stored), encoding='utf-8')
        verified, reason = self.verify()
        self.assertIsNone(verified)
        self.assertIn('verdicts differ', reason)


class InjectedRunner(object):
    """Passing raw reports that follow the documented contract; records every request."""
    name = 'injected'

    def __init__(self, case, broken=None):
        self.case, self.broken, self.requests = case, broken, []

    def __call__(self, request):
        self.requests.append(request)
        candidate = self.case.candidate
        inventory = k2.read_inventory(candidate)
        name = 'Driftkings-%s-WoT-%s.zip' % (STABLE, GAME)
        new = digest((candidate / 'driftkings.wotmod').read_bytes())
        old = digest((self.case.official / 'driftkings.wotmod').read_bytes())
        config = {key: 'x' for key in k2.CONFIG_FIXTURES}
        ticket = dict(inventory=dict(files=[]), owned=['mods/%s/driftkings.wotmod' % GAME])
        report = dict(phase=request['phase'], environment=request['environment'], configBefore=config,
                      configNow=dict(config), leftovers=[], schedule=None, ticket=ticket,
                      resultPrepared=dict(status='prepared', helperPid=7), resultBefore=None)
        if request['schedule']:
            report['schedule'] = dict(scheduled=True, launchArgs=['h', 's', '1'], helperStagedSha256=digest(HELPER),
                                      distribution=dict(name=name, sha256=inventory[name]))
        if request['phase'] == 'failure':
            report.update(helperExitCode=1, resultFinal=dict(status='rolledBack', error='installFailed', helperPid=7),
                          targetSha256=old, receipt=None)
        else:
            report.update(helperExitCode=0, resultFinal=dict(status='installed', error=None, helperPid=7),
                          targetSha256=new, receipt=dict(schema=1, inventory=ticket['inventory'], owned=ticket['owned']))
            if request['phase'] == 'retry':
                report['resultBefore'] = dict(status='rolledBack')
        if self.broken == request['phase']:
            report['configNow'] = dict(config, **{'main.json': 'changed'})
        return report


class ExecutorContract(ExecutorCase):
    def test_requests_follow_the_phase_contract(self):
        runner = InjectedRunner(self)
        self.execute(runner)
        phases = [(item['phase'], item['environment'], item['fresh'], item['schedule'], item['fault'])
                  for item in runner.requests]
        self.assertEqual(phases, [phase for phase in k2.PHASES])
        for item in runner.requests:
            self.assertTrue(item['isolated'])
            self.assertEqual(item['previousVersion'], PREVIOUS)
            self.assertEqual(item['gameVersion'], GAME)

    def test_injected_reports_pass_and_verify(self):
        result = self.execute(InjectedRunner(self))
        self.assertTrue(result['passed'])
        verified, reason = self.verify()
        self.assertIsNotNone(verified, reason)

    def test_configuration_change_fails_the_phase(self):
        result = self.execute(InjectedRunner(self, broken='install'))
        self.assertFalse(result['passed'])
        self.assertIn('configuration', ' '.join(result['phases'][0]['reasons']))
        self.assertIsNone(self.verify()[0])

    def test_missing_report_fields_fail(self):
        self.assertTrue(k2.judge('install', {}, dict(candidateSha256='', previousSha256='', helperSha256='',
                                                     inventory={})))
        self.assertTrue(k2.judge('install', dict(phase='retry'), {}))

    def test_running_game_stops_before_anything(self):
        runner = InjectedRunner(self)
        with self.assertRaises(k2.K2Error):
            k2.execute(self.candidate, self.output, 'owner/repo', runner=runner, signature=self.module,
                       query=self.query, download=self.download, parse_version=PARSE, game_check=lambda: True)
        self.assertEqual(runner.requests, [])
        self.assertEqual(self.downloads, [])


class EvidenceIntegrity(ExecutorCase):
    def setUp(self):
        super(EvidenceIntegrity, self).setUp()
        self.result = self.execute(InjectedRunner(self))

    def stored(self):
        return json.loads((self.output / k2.RESULT_NAME).read_text(encoding='utf-8'))

    def rewrite(self, **changes):
        stored = self.stored()
        stored.update(changes)
        (self.output / k2.RESULT_NAME).write_text(json.dumps(stored), encoding='utf-8')

    def test_missing_evidence(self):
        (self.output / k2.RESULT_NAME).unlink()
        self.assertEqual(self.verify(), (None, 'no K2 evidence'))

    def test_rebuilt_candidate_makes_evidence_stale(self):
        make_release(self.candidate, self.module, STABLE, commit=OTHER_COMMIT)
        verified, reason = self.verify()
        self.assertIsNone(verified)
        self.assertIn('another candidate', reason)

    def test_other_executor_version_is_rejected(self):
        with mock.patch.object(k2, 'EXECUTOR_VERSION', '99'):
            self.assertIn('executor', self.verify()[1])

    def test_other_trusted_keys_are_rejected(self):
        self.rewrite(trustedKeys=['0' * 64])
        self.assertIn('trusted keys', self.verify()[1])

    def test_previous_identity_mismatch_is_rejected(self):
        previous = self.stored()['previous']
        previous['wotmodSha256'] = 'e' * 64
        self.rewrite(previous=previous)
        self.assertIn('previous release identity differs', self.verify()[1])

    def test_missing_previous_asset_is_rejected(self):
        (self.output / 'previous' / PREVIOUS / 'SHA256SUMS.txt.sig').unlink()
        self.assertIn('does not verify', self.verify()[1])

    def test_helper_identity_mismatch_is_rejected(self):
        self.rewrite(helper=dict(sha256='0' * 64, size=1))
        self.assertIn('helper identity', self.verify()[1])

    def test_missing_phase_report_is_rejected(self):
        evidence = self.stored()['evidence']
        evidence.pop('evidence/%s/retry.json' % self.result['run'])
        self.rewrite(evidence=evidence)
        self.assertIn('incomplete', self.verify()[1])

    def test_pass_flag_without_passing_verdicts_is_rejected(self):
        phases = self.stored()['phases']
        phases[1]['passed'] = False
        self.rewrite(phases=phases)
        self.assertIn('verdicts differ', self.verify()[1])

    def test_previous_newer_than_candidate_is_rejected(self):
        previous = self.stored()['previous']
        previous['version'] = '9.9.9'
        self.rewrite(previous=previous)
        self.assertIn('not older', self.verify()[1])


def facts_for(version, folder, **changes):
    folder = Path(folder)
    channel = 'beta' if '-' in version else 'stable'
    facts = dict(version=version, channel=channel, tag='v' + version, folder=str(folder), folderExists=True,
                 remoteChecked=False, commit=COMMIT, target='eu1011',
                 wotmodSha256=digest((folder / 'driftkings.wotmod').read_bytes()),
                 inventorySha256=digest((folder / 'SHA256SUMS.txt').read_bytes()), recordSha256=None, decision=None,
                 signed=True, verified=True, signatureError=None, verifyError=None, drafts=[], published=[],
                 run=None, runs=[])
    facts.update(changes)
    return facts


class ValidateCase(SyntheticCase):
    def setUp(self):
        super(ValidateCase, self).setUp()
        self.state = self.temp / 'state'
        self.validation = self.temp / 'validation'
        self.k2_calls = []
        self.k2_result = (None, 'no K2 evidence')
        self.suite_output = (0, 'Ran 12 tests in 0.5s\n\nOK')
        self.suite_calls = []
        patches = [mock.patch.object(state_store, 'STATE_DIRECTORY', self.state),
                   mock.patch.object(release, 'VALIDATION_ROOT', self.validation),
                   mock.patch.object(release, '_repository', return_value='owner/repo')]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def k2_execute(self, folder, output, repository):
        self.k2_calls.append(output)

    def k2_verify(self, output, folder):
        return self.k2_result

    def suite_runner(self, argv):
        self.suite_calls.append(argv)
        return self.suite_output

    def validate(self, version=STABLE, facts=None, run_suites=False, run_k2=False, ci=None, checkout=None,
                 impact_git=None):
        facts = facts or facts_for(version, self.candidate)

        def no_history(*args):
            raise OSError('no git history in this test')
        messages = []
        ci_result = ci if ci is not None else (lambda *args, **kwargs: ['https://github.example/runs/1'])
        with mock.patch.object(release, 'observe', lambda *args, **kwargs: facts), \
                mock.patch.object(release.publisher, 'require_green_ci', side_effect=ci_result):
            code = release.command_validate(version, run_suites=run_suites, run_k2=run_k2,
                                            suite_runner=self.suite_runner, k2_execute=self.k2_execute,
                                            k2_verify=self.k2_verify, say=messages.append,
                                            checkout=checkout or (COMMIT, 't' * 40, True),
                                            impact_git=impact_git or no_history,
                                            impact_published=lambda tag: tag == 'v1.2.2')
        self.assertEqual(code, 0)
        folder = self.validation / version
        text = (folder / 'validation-record.md').read_text(encoding='utf-8')
        summary = json.loads((folder / 'validation-summary.json').read_text(encoding='utf-8'))
        return text, summary, messages[-1]

    def row(self, text, name):
        for line in text.splitlines():
            cells = [cell.strip() for cell in line.strip('|').split('|')]
            if cells and cells[0] == name:
                return cells
        self.fail('no row ' + name)


class Impact(ValidateCase):
    def history(self, listing):
        def run(*args):
            if args[:2] == ('tag', '--list'):
                return 'v1.2.2\n'
            if args[0] == 'rev-list':
                return 'b' * 40
            if 'diff' in args:
                return listing
            raise OSError(args)
        return run

    def test_unknown_impact_targets_every_row_and_claims_nothing(self):
        text, summary, message = self.validate()
        self.assertIn('unknown', summary['impact']['summary'])
        self.assertEqual(self.row(text, 'battle.markers')[-1], 'Impact unknown: full policy')
        self.assertIn('Change impact: unknown; full policy applies', message)
        self.assertNotIn('| PASS | -', text)

    def test_targeted_rows_are_noted_and_results_stay_not_tested(self):
        text, summary, message = self.validate(impact_git=self.history('M\0mod/res/gui/gameface/x.js\0'))
        self.assertEqual(summary['impact']['categories'], ['gameface'])
        self.assertIn('Targeted by change impact (gameface)', self.row(text, 'ui.gameface')[-1])
        self.assertIn('Not targeted', self.row(text, 'battle.markers')[-1])
        self.assertEqual(set(self.row(text, 'ui.gameface')[3:-1]), {'NOT TESTED'})
        self.assertIn('Change impact: ', message)
        self.assertIn('distributed product affected', message)

    def test_tooling_only_change_is_reported_runtime_unaffected(self):
        _, summary, message = self.validate(impact_git=self.history('M\0build_tools/release.py\0'))
        self.assertTrue(summary['impact']['runtimeUnaffected'])
        self.assertFalse(summary['impact']['releaseRequired'])
        self.assertIn('distributed runtime unaffected', message)


class Drafts(ValidateCase):
    def test_stable_and_beta_identity_with_pending_decision(self):
        text, summary, _ = self.validate(STABLE)
        self.assertIn('| Estável alvo | 1.2.3 |', text)
        self.assertIn('| Decisão | PENDING |', text)
        beta = make_release(self.temp / 'beta', self.module, BETA, channel='beta')
        text, _, _ = self.validate(BETA, facts=facts_for(BETA, beta))
        self.assertIn('| Estável alvo | 1.2.3 |', text)
        self.assertIn('| Decisão | PENDING |', text)

    def test_full_catalogue_and_pending_regions(self):
        text, _, _ = self.validate()
        for name, _, _ in record.IN_GAME:
            self.assertIn('| %s |' % name, text)
        for region in record.PRODUCTION_REGIONS:
            self.assertEqual(self.row(text, region)[1], 'PENDING')

    def test_draft_is_outside_docs_releases_and_publication_gate_still_refuses(self):
        text, summary, _ = self.validate()
        self.assertFalse((ROOT / record.RECORD_FOLDER / ('%s-validation.md' % STABLE)).exists())
        with self.assertRaises(ValueError):
            record.evaluate(text, STABLE, STABLE, COMMIT)
        self.assertTrue(any('PENDING' in problem for problem in summary['problems']))

    def test_evidence_references_are_recorded_in_advisory_state(self):
        self.validate()
        status, state = state_store.read_state(STABLE, self.state)
        self.assertEqual(status, 'ok')
        self.assertIn('validationDraft', state['evidence'])
        self.assertEqual(state['evidence']['k2']['status'], 'not tested')


class Regions(ValidateCase):
    def setUp(self):
        super(Regions, self).setUp()
        self.blobs = {'docs/releases/2.4.2.1-na1012-inputs.md': 'f' * 40}
        patch = mock.patch.object(release, '_blob', lambda commit, path: self.blobs.get(path))
        patch.start()
        self.addCleanup(patch.stop)

    def test_regional_build_and_input_evidence_from_trusted_inputs(self):
        text, _, _ = self.validate()
        eu, na = self.row(text, 'EU'), self.row(text, 'NA')
        self.assertEqual(eu[1], 'PENDING')
        self.assertIn('revisão 2672068', eu[2])
        self.assertIn('[automated build, bound to package', eu[5])
        self.assertEqual(na[2], '#1012')
        self.assertIn('docs/releases/2.4.2.1-na1012-inputs.md at %s blob ffffffffffff' % COMMIT[:12], na[5])
        self.assertIn('not bound to this candidate', na[5])
        self.assertIn('runtime NOT TESTED', na[5])

    def test_inputs_document_alone_never_carries_the_candidate_digest_or_a_decision(self):
        facts = facts_for(STABLE, self.candidate, verified=False, verifyError='bad inventory')
        text, _, _ = self.validate(facts=facts)
        na = self.row(text, 'NA')
        self.assertEqual(na[1], 'PENDING')
        self.assertNotIn(facts['wotmodSha256'], na[5])
        self.assertNotIn('evidence=', na[5])

    def test_document_absent_at_candidate_commit_is_not_cited(self):
        self.blobs.clear()
        text, _, _ = self.validate()
        self.assertNotIn('inputs.md', self.row(text, 'NA')[5])
        self.assertIn('NOT TESTED', self.row(text, 'NA')[5])

    def test_owner_flipping_a_region_on_unbound_evidence_is_still_refused(self):
        facts = facts_for(STABLE, self.candidate, verified=False, verifyError='bad inventory')
        text, _, _ = self.validate(facts=facts)
        lines = []
        for line in text.splitlines():
            if line.startswith('| NA |'):
                line = line.replace('| PENDING |', '| SOURCE VERIFIED |', 1)
            lines.append(line)
        with self.assertRaisesRegex(ValueError, 'Region NA'):
            record.evaluate('\n'.join(lines) + '\n', STABLE, STABLE, COMMIT)

    def test_unverified_candidate_contributes_no_build_report_evidence(self):
        facts = facts_for(STABLE, self.candidate, verified=False, verifyError='bad inventory')
        text, _, _ = self.validate(facts=facts)
        self.assertNotIn('[automated build]', self.row(text, 'EU')[5])
        self.assertEqual(self.row(text, 'EU')[1], 'PENDING')

    def test_build_report_not_in_signed_inventory_is_ignored(self):
        (self.candidate / 'build-report.json').write_text('{"realm": "EU"}', encoding='utf-8')
        text, _, _ = self.validate()
        self.assertNotIn('[automated build]', self.row(text, 'EU')[5])


class AutomatedRows(ValidateCase):
    def test_ci_and_signature(self):
        text, _, _ = self.validate()
        self.assertEqual(self.row(text, 'auto.ci')[2], 'PASS')
        self.assertEqual(self.row(text, 'auto.signature')[2], 'PASS')

    def test_ci_failure_and_unreachable(self):
        def failing(*args, **kwargs):
            raise ValueError('GitHub Actions did not pass')
        text, summary, _ = self.validate(ci=failing)
        self.assertEqual(self.row(text, 'auto.ci')[2], 'FAIL')

        def unreachable(*args, **kwargs):
            raise OSError('reset')
        text, _, _ = self.validate(ci=unreachable)
        self.assertEqual(self.row(text, 'auto.ci')[2], 'NOT TESTED')

    def test_invalid_signature_fails(self):
        facts = facts_for(STABLE, self.candidate, verified=False, signed=False, signatureError='bad signature')
        text, _, _ = self.validate(facts=facts)
        self.assertEqual(self.row(text, 'auto.signature')[2], 'FAIL')

    def test_suites_run_at_candidate_commit_and_are_reused(self):
        text, _, _ = self.validate(run_suites=True)
        for name, _ in release.SUITES:
            self.assertEqual(self.row(text, name)[2], 'PASS', name)
        self.assertEqual(len(self.suite_calls), 4)
        artifacts = [argv for argv in self.suite_calls if 'artifacts' in argv][0]
        self.assertIn(str(self.candidate / 'driftkings.wotmod'), artifacts)
        self.suite_calls.clear()
        text, summary, _ = self.validate()
        self.assertEqual(self.suite_calls, [])
        self.assertEqual(self.row(text, 'auto.build')[2], 'PASS')
        self.assertTrue(summary['suites']['auto.build']['reused'])

    def test_suite_evidence_from_another_tree_is_stale(self):
        self.validate(run_suites=True)
        text, summary, _ = self.validate(checkout=(COMMIT, 'u' * 40, True))
        self.assertEqual(self.row(text, 'auto.build')[2], 'NOT TESTED')
        self.assertTrue(any('stale' in note for note in summary['notes']))

    def test_untracked_files_make_the_checkout_unclean(self):
        outputs = {('rev-parse', 'HEAD'): COMMIT, ('rev-parse', 'HEAD^{tree}'): 't' * 40,
                   ('status', '--porcelain', '--untracked-files=all'): '?? tests/build/test_imported.py'}
        with mock.patch.object(release, '_git', lambda *args: outputs[args]):
            self.assertEqual(release.checkout_identity(), (COMMIT, 't' * 40, False))

    def test_suites_refuse_another_commit_or_dirty_checkout(self):
        text, _, _ = self.validate(run_suites=True, checkout=(OTHER_COMMIT, 't' * 40, True))
        self.assertEqual(self.row(text, 'auto.build')[2], 'NOT TESTED')
        text, _, _ = self.validate(run_suites=True, checkout=(COMMIT, 't' * 40, False))
        self.assertEqual(self.row(text, 'auto.runtime')[2], 'NOT TESTED')
        self.assertEqual(self.suite_calls, [])

    def test_success_without_test_summary_is_not_a_pass(self):
        self.suite_output = (0, 'done')
        text, _, _ = self.validate(run_suites=True)
        self.assertEqual(self.row(text, 'auto.build')[2], 'NOT TESTED')

    def test_failing_suite_is_fail(self):
        self.suite_output = (1, 'Ran 3 tests in 0.1s\n\nFAILED (failures=1)')
        text, summary, _ = self.validate(run_suites=True)
        self.assertEqual(self.row(text, 'auto.build')[2], 'FAIL')
        self.assertTrue(any('Automatic check failed: auto.build' in problem for problem in summary['problems']))

    def test_tampered_suite_evidence_is_not_reused(self):
        self.validate(run_suites=True)
        path = self.validation / STABLE / 'suites' / 'auto.build.json'
        stored = json.loads(path.read_text(encoding='utf-8'))
        stored['outputTail'] = 'Ran 999 tests in 1s\nOK'
        path.write_text(json.dumps(stored), encoding='utf-8')
        text, _, _ = self.validate()
        self.assertEqual(self.row(text, 'auto.build')[2], 'NOT TESTED')


class K2Rows(ValidateCase):
    def verified(self):
        return (dict(run='20261202T000000Z', previous=dict(version=PREVIOUS), helper=dict(sha256=digest(HELPER)),
                     phases=[dict(phase=name, passed=True) for name, _, _, _, _ in k2.PHASES]),
                'verified for this exact candidate against v%s' % PREVIOUS)

    def test_no_evidence_without_flag_is_not_tested_and_never_runs(self):
        text, summary, message = self.validate()
        self.assertEqual(self.k2_calls, [])
        self.assertTrue(summary['k2']['text'].startswith('NOT TESTED'))
        self.assertIn('| K2 | BLOCKER | OPEN |', text)
        self.assertIn('--k2', message)

    def test_flag_runs_executor_then_verifies_its_output(self):
        results = iter([(None, 'no K2 evidence'), self.verified()])
        self.k2_verify = lambda output, folder: next(results)
        (self.temp / 'k2').mkdir()
        with mock.patch.object(release, 'sha', return_value='0' * 64):
            text, summary, _ = self.validate(run_k2=True)
        self.assertEqual(len(self.k2_calls), 1)
        self.assertEqual(summary['k2']['status'], 'verified')
        self.assertFalse(summary['k2']['reused'])
        self.assertIn('| K2 | BLOCKER | OPEN |', text)

    def test_valid_evidence_is_reused_without_running(self):
        self.k2_result = self.verified()
        with mock.patch.object(release, 'sha', return_value='0' * 64):
            _, summary, _ = self.validate(run_k2=True)
        self.assertEqual(self.k2_calls, [])
        self.assertTrue(summary['k2']['reused'])
        status, state = state_store.read_state(STABLE, self.state)
        self.assertEqual(state['evidence']['k2']['status'], 'verified')

    def test_refused_evidence_is_reported(self):
        self.k2_result = (None, 'K2 evidence belongs to another candidate (commit differ)')
        _, summary, _ = self.validate()
        self.assertTrue(summary['k2']['text'].startswith('REFUSED'))
        self.assertEqual(summary['k2']['status'], 'refused')

    def test_executor_precondition_failure_is_not_tested(self):
        def failing(folder, output, repository):
            raise k2.K2Error('No published stable release below 1.2.3 to upgrade from')
        self.k2_execute = failing
        _, summary, _ = self.validate(run_k2=True)
        self.assertTrue(summary['k2']['text'].startswith('NOT TESTED: K2 could not run'))

    def test_real_executor_evidence_flows_into_the_draft(self):
        output = self.validation / STABLE / 'k2'
        k2.execute(self.candidate, output, 'owner/repo', runner=InjectedRunner(self), signature=self.module,
                   query=self.query, download=self.download, parse_version=PARSE, game_check=lambda: False)
        self.k2_verify = lambda out, folder: k2.verify_evidence(out, folder, signature=self.module,
                                                                parse_version=PARSE)
        text, summary, _ = self.validate()
        self.assertEqual(summary['k2']['status'], 'verified', summary['k2'])
        self.assertTrue(summary['k2']['reused'])
        self.assertIn('Isolated K2 evidence verified', self.row(text, 'K2')[4])
        self.assertEqual(self.row(text, 'K2')[2], 'OPEN')


class Refusals(ValidateCase):
    def test_refuses_without_a_promoted_candidate(self):
        facts = facts_for(STABLE, self.candidate, folderExists=False)
        with mock.patch.object(release, 'observe', lambda *args, **kwargs: facts):
            with self.assertRaises(release.ReleaseError):
                release.command_validate(STABLE, say=lambda text: None)


if __name__ == '__main__':
    unittest.main()
