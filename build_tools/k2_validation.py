"""Isolated K2 executor: previous stable -> candidate through the distributed updater helper, in disposable trees.

Parameterized conversion of the v0.1.9 isolated harness (Release_Evidence/Driftkings-0.1.9/k2-isolated). Nothing
is hardcoded: versions, digests, asset names and paths come from the candidate folder, the GitHub release listing
and the signed manifests. Normal use goes through `release.py validate <version> --k2`; this module has no
operator command of its own.

Steps:
  1. Candidate: signed manifest and signed inventory verified with the trusted public keys; exact identity read.
  2. Previous: the newest published stable below the candidate is discovered on GitHub, its official assets are
     downloaded and verified with the same trusted keys; its package supplies the helper the client would launch.
  3. Phases, each in a disposable game tree whose WorldOfTanks.exe is a stand-in process (a ping.exe copy):
       install  previous installed, candidate staged by the real client Installer.schedule (Python 2.7 worker),
                real helper run: installed, receipt equals the ticket, configuration and profiles unchanged.
       failure  fresh tree, the installed package held open without delete sharing: rolledBack/installFailed,
                previous package and configuration unchanged, no receipt.
       retry    same tree after the hold is released: the helper runs again and installs.
  4. Evidence: raw phase reports, the verified previous assets and k2-result.json, bound to the candidate identity,
     the previous release, the helper identity, the executor version and the scope. verify_evidence re-derives
     every verdict from those files and the signatures; a result JSON that merely says PASS is never trusted.

Scope (unchanged from the accepted v0.1.9 isolated K2): no live discovery from the client, no in-game update, no
interruption during partial replacement, no reversal after replacement, the game is never started.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXECUTOR = 'k2_validation'
EXECUTOR_VERSION = '2'
RESULT_SCHEMA = 2
RESULT_NAME = 'k2-result.json'
WORKER = ROOT / 'build_tools' / 'k2_schedule_worker.py'
CLIENT = ROOT / 'mod' / 'res' / 'scripts' / 'client'
GAME_PROCESS = 'WorldOfTanks.exe'
SCOPE = ('isolated: real client Installer.schedule and the distributed helper of the previous stable in disposable '
         'trees with a stand-in parent process; not tested: live discovery from the client, in-game update, '
         'interruption during partial replacement, reversal after replacement; the game was not started')
PREVIOUS_ASSETS = ('release.json', 'release.json.sig', 'SHA256SUMS.txt', 'SHA256SUMS.txt.sig', 'driftkings.wotmod')
HELPER_ENTRY = 'res/gui/driftkings/updater/Driftkings.UpdateInstaller.exe'
HELPER_INFO = 'res/gui/driftkings/updater/helper.json'
CANDIDATE_FIELDS = ('version', 'channel', 'commit', 'wotmodSha256', 'inventorySha256', 'manifestSha256')
PREVIOUS_FIELDS = ('version', 'tag', 'wotmodSha256', 'inventorySha256', 'manifestSha256')
PHASES = (   # (phase, environment, fresh tree, schedule through the client, fault: hold / release / none)
    ('install', 'upgrade', True, True, None),
    ('failure', 'fault', True, True, 'hold'),
    ('retry', 'fault', False, False, 'release'),
)
CONFIG_FIXTURES = {   # distinct user files that no update operation may touch
    'main.json': '{"fixture": "user main config", "value": 1}\n',
    'profiles/owner_profile.json': '{"fixture": "owner profile", "marker": "K2-PRESERVE-A"}\n',
    'battle_preferences.json': '{"fixture": "battle preferences", "removeFog": false, "marker": "K2-PRESERVE-B"}\n',
    'images/custom_marker.txt': 'custom image placeholder K2-PRESERVE-C\n',
}
NO_WINDOW = 0x08000000 if os.name == 'nt' else 0


class K2Error(ValueError):
    """A precondition failed: unverifiable input, no previous stable, a running game, or a broken runner."""


def sha(path):
    digest = hashlib.sha256()
    with open(str(path), 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def read_inventory(folder):
    """{name: sha256} of the signed SHA256SUMS.txt."""
    rows = {}
    for line in (Path(folder) / 'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines():
        if line.strip():
            digest, name = line.split(None, 1)
            rows[name.strip().lstrip('*')] = digest
    return rows


def signature_module():
    from build_tools import publish_release as publisher
    return publisher.signature_module()


def verify_release_folder(folder, signature, version=None, channel=None):
    """Verify signed manifest and signed inventory with the trusted keys; return the identity they establish."""
    from build_tools import publish_release as publisher
    folder = Path(folder)
    try:
        publisher.verify_signature(folder, signature)
        publisher.verify_inventory_signature(folder, signature)
        manifest = json.loads((folder / 'release.json').read_text(encoding='utf-8'))
        inventory = read_inventory(folder)
        package = sha(folder / manifest['file'])
    except (OSError, ValueError, KeyError) as error:
        raise K2Error('%s does not verify: %s' % (folder, error))
    problems = []
    if version is not None and manifest.get('version') != version:
        problems.append('manifest version %s, expected %s' % (manifest.get('version'), version))
    if channel is not None and manifest.get('channel') != channel:
        problems.append('manifest channel %s, expected %s' % (manifest.get('channel'), channel))
    if manifest.get('sha256') != package or inventory.get(manifest['file']) != package:
        problems.append('package digest differs from the signed manifest or inventory')
    if inventory.get('release.json') != sha(folder / 'release.json'):
        problems.append('release.json is not the one the signed inventory lists')
    if problems:
        raise K2Error('%s: %s' % (folder, '; '.join(problems)))
    return dict(version=manifest['version'], channel=manifest['channel'], gameVersion=manifest.get('gameVersion'),
                wotmodSha256=package, inventorySha256=sha(folder / 'SHA256SUMS.txt'),
                manifestSha256=sha(folder / 'release.json'), inventory=inventory)


def candidate_identity(folder, signature):
    """Verified identity of the promoted candidate, including the commit of its build report."""
    identity = verify_release_folder(folder, signature)
    try:
        identity['commit'] = json.loads((Path(folder) / 'build-report.json').read_text(encoding='utf-8'))['git']['commit']
    except (OSError, ValueError, KeyError) as error:
        raise K2Error('Candidate build report is unreadable: %s' % error)
    identity['folder'] = str(folder)
    return identity


def helper_identity(wotmod):
    """The helper a client of this package launches, checked against the package's own descriptor."""
    try:
        with zipfile.ZipFile(str(wotmod)) as archive:
            binary = archive.read(HELPER_ENTRY)
            info = json.loads(archive.read(HELPER_INFO).decode('utf-8'))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        raise K2Error('Previous package has no readable helper: %s' % error)
    digest = hashlib.sha256(binary).hexdigest()
    if info.get('sha256') != digest or info.get('size') != len(binary):
        raise K2Error('Previous package helper does not match its descriptor')
    return dict(sha256=digest, size=len(binary))


def select_previous(releases, candidate_version, parse_version):
    """The newest published stable release below the candidate; drafts, prereleases and newer ones are excluded."""
    candidate = parse_version(candidate_version)
    best = None
    for item in releases:
        tag = item.get('tag_name', '')
        if item.get('draft') or item.get('prerelease') or not tag.startswith('v'):
            continue
        try:
            parsed = parse_version(tag[1:])
        except ValueError:
            continue
        if parsed.prerelease or not parsed < candidate:
            continue
        if best is None or best[0] < parsed:
            best = (parsed, item)
    if best is None:
        raise K2Error('No published stable release below %s to upgrade from' % candidate_version)
    return best[1]


def list_releases(repository, query):
    found, page = [], 1
    while True:
        items = query('repos/%s/releases?per_page=100&page=%d' % (repository, page))
        found.extend(items)
        if len(items) < 100:
            return found
        page += 1


def gh_download(repository, tag, name, destination):
    subprocess.run(['gh', 'release', 'download', tag, '--repo', repository, '--pattern', name, '--dir',
                    str(destination), '--clobber'], cwd=str(ROOT), check=True, stdout=subprocess.DEVNULL)


def obtain_previous(repository, candidate_version, folder, signature, query, download, parse_version):
    """Discover, download (reusing verified files already present) and verify the previous stable release."""
    release = select_previous(list_releases(repository, query), candidate_version, parse_version)
    version = release['tag_name'][1:]
    assets = {item['name']: item for item in release.get('assets', ())}
    missing = [name for name in PREVIOUS_ASSETS if name not in assets]
    if missing:
        raise K2Error('Previous release %s lacks official assets: %s' % (release['tag_name'], ', '.join(missing)))
    target = Path(folder) / version
    target.mkdir(parents=True, exist_ok=True)
    for name in PREVIOUS_ASSETS:
        path = target / name
        if not (path.is_file() and path.stat().st_size == assets[name].get('size')):
            try:
                download(repository, release['tag_name'], name, target)
            except (OSError, subprocess.SubprocessError) as error:
                raise K2Error('Download of %s from %s failed: %s' % (name, release['tag_name'], error))
        if not path.is_file() or path.stat().st_size != assets[name].get('size'):
            raise K2Error('Downloaded %s does not match the size of the official asset' % name)
    identity = verify_release_folder(target, signature, version=version, channel='stable')
    identity.update(tag=release['tag_name'], releaseId=release.get('id'), folder=str(target))
    return identity


def game_running(query=None):
    """True when a real game client runs. No phase starts while it does."""
    if query is not None:
        return bool(query())
    if os.name != 'nt':
        return False
    listing = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq ' + GAME_PROCESS, '/FO', 'CSV', '/NH'],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True).stdout
    return GAME_PROCESS.lower() in listing.lower()


class LocalRunner(object):
    """Runs one phase request for real: disposable tree, client schedule worker, stand-in parent, distributed helper.

    Every process command is a parameter so the same code runs against synthetic fixtures in tests.
    """
    name = 'local'

    def __init__(self, python27=None, worker=None, stand_in=None, parent_command=None, helper_command=None,
                 game_check=None, prepared_timeout=60, helper_timeout=180):
        self.python27 = python27
        self.worker = worker
        self.stand_in = stand_in or Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32' / 'PING.EXE'
        self.parent_command = parent_command or (lambda game: [str(game / 'win64' / GAME_PROCESS), '-n', '300',
                                                               '127.0.0.1'])
        self.helper_command = helper_command or (lambda helper: [str(helper)])
        self.game_check = game_check
        self.prepared_timeout, self.helper_timeout = prepared_timeout, helper_timeout
        self.holds = {}

    def worker_command(self, request_file):
        if self.worker is not None:
            return list(self.worker) + [str(request_file)]
        python27 = self.python27
        if python27 is None:
            from build_tools.toolchain import discover
            python27 = discover(ROOT, {}).get('python27')
        if not python27:
            raise K2Error('Python 2.7 is required for the client schedule step and was not found')
        return [python27, '-B', str(WORKER), str(request_file)]

    def __call__(self, request):
        root = Path(request['workdir']) / request['environment']
        game = root / 'game'
        version = request['gameVersion']
        target = game / 'mods' / version / 'driftkings.wotmod'
        config = game / 'mods' / 'configs' / 'driftkings'
        if request['fresh']:
            if root.exists():
                raise K2Error('Disposable environment already exists: %s' % root)
            (game / 'mods' / version).mkdir(parents=True)
            (game / 'win64').mkdir(parents=True)
            # Simulated metadata for the helper's final destination check. No regional test claim.
            from build_tools.validate_build_data import PRODUCTION_REGIONS
            (game / 'version.xml').write_text(
                '<version.xml><version>v.%s #1</version><meta><realm>%s</realm></meta></version.xml>'
                % (version, PRODUCTION_REGIONS[0]), encoding='ascii')
            shutil.copy(request['previousWotmod'], str(target))
            shutil.copy(str(self.stand_in), str(game / 'win64' / GAME_PROCESS))
            before = {}
            for relative, text in CONFIG_FIXTURES.items():
                path = config.joinpath(*relative.split('/'))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode('utf-8'))
                before[relative] = sha(path)
            (root / 'environment.json').write_text(json.dumps(dict(configBefore=before), indent=2), encoding='utf-8')
        before = json.loads((root / 'environment.json').read_text(encoding='utf-8'))['configBefore']
        report = dict(phase=request['phase'], environment=request['environment'], configBefore=before, schedule=None)
        if request['schedule']:
            request_file = root / ('schedule-%s.json' % request['phase'])
            request_file.write_text(json.dumps(dict(
                client=str(CLIENT), game=str(game), candidate=request['candidateFolder'],
                previousWotmod=request['previousWotmod'], installed=request['previousVersion'],
                channel=request['channel'], gameVersion=version), indent=2), encoding='utf-8')
            completed = subprocess.run(self.worker_command(request_file), stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, universal_newlines=True)
            try:
                report['schedule'] = json.loads(completed.stdout)
            except ValueError:
                report['schedule'] = dict(error='worker exit %d: %s' % (completed.returncode,
                                                                       (completed.stderr or '').strip()[-400:]))
            if not report['schedule'].get('scheduled'):
                return self._observe(report, root, game, target, config, None, None, None)
            (root / 'stage.txt').write_text(report['schedule']['stage'], encoding='utf-8')
        stage = Path((root / 'stage.txt').read_text(encoding='utf-8'))
        if request.get('fault') == 'hold':
            self.holds[request['environment']] = open(str(target), 'rb')   # no delete sharing on Windows
        elif request.get('fault') == 'release' and request['environment'] in self.holds:
            self.holds.pop(request['environment']).close()
        return self._run_helper(report, root, game, target, config, stage)

    def _run_helper(self, report, root, game, target, config, stage):
        if game_running(self.game_check):
            raise K2Error('%s is running; K2 stopped before starting the helper' % GAME_PROCESS)
        before = read_result(stage)
        parent = subprocess.Popen(self.parent_command(game), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=NO_WINDOW)
        helper = None
        try:
            time.sleep(0.5)
            helper = subprocess.Popen(self.helper_command(stage / 'Driftkings.UpdateInstaller.exe') +
                                      [str(stage), str(parent.pid)], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            deadline = time.time() + self.prepared_timeout
            prepared = None
            while time.time() < deadline:
                current = read_result(stage)
                if current and current.get('status') == 'prepared' and current.get('helperPid') == helper.pid:
                    prepared = current
                    break
                if helper.poll() is not None:
                    break
                time.sleep(0.2)
        finally:
            parent.kill()   # the stand-in "game" exits; the helper then performs the transaction
            parent.wait()
        try:
            code = helper.wait(timeout=self.helper_timeout)
        except subprocess.TimeoutExpired:
            helper.kill()
            code = 'timeout'
        report.update(helperExitCode=code, resultBefore=before, resultPrepared=prepared)
        return self._observe(report, root, game, target, config, stage, before, prepared)

    @staticmethod
    def _observe(report, root, game, target, config, stage, before, prepared):
        ticket = receipt = None
        if stage is not None and (stage / 'install.json').is_file():
            ticket = json.loads((stage / 'install.json').read_text(encoding='utf-8'))
        receipt_path = config / 'cache' / 'update' / ('ownership.%s.json' % target.parent.name)
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        leftovers = sorted(name for name in os.listdir(str(target.parent)) if name.endswith(('.new', '.old')))
        if stage is not None:
            leftovers += sorted(name for name in os.listdir(str(stage)) if name.endswith(('.new', '.old')))
        report.update(resultFinal=read_result(stage) if stage is not None else None, targetSha256=sha(target),
                      ticket=ticket, receipt=receipt, leftovers=leftovers,
                      configNow={relative: sha(config.joinpath(*relative.split('/')))
                                 for relative in report['configBefore']},
                      stageEntries=sorted(os.listdir(str(stage))) if stage is not None else [])
        report.setdefault('helperExitCode', None)
        report.setdefault('resultBefore', before)
        report.setdefault('resultPrepared', prepared)
        return report

    def close(self):
        for handle in self.holds.values():
            handle.close()
        self.holds.clear()


def read_result(stage):
    path = Path(stage) / 'result.json' if stage is not None else None
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except ValueError:
        return dict(unreadable=True)


def judge(phase, report, expected):
    """Reasons a raw phase report does not meet the phase's contract; empty means passed."""
    reasons = []

    def need(condition, text):
        if not condition:
            reasons.append(text)
    if not isinstance(report, dict) or report.get('phase') != phase:
        return ['report is missing or belongs to another phase']
    before, now = report.get('configBefore') or {}, report.get('configNow')
    need(before and set(before) == set(CONFIG_FIXTURES) and now == before,
         'configuration and profile files changed or were not checked')
    need(report.get('leftovers') == [], 'unresolved .new/.old files remain')
    if phase in ('install', 'failure'):
        schedule = report.get('schedule') or {}
        need(schedule.get('scheduled') is True, 'client schedule did not arm the helper: %s' % schedule.get('error'))
        need(schedule.get('helperStagedSha256') == expected['helperSha256'],
             'staged helper is not the previous release helper')
        distribution = schedule.get('distribution') or {}
        need(distribution.get('name') in expected['inventory'] and
             distribution.get('sha256') == expected['inventory'].get(distribution.get('name')),
             'staged payload is not listed by the signed candidate inventory')
        need(isinstance(schedule.get('launchArgs'), list) and len(schedule['launchArgs']) == 3,
             'schedule did not produce the helper launch arguments')
    final, prepared = report.get('resultFinal') or {}, report.get('resultPrepared') or {}
    need(prepared.get('status') == 'prepared' and prepared.get('helperPid') == final.get('helperPid'),
         'helper did not report prepared before the transaction')
    if phase in ('install', 'retry'):
        ticket = report.get('ticket') or {}
        need(report.get('helperExitCode') == 0 and final.get('status') == 'installed' and final.get('error') is None,
             'helper did not install (exit %s, %s)' % (report.get('helperExitCode'), final.get('status')))
        need(report.get('targetSha256') == expected['candidateSha256'], 'installed package is not the candidate')
        need('inventory' in ticket and report.get('receipt') == dict(schema=1, inventory=ticket['inventory'],
                                                                      owned=ticket.get('owned')),
             'installation receipt does not equal the ticket')
    if phase == 'retry':
        need((report.get('resultBefore') or {}).get('status') == 'rolledBack', 'retry did not follow a rollback')
    if phase == 'failure':
        need(report.get('helperExitCode') not in (0, None) and final.get('status') == 'rolledBack' and
             final.get('error') == 'installFailed', 'injected failure did not roll back with installFailed')
        need(report.get('targetSha256') == expected['previousSha256'], 'previous package was not retained')
        need(report.get('receipt') is None, 'a receipt was written for a failed installation')
    return reasons


def expectations(candidate, previous, helper):
    return dict(candidateSha256=candidate['wotmodSha256'], previousSha256=previous['wotmodSha256'],
                helperSha256=helper['sha256'], inventory=candidate['inventory'])


def execute(candidate_folder, output, repository, runner=None, signature=None, query=None, download=None,
            parse_version=None, game_check=None, clock=time.gmtime):
    """Run K2 for one candidate and write durable evidence under output. Returns the result dictionary."""
    signature = signature or signature_module()
    if parse_version is None:
        from build_tools.compiler import version_contract
        parse_version = version_contract().Version
    if query is None:
        from build_tools import publish_release as publisher
        query = publisher.github_json
    candidate = candidate_identity(candidate_folder, signature)
    if game_running(game_check):
        raise K2Error('%s is running; close the game before K2. Nothing was started.' % GAME_PROCESS)
    output = Path(output)
    previous = obtain_previous(repository, candidate['version'], output / 'previous', signature, query,
                               download or gh_download, parse_version)
    helper = helper_identity(Path(previous['folder']) / 'driftkings.wotmod')
    stamp = time.strftime('%Y%m%dT%H%M%SZ', clock())
    run = output / 'evidence' / stamp
    run.mkdir(parents=True, exist_ok=False)
    runner = runner or LocalRunner(game_check=game_check)
    expected = expectations(candidate, previous, helper)
    phases, evidence = [], {}
    try:
        for phase, environment, fresh, schedule, fault in PHASES:
            request = dict(phase=phase, environment=environment, fresh=fresh, schedule=schedule, fault=fault,
                           workdir=str(run / 'work'), candidateFolder=str(candidate_folder),
                           previousWotmod=str(Path(previous['folder']) / 'driftkings.wotmod'),
                           previousVersion=previous['version'], channel=candidate['channel'],
                           gameVersion=candidate['gameVersion'], isolated=True)
            report = runner(request)
            path = run / ('%s.json' % phase)
            path.write_text(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8')
            evidence[path.relative_to(output).as_posix()] = sha(path)
            reasons = judge(phase, report, expected)
            phases.append(dict(phase=phase, passed=not reasons, reasons=reasons))
    finally:
        if hasattr(runner, 'close'):
            runner.close()
    for name in PREVIOUS_ASSETS:
        path = Path(previous['folder']) / name
        evidence[path.relative_to(output).as_posix()] = sha(path)
    result = dict(schema=RESULT_SCHEMA, executor=dict(name=EXECUTOR, version=EXECUTOR_VERSION), scope=SCOPE,
                  trustedKeys=sorted(signature.TRUSTED_KEYS), run=stamp, runner=getattr(runner, 'name', 'injected'),
                  candidate={field: candidate[field] for field in CANDIDATE_FIELDS},
                  previous=dict({field: previous[field] for field in PREVIOUS_FIELDS}, releaseId=previous['releaseId']),
                  helper=helper, phases=phases, passed=all(item['passed'] for item in phases), evidence=evidence,
                  createdAt=time.strftime('%Y-%m-%dT%H:%M:%SZ', clock()))
    (output / RESULT_NAME).write_text(json.dumps(result, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return result


def verify_evidence(output, candidate_folder, signature=None, parse_version=None):
    """(result, reason). Re-derives every verdict from the stored evidence; returns the result only when all hold."""
    signature = signature or signature_module()
    if parse_version is None:
        from build_tools.compiler import version_contract
        parse_version = version_contract().Version
    output = Path(output)
    path = output / RESULT_NAME
    if not path.is_file():
        return None, 'no K2 evidence'
    try:
        result = json.loads(path.read_text(encoding='utf-8'))
        candidate = candidate_identity(candidate_folder, signature)
    except ValueError as error:
        return None, 'K2 evidence cannot be checked: %s' % error
    if not isinstance(result, dict) or result.get('schema') != RESULT_SCHEMA:
        return None, 'K2 evidence has an unsupported schema'
    if result.get('executor') != dict(name=EXECUTOR, version=EXECUTOR_VERSION) or result.get('scope') != SCOPE:
        return None, 'K2 evidence comes from another executor version or scope; run K2 again'
    if result.get('trustedKeys') != sorted(signature.TRUSTED_KEYS):
        return None, 'K2 evidence was produced with other trusted keys'
    recorded = result.get('candidate') or {}
    stale = sorted(field for field in CANDIDATE_FIELDS if recorded.get(field) != candidate[field])
    if stale:
        return None, 'K2 evidence belongs to another candidate (%s differ)' % ', '.join(stale)
    previous_record = result.get('previous') or {}
    try:
        if not parse_version(previous_record.get('version', '')) < parse_version(candidate['version']):
            return None, 'K2 evidence previous release is not older than the candidate'
        previous = verify_release_folder(output / 'previous' / previous_record['version'], signature,
                                         version=previous_record['version'], channel='stable')
        helper = helper_identity(output / 'previous' / previous_record['version'] / 'driftkings.wotmod')
    except (K2Error, KeyError, ValueError) as error:
        return None, 'K2 previous release evidence does not verify: %s' % error
    previous['tag'] = 'v' + previous['version']
    wrong = sorted(field for field in PREVIOUS_FIELDS if previous_record.get(field) != previous[field])
    if wrong:
        return None, 'K2 previous release identity differs (%s)' % ', '.join(wrong)
    if result.get('helper') != helper:
        return None, 'K2 helper identity differs from the previous release package'
    evidence = result.get('evidence') or {}
    required = ['evidence/%s/%s.json' % (result.get('run'), phase) for phase, _, _, _, _ in PHASES]
    if any(name not in evidence for name in required):
        return None, 'K2 evidence is incomplete: a phase report is missing'
    for name, digest in evidence.items():
        file = output / name
        if not file.is_file() or sha(file) != digest:
            return None, 'K2 evidence file %s is missing or was changed' % name
    expected = expectations(candidate, previous, helper)
    verdicts = []
    for (phase, _, _, _, _), name in zip(PHASES, required):
        reasons = judge(phase, json.loads((output / name).read_text(encoding='utf-8')), expected)
        verdicts.append(dict(phase=phase, passed=not reasons, reasons=reasons))
    if verdicts != result.get('phases'):
        return None, 'K2 recorded verdicts differ from the phase reports'
    failed = [item['phase'] for item in verdicts if not item['passed']]
    if failed or result.get('passed') is not True:
        return None, 'K2 did not pass: %s' % ', '.join(failed or ['result'])
    return result, 'verified for this exact candidate against v%s (run %s)' % (previous['version'], result['run'])


if __name__ == '__main__':
    sys.exit('Use: python -B build_tools/release.py validate <version> --k2')
