"""Build Driftkings locally: Python 2.7, Flash, native helpers and release artifacts."""
import argparse
from contextlib import ExitStack
import ast
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
import xml.etree.ElementTree as ET

if __name__ == '__main__':
    sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools.build_diagnostics import exception_record, record_failure
from build_tools.isolated_output import IsolatedOutput, active_output, tool_environment
from build_tools import publication_state
from build_tools.package_tools import metadata, normalize_swf_compile_date, sha, validate_swf, verify_package, write_json, zip_entries
from build_tools.toolchain import KEYS as TOOL_KEYS, discover, reference_snapshot_matches, require_game_root, require_tools
from build_tools.validate_build_data import (
    apply_battleinfo_patch, apply_patch_set, build_plan, client_target, distribution_realms, gameface_patch_for_build,
    input_path, locale_coverage, production_profile, production_target, read_gameface_resource, read_json, report_target, require,
    source_client, target_spec, validate_targets,
)
from build_tools.generate_defaults import TARGET as DEFAULT_VALUES, render as render_defaults, assemble as assemble_defaults
from build_tools.modpack import create as create_modpack


def version_contract(root=ROOT):
    path = root / 'mod/res/scripts/client/driftkings/core/updater/versioning.py'
    spec = importlib.util.spec_from_file_location('_dk_build_versioning', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def select_version(root, release, requested, channel):
    source = input_path(root, release['version_source'])
    tree = ast.parse(source.read_text(encoding='utf-8'))
    current = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets))
    contract = version_contract(root)
    configured = contract.Version(release['version'])
    configured_channel = 'beta' if configured.prerelease else 'stable'
    require(release['channel'] == configured_channel and configured.allowed(configured_channel),
            'Configured release version and channel disagree')
    version = contract.Version(requested or configured.text)
    resolved = 'beta' if version.prerelease else 'stable'
    require(channel in ('auto', resolved), 'Version and channel disagree: %s / %s' % (version.text, channel))
    require(version.allowed(resolved), 'Only beta/rc prereleases are supported by the updater')
    return version.text, resolved, current


def override_version(text, version):
    """Replace only the VERSION literal, retaining other package initialization."""
    tree = ast.parse(text)
    nodes = [node.value for node in tree.body if isinstance(node, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets)]
    require(len(nodes) == 1, 'Expected exactly one global VERSION assignment')
    node = nodes[0]
    lines = text.encode('utf-8').splitlines(keepends=True)
    start = sum(map(len, lines[:node.lineno - 1])) + node.col_offset
    end = sum(map(len, lines[:node.end_lineno - 1])) + node.end_col_offset
    raw = text.encode('utf-8')
    return (raw[:start] + repr(version).encode('ascii') + raw[end:]).decode('utf-8')


def sync_source_version(root, release, version):
    """Persist the selected version without changing encoding or line endings."""
    source = input_path(root, release['version_source'])
    original = source.read_bytes()
    updated = override_version(original.decode('utf-8'), version).encode('utf-8')
    if updated != original:
        source.write_bytes(updated)


def sync_release_version(root, release, version, channel):
    """Keep JSON authoritative, including explicit command-line version changes."""
    sync_source_version(root, release, version)
    if release['version'] != version or release['channel'] != channel:
        release.update(version=version, channel=channel)
        write_json(root / 'build_data/release.json', release)


def output_path(root, value):
    path = input_path(root, value)
    require(path.resolve().is_relative_to((root / 'build').resolve()) and path.resolve() != (root / 'build').resolve(),
            'Build output must stay inside the repository build directory: ' + value)
    return path


def run_tool(command, log, env=None, timeout=240, cwd=None):
    scope = active_output()
    if scope is not None:
        scope.check(log)
        cwd = scope.check(cwd or scope.path / "workspace")
        env = tool_environment(env)
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('wb') as stream:
        startup = None
        if os.name == 'nt':
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
        result = subprocess.run([str(s) for s in command], cwd=cwd or ROOT, env=env, stdout=stream,
                                stderr=subprocess.STDOUT,
                                timeout=timeout, startupinfo=startup,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if result.returncode:
        tail = log.read_text(encoding='utf-8', errors='replace')[-2500:]
        raise ValueError('Build tool failed (%s); see %s\n%s' % (result.returncode, log, tail))


def run_worker(tools, work, logs, job, name):
    job_path = work / (name + '-job.json')
    result = work / (name + '-result.json')
    job['result'] = str(result)
    write_json(job_path, job)
    worker = ROOT / 'build_tools/python27_worker.py'
    env = os.environ.copy()
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    if tools['python27']:
        command = [tools['python27'], '-B', str(worker), str(job_path)]
    else:
        env['DK_COMPILE_JOB'] = str(job_path)
        command = [tools['hg'], '--config', 'extensions.dkcompiler=' + str(worker), 'dkcompile']
    run_tool(command, logs / (name + '.log'), env)
    require(result.is_file(), 'Python 2.7 worker did not produce a result')
    return read_json(result)


def supports_deterministic_csharp(csc):
    """Roslyn compilers omit timestamps and random module IDs on request; the .NET Framework 4 csc cannot."""
    try:
        scope = active_output()
        result = subprocess.run([str(csc), '-help'],
                                cwd=str(scope.path / 'workspace') if scope else None,
                                env=tool_environment(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except (OSError, subprocess.SubprocessError):
        return False
    return b'-deterministic' in result.stdout


def generate(root, config, plan, tools, work, logs, epoch, identity):
    outputs = {}
    deterministic_csharp = None
    needed = {a['generator'] for a in plan['assets'] if a['generator']}
    for name in sorted(needed):
        spec = config['generators'][name]
        scope = active_output()
        if scope:
            scope.phase, scope.component = 'generate', name
        output_path(root, spec['output'])
        destination = work / 'generated' / spec['output']
        destination.parent.mkdir(parents=True, exist_ok=True)
        print('Generating: ' + name, flush=True)
        if spec['kind'] == 'flash':
            sdk = Path(tools['flex_home'])
            libraries = input_path(root, spec['library_manifest'])
            command = [tools['java'], '-Xmx1024m', '-jar', tools['mxmlc_jar'],
                       '+flexlib=' + str(sdk / 'frameworks'), '-load-config=', '-compiler.theme=',
                       '-compiler.external-library-path=' + tools['playerglobal']]
            command += ['-compiler.external-library-path+=' + str(libraries.parent / item['name'])
                        for item in read_json(libraries)['libraries']]
            command += ['-compiler.library-path=' + str(sdk / 'frameworks/libs/framework.swc'),
                        '-compiler.source-path=' + ','.join(str(input_path(root, p)) for p in spec['source_paths']),
                        '-target-player=' + spec['target_player'], '-swf-version=' + str(spec['swf_version']),
                        '-debug=false', '-compiler.strict=true', '-compiler.optimize=true',
                        '-default-size=%s,%s' % (spec['width'], spec['height']),
                        '-default-frame-rate=' + str(spec['fps']),
                        '-output=' + str(destination), str(input_path(root, spec['entrypoint']))]
            run_tool(command, logs / (name + '.log'))
            destination.write_bytes(normalize_swf_compile_date(destination.read_bytes(), epoch))
            validate_swf(destination.read_bytes())
        elif spec['kind'] == 'vehicle_markers':
            from build_tools.vehicle_markers import build as build_vehicle_markers
            build_vehicle_markers(root, destination, spec, tools, tools['game_root'], identity['build'],
                                  library_manifest=config['generators']['battle_flash']['library_manifest'])
        elif spec['kind'] == 'gameface_patch':
            raw = None
            for package in spec['game_packages']:
                with zipfile.ZipFile(Path(tools['game_root']) / package) as archive:
                    if spec['resource'] in archive.namelist():
                        require(raw is None, 'Ambiguous Gameface resource')
                        raw = archive.read(spec['resource'])
            require(raw is not None, 'Gameface resource not found')
            patch = gameface_patch_for_build(root, spec, identity['build'])
            destination.write_bytes(apply_patch_set(raw, patch))
        elif spec['kind'] == 'native_battleinfo_patch':
            raw = read_gameface_resource(tools['game_root'], spec['game_packages'], spec['resource'])
            output = apply_battleinfo_patch(raw, read_json(input_path(root, spec['patch_file'])), root)
            destination.write_bytes(output)
        elif spec['kind'] == 'csharp':
            if deterministic_csharp is None:
                deterministic_csharp = supports_deterministic_csharp(tools['csc'])
            command = [tools['csc'], '/nologo', '/target:exe', '/platform:anycpu', '/optimize+', '/debug-',
                       '/out:' + str(destination)]
            if deterministic_csharp:
                command.append('/deterministic')
            command += ['/reference:' + reference for reference in spec['references']]
            if name == 'updater_helper':
                policy = work / 'generated' / 'production-realms.txt'
                policy.write_text('|'.join(plan['update_realms']), encoding='ascii')
                command.append('/resource:' + str(policy) + ',Driftkings.ProductionRealms')
            command.append(str(input_path(root, spec['source'])))
            command += [str(input_path(root, source)) for source in spec.get('additional_sources', [])]
            run_tool(command, logs / (name + '.log'))
            binary = destination.read_bytes()
            require(binary.startswith(b'MZ') and len(binary) <= 256 * 1024, 'Invalid native helper: ' + name)
            output_path(root, spec['metadata'])
            meta = work / 'generated' / spec['metadata']
            write_json(meta, dict(schema=1, size=len(binary), sha256=sha(destination)))
            outputs[spec['metadata']] = meta
        else:
            raise ValueError('Unsupported generator: ' + name)
        outputs[spec['output']] = destination
    return outputs


def git_state(root, readonly=False):
    def git(*args):
        options = dict(env=dict(os.environ, GIT_OPTIONAL_LOCKS='0')) if readonly else {}
        return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.DEVNULL, **options).decode('utf-8').strip()
    try:
        return dict(commit=git('rev-parse', 'HEAD'), dirty=bool(git('status', '--porcelain')),
                    epoch=int(git('log', '-1', '--format=%ct')))
    except (OSError, subprocess.CalledProcessError):
        return dict(commit=None, dirty=True, epoch=946684800)


def source_inventory(root, plan, extra_paths=()):
    paths = {item['source'] for key in ('python', 'defaults') for item in plan[key]}
    paths.update(item['source'] for item in plan['assets'] if not item['generator'])
    paths.update(plan['dependencies'])
    for folder, suffix in (('build_data', '.json'), ('build_tools', '.py'), ('installer/source', '.cs'),
                           ('flash_source', '.as'), ('flash_source/shared/swc', '.swc')):
        paths.update(p.relative_to(root).as_posix() for p in (root / folder).rglob('*' + suffix)
                     if p.name not in ('toolchain.local.json', 'signing.local.json'))
    transformer = 'build_tools/native_battleinfo_patch.cjs'
    if (root / transformer).is_file():
        paths.add(transformer)
    paths.update(extra_paths)
    return {name: sha(input_path(root, name)) for name in sorted(paths)}


def atomic_copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name('.' + destination.name + '.' + uuid.uuid4().hex + '.tmp')
    shutil.copyfile(source, temporary)
    os.replace(temporary, destination)


def replace_directory(source, destination):
    """Bound transient Windows scanner/sharing locks; never retry other errors."""
    for attempt in range(8):
        try:
            os.replace(source, destination)
            return
        except OSError as error:
            if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 7:
                raise
            time.sleep(min(2.0, 0.25 * (2 ** attempt)))


def same_release_bytes(candidate, destination):
    """A frozen release directory may be reused only when every release file is byte-identical."""
    def files(folder):
        return {p.relative_to(folder).as_posix(): sha(p) for p in artifact_files(folder)
                if p.name not in ('build-report.json', 'SHA256SUMS.txt')}
    return files(candidate) == files(destination)


def require_signed_inventory(candidate):
    """Both signatures must verify against the trusted production keys before anything is copied."""
    from build_tools import sign_release
    signature = sign_release.load_signature()
    require(signature.TRUSTED_KEYS, 'TRUSTED_KEYS is empty; nothing can be promoted')
    names = (signature.SIGNATURE_ASSET, 'SHA256SUMS.txt.sig')
    for name in names:
        require((candidate / name).is_file(), 'Missing signature: ' + name)
    try:
        signature.verify_manifest((candidate / 'release.json').read_bytes(),
                                  (candidate / signature.SIGNATURE_ASSET).read_bytes(), signature.TRUSTED_KEYS)
        signature.verify_manifest((candidate / 'SHA256SUMS.txt').read_bytes(),
                                  (candidate / 'SHA256SUMS.txt.sig').read_bytes(), signature.TRUSTED_KEYS)
    except ValueError as error:
        raise ValueError('Candidate is not signed by a trusted production key: %s' % error)


def promote_run(root, run):
    """Final promotion of a frozen release run into the canonical build/releases folder.

    Only a run whose output is FROZEN (stamped and signed) is copied; nothing is rebuilt, and an existing release
    with other bytes is refused by publish_release.
    """
    from build_tools.publication_state import CANDIDATE_FROZEN, candidate_state
    root = Path(root).resolve()
    run = Path(run).resolve()
    require(run.parent == (root / 'build/runs').resolve(), 'Promotion takes a run directory under build/runs')
    record = read_json(run / 'evidence/build-report.json')
    require(record.get('mode') == 'release' and record.get('status') == 'success',
            'Only a successful release run can be promoted')
    output = run / 'output'
    require(candidate_state(output) == CANDIDATE_FROZEN,
            'Only a stamped and signed candidate can be promoted; sign and stamp the run output first')
    verify_checksums(output)
    require_signed_inventory(output)
    config = read_json(root / 'build_data/build_config.json')
    if record.get('source_client') or record.get('target'):
        report_target(config, record)
    canonical = output_path(root, config['package']['release_root'] + '/' + record['channel'] + '/' + record['version'])
    promoted = publish_release(root, output, canonical)
    # The run and the canonical candidate must not diverge: both hold the same complete inventory.
    require(sha(promoted / 'SHA256SUMS.txt') == sha(output / 'SHA256SUMS.txt'),
            'The promoted candidate does not match the run output')
    return promoted


def publish_release(root, candidate, destination):
    """Copy a verified release run into the canonical build/releases folder; existing release bytes are never replaced."""
    releases = (root / 'build/releases').resolve()
    require(destination.resolve().is_relative_to(releases) and destination.resolve() != releases,
            'Release destination must stay inside build/releases')
    if destination.exists():
        require(same_release_bytes(candidate, destination),
                'Frozen release %s already exists with different bytes; choose a new version' % destination.name)
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_name('.' + destination.name + '.' + uuid.uuid4().hex + '.tmp')
    shutil.copytree(candidate, staged)
    try:
        replace_directory(staged, destination)
    except OSError:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return destination


def write_checksums(candidate):
    sums = '\n'.join('%s  %s' % (sha(p), p.relative_to(candidate).as_posix())
                     for p in artifact_files(candidate)) + '\n'
    (candidate / 'SHA256SUMS.txt').write_bytes(sums.encode('utf-8'))


# Files that are never listed in the inventory they accompany: each has its own check. A signature cannot cover
# itself, and a build stamp or attestation records the inventory digest from outside it.
SIGNATURE_ASSETS = ('release.json.sig', 'SHA256SUMS.txt.sig')
BUILD_STAMP_ASSETS = ('.promotion-build.json', '.official-build-attestation.json')


def verify_checksums(candidate):
    listed = {}
    for line in (candidate / 'SHA256SUMS.txt').read_text(encoding='utf-8').splitlines():
        digest, name = line.split('  ', 1)
        listed[name] = digest
    unlisted = frozenset(('SHA256SUMS.txt',) + SIGNATURE_ASSETS + BUILD_STAMP_ASSETS)
    actual = {p.relative_to(candidate).as_posix() for p in artifact_files(candidate)
              if p.relative_to(candidate).as_posix() not in unlisted}
    require(set(listed) == actual, 'Checksum inventory mismatch')
    for name, digest in listed.items():
        require(sha(candidate / name) == digest, 'Checksum mismatch: ' + name)


def verify_distribution(candidate, package, manifest, version):
    """Distribution checks beyond the WOTMOD: manifest identity and distribution ZIP inventory."""
    require(manifest['file'] == 'driftkings.wotmod' and manifest['sha256'] == sha(package)
            and manifest['size'] == package.stat().st_size, 'Release manifest does not describe the verified WOTMOD')
    game = manifest['gameVersion']
    member = distribution_root(game) + 'driftkings.wotmod'
    with zipfile.ZipFile(candidate / ('Driftkings-%s-WoT-%s.zip' % (version, game))) as archive:
        names = set(archive.namelist())
        require({member, 'Driftkings-defaults.zip', 'INSTALL.txt'} <= names, 'Distribution ZIP inventory is incomplete')
        require(archive.read(member) == package.read_bytes(), 'Distribution WOTMOD differs from the verified package')
    return dict(status='passed', entries=len(names))


def check_release_identity(root, release):
    require(release['schema_version'] == 1, 'Unsupported release schema')
    require(release['package_id'] == 'driftkings.unified', 'Package identity must match the native installer contract')
    endpoint_tree = ast.parse((root / 'mod/res/scripts/client/driftkings/core/updater/endpoints.py').read_text(encoding='utf-8'))
    repository = next(ast.literal_eval(n.value) for n in endpoint_tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == 'REPOSITORY' for t in n.targets))
    require(release['repository'] == repository, 'Release repository must match the packaged updater')


CT_REFERENCE_FILES = (
    'gui/impl/lobby/page/lobby_footer.py',
    'frameworks/wulf/view/view.py',
    'gui/impl/pub/view_component.py',
    'gui/impl/battle/random/hud.py',
    'gui/impl/lobby/hangar/random/random_hangar.py',
    'gui/impl/lobby/hangar/presenters/user_missions_presenter.py',
    'gui/Scaleform/daapi/view/meta/PlayersPanelMeta.py',
    'gui/Scaleform/framework/package_layout.py',
)


def check_client(root, config, tools):
    """Validate client and reference inputs for callers that only need the realm."""
    identity = source_client(require_game_root(tools), config)
    check_reference(root, config, tools, identity)
    return identity['realm']


def check_ct_reference(config, tools, identity):
    public = config['reference']['ct_game_version']
    realm, build, revision = (identity[key] for key in ('realm', 'build', 'revision'))
    reference_root = Path(tools['reference_root'])
    name = (reference_root / '.version_name').read_text(encoding='utf-8-sig').strip()
    if name == config['reference']['version']:
        # The configured legacy source label is bound to one CT build. Without a
        # manifest, only the provenance files are checked; the label is not a public version.
        legacy_build = config['reference']['legacy_ct_build']
        require(build == legacy_build, 'Reference label %s is bound to CT #%s, not #%s'
                % (name, legacy_build, build))
        if not (reference_root / 'manifest.json').exists():
            for relative in CT_REFERENCE_FILES:
                target = reference_root / 'sources/res/scripts/client' / relative
                require(target.is_file() and target.resolve().is_relative_to(reference_root.resolve()),
                        'Missing or escaped legacy reference contract: ' + relative)
            return
    else:
        expected = public + ' Common Test #' + build
        require(name == expected, 'Reference source version/build mismatch')
    manifest = read_json(reference_root / 'manifest.json')
    identity = manifest.get('game_version', {})
    require(manifest.get('schema') == 1 and manifest.get('realm') == realm
            and manifest.get('version_name') == public + ' Common Test'
            and manifest.get('consistent') is True, 'Inconsistent CT reference manifest')
    require(identity.get('raw') == 'v.' + public + ' Common Test #' + build
            and identity.get('number') == public and identity.get('suffix') == 'Common Test'
            and type(identity.get('build')) is int and identity['build'] == int(build)
            and identity.get('client_revision') == revision and identity.get('realm') == realm,
            'CT reference identity contradicts installed version/build/revision')
    for directory in ('sources', 'sources_as', 'sources_gameface', '__stubs'):
        require((reference_root / directory).is_dir(), 'Incomplete CT reference: ' + directory)
    for relative in CT_REFERENCE_FILES:
        output = 'sources/res/scripts/client/' + relative
        entry = manifest.get('entries', {}).get('res/scripts/client/' + relative[:-3] + '.pyc', {})
        recovered = entry.get('decompiled', {})
        target = reference_root / output
        require(target.is_file() and target.resolve().is_relative_to(reference_root.resolve()),
                'Missing or escaped CT reference contract: ' + relative)
        require(recovered.get('status') == 'success' and recovered.get('output') == output
                and re.fullmatch(r'[0-9a-f]{64}', entry.get('sha256', '')) is not None
                and recovered.get('input_sha256') == entry['sha256']
                and recovered.get('sha256') == sha(target),
                'CT reference integrity mismatch: ' + relative)


def check_reference_identity(config, tools, identity):
    require(tools.get('reference_root'), 'Reference snapshot missing; configure --reference-root')
    reference = Path(tools['reference_root']).resolve()
    target = production_target(config, identity)
    require(reference_snapshot_matches(reference, target['snapshot']),
            'Production reference snapshot mismatch: %s expects %s (reference: %s)'
            % (target['name'], target['snapshot'], reference.name))
    require(source_client(reference / 'sources', config) == identity, 'Production reference identity mismatch')
    return reference


def check_production_reference(config, tools, identity, profile):
    reference = check_reference_identity(config, tools, identity)
    hashes = profile.get('reference_sha256', {})
    required = {'sources/version.xml', 'sources/paths.xml'}
    reviewed_python = {'sources/res/scripts/client/' + path for path in CT_REFERENCE_FILES}
    require((required | reviewed_python) <= set(hashes), 'Incomplete production source contract')
    normalize = set(profile.get('reference_python_lf', ()))
    require(normalize <= reviewed_python, 'Newline normalization is limited to reviewed Python references')
    observed = {}
    for relative, digest in hashes.items():
        raw = input_path(reference, relative).read_bytes()
        raw_digest = hashlib.sha256(raw).hexdigest()
        record = {'raw_sha256': raw_digest}
        actual = raw_digest
        if relative in normalize:
            canonical = raw.replace(b'\r\n', b'\n')
            require(b'\r' not in canonical, 'Bare CR in reviewed Python reference: ' + relative)
            actual = hashlib.sha256(canonical).hexdigest()
            record['canonical_sha256'] = actual
        require(actual == digest, 'Production source hash mismatch: ' + relative)
        observed[relative] = record
    return observed


def check_reference(root, config, tools, identity):
    require(tools.get('reference_root'), 'Reference snapshot missing; configure --reference-root')
    if identity['realm'] in config['game']['development_realms']:
        check_ct_reference(config, tools, identity)
        return None, {}
    profile = production_profile(root, config, identity)
    return profile, check_production_reference(config, tools, identity, profile)


def resource_pins(config, build):
    """Resource inputs selected for this client build; variants keyed by build are narrowed to this build."""
    keys = ('library_manifest', 'locks', 'patch_file', 'patch_files')
    pins = {}
    for name, spec in sorted(config.get('generators', {}).items()):
        selected = {}
        for key in keys:
            if key not in spec:
                continue
            value = spec[key]
            if key in ('locks', 'patch_files') and isinstance(value, dict):
                value = value.get(build)
            if value is not None:
                selected[key] = value
        if selected:
            pins[name] = selected
    return pins


def plan_findings(version, source_version, runtime_realms, target):
    """Read-only compatibility and preflight notes for --plan."""
    findings = ['tracked version metadata is not modified by compilation or planning']
    if version != source_version:
        findings.append('package-only version override %s; tracked source remains %s' % (version, source_version))
    if target['reference_hashes']:
        findings.append('production reference verified: %d reviewed entries' % len(target['reference_hashes']))
    else:
        findings.append('development reference verified: CT contract, no production pins')
    if len(runtime_realms) > 1:
        findings.append('distribution policy (not regional test results): %s' % ', '.join(runtime_realms))
    return findings


def resolve_target(root, config, tools, requested, mode, expect_realm=None, *, plan=False):
    """Match the installed client before selecting any reviewed inputs."""
    validate_targets(config)
    expected = target_spec(config, requested) if requested is not None else None
    require(mode != 'dev' or expected, '--mode dev requires --target')
    identity = source_client(require_game_root(tools), config)
    realm = identity['realm']
    target = client_target(config, realm, identity['build'])
    require(not expected or expected == target,
            'Installed client does not match target %s (found %s)' % (requested, target['name']))
    require(expect_realm in (None, realm), 'Game installation realm %s differs from --expect-realm %s'
            % (realm, expect_realm))
    if mode == 'release':
        require(not target['development_only'], '%s targets cannot be used in release mode' %
                ('CT' if target['profile_key'] is None else target['name']))
    target.update(identity=identity, profile=None, reference_hashes={}, blockers=[])
    if target['profile_key'] and target['profile_key'] not in config['reference']['production_profiles']:
        check_reference_identity(config, tools, identity)
        missing = ['reviewed reference hashes', 'realm evidence', 'Flash library manifest and SWC',
                   'native SWF lock', 'Gameface patch manifests']
        if not locale_coverage(read_json(root / 'build_data/locales.json'), target['game_version']):
            missing.append('locale coverage for ' + target['game_version'])
        target['blockers'] = missing
        require(plan, 'Production resources are not verified for %s: %s'
                % (target['name'], ', '.join(missing)))
        return target
    profile, observed = check_reference(root, config, tools, identity)
    target.update(profile=profile, reference_hashes=observed)
    if profile:
        if 'client_type' in profile:
            observed_type = ET.parse(Path(tools['game_root']) / 'app_type.xml').findtext('app_type')
            require((observed_type or '').strip().upper() == profile['client_type'], 'Client type mismatch')
        pending = profile.get('pending_gameface', [])
        target['generators'] = production_generators(root, config, profile, identity, diagnostics_only=plan)
        target['blockers'] = ['Gameface patch manifest: ' + name for name in pending]
    return target


def verify_swc_archive(binary, library):
    """The outer digest binds all bytes. Also verify the selected internal Flash movie."""
    try:
        with zipfile.ZipFile(binary) as archive:
            names = archive.namelist()
            require(names.count('library.swf') == names.count('catalog.xml') == 1 and
                    archive.testzip() is None, 'Invalid SWC contents: ' + binary.name)
            catalog = ET.fromstring(archive.read('catalog.xml'))
            require(catalog.tag.split('}')[-1] == 'swc' and
                    any(node.get('path') == 'library.swf' for node in catalog.iter()),
                    'Invalid SWC catalog: ' + binary.name)
            require(hashlib.sha256(archive.read('library.swf')).hexdigest() == library.get('library_swf_sha256'),
                    'Internal library.swf hash mismatch: ' + binary.name)
    except (zipfile.BadZipFile, ET.ParseError) as error:
        raise ValueError('Corrupt SWC: ' + binary.name) from error


def production_generators(root, config, profile, identity, *, diagnostics_only=False):
    """Use the normal generators with reviewed inputs for this production build."""
    target = production_target(config, identity)
    game_version = target['game_version']
    generators = deepcopy(config['generators'])
    pinned = profile.get('generators', {})
    fields = {'flash', 'vehicle_markers', 'gameface_patch', 'native_battleinfo_patch'}
    required = {name for name, spec in generators.items() if spec['kind'] in fields}
    pending = profile.get('pending_gameface', [])
    require(isinstance(pending, list) and len(pending) == len(set(pending)) and
            all(name in required and generators[name]['kind'] in ('gameface_patch', 'native_battleinfo_patch')
                for name in pending), 'Invalid pending Gameface inventory')
    require(not pending or (diagnostics_only and target['development_only']),
            'Production resources are not verified for ' + target['name'])
    for name in pending:
        del generators[name]
        required.remove(name)
    require(required and set(pinned) == required, 'Incomplete production resource pins')
    pin = profile.get('pinned_identity')
    require(isinstance(pin, dict) and all(pin.get(k) for k in ('realm', 'build', 'revision', 'snapshot')),
            'Missing production pin identity')
    # Only existing reviewed cross-realm aliases can use another client's pins.
    alias = config['reference']['production_profiles'].get(target['profile_key'], {}).get('alias_of')
    owner = target if not alias else client_target(config, alias, pin['build'])
    require(owner['game_version'] == game_version and
            all(pin.get(k) == owner[k] for k in ('realm', 'build', 'revision', 'snapshot')),
            'Production profile identity mismatch for ' + target['name'])
    independent = target['profile_key'] == target['name']
    verified = set()
    for name in sorted(required):
        spec = generators[name]
        kind = spec['kind']
        path = pinned[name]
        manifest = read_json(input_path(root, path))
        if kind == 'flash':
            legacy = not independent
            require(manifest.get('game_version') == game_version and manifest.get('source_version') == pin['snapshot']
                    and all(manifest.get(k, pin[k] if legacy else None) == pin[k] for k in ('realm', 'build', 'revision'))
                    and manifest.get('libraries'), 'Production Flash library manifest mismatch')
            if path in verified:
                spec['library_manifest'] = path
                continue
            if independent:
                from build_tools.acquire_flash_inputs import AcquisitionError, load_manifest
                try:
                    libraries = load_manifest(input_path(root, path))['libraries']
                except AcquisitionError as error:
                    raise ValueError(str(error)) from error
                require(len(libraries) == 8 and len({item['resource'] for item in libraries}) == 8 and
                        all(item['name'] == target['name'] + '-' + Path(item['resource']).name.lower()
                            for item in libraries), 'Incomplete or foreign production SWC set')
            for library in manifest['libraries']:
                require(re.fullmatch(r'[0-9a-fA-F]{64}', library.get('sha256', '')),
                        'Invalid production Flash library SHA-256')
                binary = input_path(input_path(root, path).parent, library['name'])
                require(binary.is_file(), 'Missing production Flash library: ' + library['name'])
                require(sha(binary).lower() == library['sha256'].lower(), 'Production Flash library hash mismatch')
                if independent:
                    verify_swc_archive(binary, library)
            verified.add(path)
            spec['library_manifest'] = path
        elif kind == 'vehicle_markers':
            require(manifest['gameVersion'] == game_version
                    and manifest['clientBuild'] == pin['build'] and manifest['realm'] == pin['realm']
                    and manifest['clientRevision'] == pin['revision'],
                    'Production vehicle markers lock mismatch')
            if independent:
                require(manifest.get('resource') == 'gui/flash/battleVehicleMarkersApp.swf'
                        and re.fullmatch(r'gui-part\d+\.pkg', manifest.get('package', ''))
                        and re.fullmatch(r'[a-f0-9]{64}', manifest.get('sha256', '')),
                        'Invalid production vehicle markers resource')
            spec['locks'] = {identity['build']: path}
            spec['lock_pins'] = {identity['build']: pin['build']}
        else:
            require(manifest['game_version'] == game_version
                    and manifest['client_build'] == pin['build'] and manifest['realm'] == pin['realm']
                    and manifest.get('client_revision', None if independent else pin['revision']) == pin['revision']
                    and manifest['resource'] == spec['resource'], 'Production Gameface patch target mismatch: ' + name)
            require(all(re.fullmatch(r'[0-9a-f]{64}', manifest.get(k, '')) for k in ('source_sha256', 'output_sha256')),
                    'Invalid Gameface hashes: ' + name)
            spec.pop('patch_files', None)
            spec['patch_file'] = path
    if independent:
        hashes = profile.get('manifest_sha256', {})
        require(set(hashes) == set(pinned.values()) and
                all(sha(input_path(root, path)) == digest for path, digest in hashes.items()),
                'Production manifest hash mismatch')
    return generators


def development_package(target, mode):
    return mode != 'release' or target.get('development_only', False)


def python_overrides(root, config, release, version, components, development_only=False, runtime_realms=None, game_version=None):
    """Generated sources compiled in place of their checked-in counterparts."""
    python_spec = config['python']
    runtime_relative = Path(release['version_source']).relative_to(python_spec['source_root']).as_posix()
    runtime_target = python_spec['archive_root'] + '/' + str(Path(runtime_relative).with_suffix('.pyc')).replace('\\', '/')
    component_target = python_spec['archive_root'] + '/' + str(Path(python_spec['component_list']).with_suffix('.pyc')).replace('\\', '/')
    overrides = {runtime_target: override_version((root / release['version_source']).read_text(encoding='utf-8'),
                                                  version),
                 component_target: '# Generated from enabled build manifests.\nCOMPONENTS = %r\n' % (tuple(components),)}
    if runtime_realms is not None:
        overrides[runtime_target] += '\nRUNTIME_REALMS = %r\nGAME_VERSION = %r\n' % (tuple(runtime_realms), game_version)
    if development_only:
        overrides[runtime_target] += '\nDEVELOPMENT_ONLY = True\n'
    defaults_relative = Path(DEFAULT_VALUES).relative_to(python_spec['source_root']).with_suffix('.pyc').as_posix()
    overrides[python_spec['archive_root'] + '/' + defaults_relative] = render_defaults(root)
    return overrides


def package_entries(root, release, plan, compiled, generated, version):
    entries = {item['target']: (compiled / item['target']).read_bytes() for item in plan['python']}
    for item in plan['assets']:
        require(item['target'] not in entries, 'Duplicate archive target')
        entries[item['target']] = (generated[item['source']] if item['generator']
                                   else root / item['source']).read_bytes()
    require('meta.xml' not in entries, 'Manifest overrides package metadata')
    entries['meta.xml'] = metadata(release, version)
    return entries


def read_changelog(release, path):
    changelog = release['changelog']
    if path:
        changelog = [line.strip() for line in Path(path).read_text(encoding='utf-8-sig').splitlines() if line.strip()]
    require(isinstance(changelog, list) and len(changelog) <= 50
            and all(isinstance(s, str) and len(s) <= 500 for s in changelog), 'Invalid changelog')
    return changelog


def distribution_root(game_version):
    return 'mods/' + game_version + '/'


def write_distribution(root, config, plan, candidate, package, version, channel):
    """Write the defaults archive, dependency copies and manual-installation ZIP; return the defaults."""
    # Legacy standalone callers pass an unversioned plan. The compiler always supplies the resolved version.
    game_version = plan['game_version'] if 'game_version' in plan else config['game']['version']
    defaults = {item['target']: (root / item['source']).read_bytes() for item in plan['defaults']}
    # The defaults archive is required inside the distribution (the updater inventory reads it there); it is not
    # a standalone release asset, so it is built in memory and never written beside the candidate.
    buffer = io.BytesIO()
    zip_entries(buffer, defaults, zipfile.ZIP_DEFLATED)
    distribution = {distribution_root(game_version) + 'driftkings.wotmod': package.read_bytes(),
                    'Driftkings-defaults.zip': buffer.getvalue()}
    for name in plan['dependencies']:
        path = root / name
        target = candidate / 'dependencies' / path.name
        target.parent.mkdir(exist_ok=True)
        shutil.copyfile(path, target)
        distribution[distribution_root(game_version) + path.name] = path.read_bytes()
    instructions = ('Driftkings %s (%s), World of Tanks %s\n\n'
                    'Extract the mods directory into the game directory.\n'
                    'First installation: extract the Driftkings-defaults.zip inside this archive only when no Driftkings settings exist.\n'
                    'Updates: keep your existing mods/configs/driftkings settings.\n'
                    'No game files were installed by this build.\n') % (version, channel, game_version)
    distribution['INSTALL.txt'] = instructions.encode('utf-8')
    zip_entries(candidate / ('Driftkings-%s-WoT-%s.zip' % (version, game_version)), distribution, zipfile.ZIP_DEFLATED)
    return defaults


def artifact_files(candidate):
    return [p for p in sorted(candidate.rglob('*')) if p.is_file()]


def validate_isolated_args(args, channel=None):
    if not getattr(args, 'isolated_output', False):
        return
    require(args.mode in ('dev', 'debug'), '--isolated-output requires development mode; publication is forbidden')
    require(args.keep_source_version, '--isolated-output requires --keep-source-version')
    require(args.channel != 'stable' and channel != 'stable', '--isolated-output requires an experimental prerelease')


def build(args):
    validate_isolated_args(args)
    previous_bytecode = sys.dont_write_bytecode
    if args.plan or getattr(args, 'isolated_output', False):
        sys.dont_write_bytecode = True
    try:
        with ExitStack() as stack:
            return _build(args, stack)
    finally:
        sys.dont_write_bytecode = previous_bytecode


def _build(args, stack):
    root = ROOT
    config = read_json(root / 'build_data/build_config.json')
    release = read_json(root / 'build_data/release.json')
    check_release_identity(root, release)
    version, channel, source_version = select_version(root, release, args.version, args.channel)
    if args.mode == 'release':
        # Legacy publication callers may still pass --version as an assertion.
        require(version == release['version'], 'Version overrides are only allowed in development mode')
        require(source_version == version, 'Tracked release.json and source VERSION disagree')
    validate_isolated_args(args, channel)
    development = args.mode != 'release'
    tools = discover(root, vars(args))
    target = resolve_target(root, config, tools, args.target, args.mode, args.expect_realm, plan=args.plan)
    identity, profile = target['identity'], target['profile']
    realm, game_version = identity['realm'], target['game_version']
    if target.get('blockers'):
        # Validate available inputs without ever returning a buildable plan for a partial profile.
        require(args.plan, 'Missing production inputs for ' + target['name'])
        pins = {}
        if profile:
            build_plan(root, check_component_list=False, check_defaults=False, production=target,
                       game_root=tools['game_root'], check_game=True, diagnostics_only=True)
            pins = resource_pins(target, identity['build'])
        print(json.dumps(dict(mode=args.mode, target=target['name'], version=version, source_version=source_version,
                              read_only=True, status='BLOCKED', buildable=False, gameVersion=game_version,
                              source_client=identity, reference_snapshot=target['snapshot'], overrides=target['overrides'],
                              game_root=tools['game_root'], reference_root=tools['reference_root'],
                              distribution_root=distribution_root(game_version), profile_key=target['profile_key'],
                              pins=pins, reference_hashes=target['reference_hashes'],
                              blockers=target['blockers']), indent=2))
        raise ValueError('Plan blocked for %s: %s' % (target['name'], ', '.join(target['blockers'])))
    if profile:
        config = dict(config, generators=target['generators'])
    runtime_realms = distribution_realms(config, profile) if profile else [realm]
    evidence_realms = sorted(profile['realm_evidence']) if profile else []
    independent = bool(profile and target.get('profile_key') == target['name'])
    plan = build_plan(root, check_component_list=False, game_root=tools['game_root'], check_defaults=False,
                      production=target if profile else None, check_game=independent)
    plan['game_version'] = game_version
    plan['update_realms'] = [] if development_package(target, args.mode) else runtime_realms
    # Only frozen release candidates have a canonical location; development output stays in its run.
    canonical = None if development else output_path(root, config['package']['release_root'] + '/' + channel + '/' + version)
    if args.plan:
        preview = dict(mode=args.mode, target=target['name'], version=version, source_version=source_version,
                       channel=channel, read_only=True, tools=tools, gameVersion=game_version,
                       distribution_root=distribution_root(game_version),
                       output=str(canonical) if canonical else 'build/runs/<run-id>/output',
                       game_root=tools.get('game_root'), reference_root=tools.get('reference_root'),
                       source_client=identity, runtime_realms=runtime_realms, evidence_realms=evidence_realms,
                       pins=resource_pins(config, identity['build']), reference_snapshot=target.get('snapshot'),
                       python=len(plan['python']), assets=len(plan['assets']), defaults=len(plan['defaults']),
                       reference_hashes=target['reference_hashes'],
                       findings=plan_findings(version, source_version, runtime_realms, target))
        if independent:
            # Only report readiness after checking tools, real resources and the complete inventory.
            require_tools(tools)
            require(set(preview['pins']) == set(profile['generators']), 'Incomplete generator selection')
            preview.update(buildable=not target['blockers'], blockers=target['blockers'],
                           overrides=target['overrides'], development_only=development_package(target, args.mode))
        print(json.dumps(preview, indent=2))
        return canonical
    require_tools(tools)
    production_inputs = list(profile['generators'].values()) + list(profile['realm_evidence'].values()) if profile else []
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    # Validate all configuration-derived output names BEFORE reserving anything.
    for spec in config['generators'].values():
        output_path(root, spec['output'])
        if 'metadata' in spec:
            output_path(root, spec['metadata'])
    read_changelog(release, args.changelog)
    build_git = git_state(root, True)
    epoch = int(os.environ.get('SOURCE_DATE_EPOCH', build_git['epoch']))
    require(0 <= epoch <= 0xffffffff, 'SOURCE_DATE_EPOCH outside Python 2.7 header range')
    # One run-owned layout for every build: workspace (intermediates), output (artifacts), evidence (reports, logs).
    scope = stack.enter_context(IsolatedOutput(root, stamp))
    work, out, record = scope.path / 'workspace', scope.path / 'output', scope.path / 'evidence'
    logs = record / 'logs'
    report = dict(schema=1, status='running', run_id=stamp, mode=args.mode, version=version,
                  source_version=source_version, channel=channel, publishable=False,
                  gameVersion=game_version, target=target['name'], realm=realm,
                  development_only=development_package(target, args.mode), overrides=target.get('overrides'),
                  resource_pins=resource_pins(config, identity['build']),
                  reference_snapshot=target.get('snapshot'),
                  source_client=identity, runtime_realms=runtime_realms, evidence_realms=evidence_realms,
                  reference_hashes=target['reference_hashes'], tools=tools, git=build_git,
                  workspace=str(work), output=str(out), evidence=str(record), logs=str(logs),
                  wotmod=str(out / 'driftkings.wotmod'), canonical=str(canonical) if canonical else None)
    started = time.monotonic()
    try:
        write_json(record / 'state.json', dict(status='running', publishable=False))
        inventory = source_inventory(root, plan, production_inputs)
        report['inputs'] = inventory
        components = sorted(c['entrypoint'] for c in plan['components'] if c['enabled'] and c['kind'] == 'feature')
        overrides = python_overrides(root, config, release, version, components, report['development_only'],
                                     runtime_realms, game_version)
        scope.phase, scope.component = 'compile', 'python27'
        compiled = work / 'compiled'
        print('Compiling Python 2.7: %d modules (%s, %s)' % (len(plan['python']), version, channel), flush=True)
        report['python'] = run_worker(tools, work, logs,
                                      dict(action='compile',
                                           files=[dict(source=str(root / i['source']), target=i['target'])
                                                  for i in plan['python']],
                                           output=str(compiled), overrides=overrides, epoch=epoch), 'python')
        generated = generate(root, config, plan, tools, work, logs, epoch, identity)
        scope.phase, scope.component = 'package', None
        entries = package_entries(root, release, plan, compiled, generated, version)
        package = out / 'driftkings.wotmod'
        zip_entries(package, entries)
        verify_package(package, entries, version, release['package_id'])
        expected_defaults, selector, _ = assemble_defaults(root)
        verification = dict(action='verify', package=str(package), version=version, channel=channel,
                            game_version=game_version, components=components,
                            defaults=expected_defaults, selector=selector)
        release_manifest = None
        if not development:
            # Distribution artifacts exist only for release builds; WOTMOD verification never reads them.
            release_manifest = dict(schema=1, version=version, channel=channel, gameVersion=game_version,
                                    file='driftkings.wotmod', size=package.stat().st_size, sha256=sha(package),
                                    download='https://github.com/%s/releases/download/v%s/driftkings.wotmod' % (release['repository'], version),
                                    changelog=read_changelog(release, args.changelog))
            defaults = write_distribution(root, config, plan, out, package, version, channel)
            modpack = create_modpack(out, version, channel, game_version, defaults)
            write_json(out / 'modpack.json', modpack)
            release_manifest.update(schema=2, modpack=modpack)
            write_json(out / 'release.json', release_manifest)
            verification.update(manifest=str(out / 'release.json'), modpack=str(out / 'modpack.json'))
        scope.phase, scope.component = 'verify', 'python27'
        report['verification'] = run_worker(tools, work, logs, verification, 'verify')
        report['distribution'] = None if development else verify_distribution(out, package, release_manifest, version)
        require(source_inventory(root, plan, production_inputs) == inventory,
                'Build inputs changed during compilation; previous output preserved')
        # Publication is never granted by the compiler: signing, runtime evidence and approval are separate facts.
        report.update(status='success', publishable=False,
                      profile=publication_state.DEVELOPMENT_PROFILE if realm == 'CT' else publication_state.PRODUCTION_PROFILE,
                      verification_result='passed',
                      counts=dict(components=len(components), python=len(plan['python']), assets=len(plan['assets']),
                                  entries=len(entries), defaults=len(plan['defaults'])),
                      generated={name: sha(path) for name, path in generated.items()},
                      seconds=round(time.monotonic() - started, 3))
        report['eligible_for_signing'] = publication_state.eligible_for_signing(report)
        report['publication_state'] = publication_state.classify(report)
        report['artifacts'] = {p.relative_to(out).as_posix(): dict(size=p.stat().st_size, sha256=sha(p))
                               for p in artifact_files(out)}
        write_json(record / 'build-report.json', report)
        if not development:
            # The run output is the working release distribution. It stays staging until it is signed and stamped;
            # promote_run copies it, once, into build/releases.
            write_json(out / 'build-report.json', report)
            write_checksums(out)
            verify_checksums(out)
        write_json(record / 'state.json', dict(status='complete', publishable=False,
                                               completed=datetime.now(timezone.utc).isoformat()))
        print('Build complete: run=%s target=%s mode=%s' % (stamp, target['name'], args.mode), flush=True)
        print('  WOTMOD:   ' + str(out / 'driftkings.wotmod'), flush=True)
        print('  output:   ' + str(out), flush=True)
        print('  evidence: ' + str(record), flush=True)
        if canonical:
            print('  staging:  release output is not frozen; sign, stamp, then --promote-run', flush=True)
        return out
    except Exception as error:
        report['seconds'] = round(time.monotonic() - started, 3)
        record_failure(scope, report, error, write_json)
        raise


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--isolated-output', action='store_true',
                        help='Legacy flag: every build already uses the run layout; keeps the prerelease restrictions')
    parser.add_argument('--mode', choices=('dev', 'debug', 'release'), default='debug')
    parser.add_argument('--target', help='Build target ID from build_data/build_config.json')
    parser.add_argument('--version', help='Override packaged development version; in release mode, assert the committed version')
    parser.add_argument('--keep-source-version', action='store_true',
                        help='Legacy compatibility flag; compilation always leaves tracked version files unchanged')
    parser.add_argument('--channel', choices=('auto', 'stable', 'beta'), default='auto')
    parser.add_argument('--game-root', help='Read-only game installation override')
    parser.add_argument('--expect-realm', choices=('NA', 'EU', 'ASIA', 'CN', 'CT'),
                        help='Refuse to build unless the installed client has this realm')
    parser.add_argument('--changelog', help='UTF-8 changelog, one entry per line')
    parser.add_argument('--plan', action='store_true',
                        help='Verify target references and display version, outputs and tools without writing')
    parser.add_argument('--retain-runs', action='store_true',
                        help='Preview build/runs retention; performs no build. Add --apply to delete eligible runs')
    parser.add_argument('--apply', action='store_true', help='With --retain-runs: delete the eligible paths')
    parser.add_argument('--promote-run', type=Path,
                        help='Promote a stamped and signed release run into build/releases; performs no build')
    for key in TOOL_KEYS:
        if key != 'game_root':
            parser.add_argument('--' + key.replace('_', '-'), dest=key)
    return parser


def main():
    parser = argument_parser()
    args = parser.parse_args()
    if args.apply and not args.retain_runs:
        parser.error('--apply requires --retain-runs')
    if args.promote_run:
        try:
            print('Promoted: ' + str(promote_run(ROOT, args.promote_run)))
        except (ValueError, OSError, KeyError) as error:
            parser.exit(1, 'Promotion stopped: %s\n' % error)
        return
    if args.retain_runs:
        from build_tools.run_retention import run_retention
        try:
            run_retention(ROOT, apply=args.apply)
        except (ValueError, OSError, KeyError) as error:
            parser.exit(1, 'Retention failed: %s\n' % error)
        return
    try:
        build(args)
    except (ValueError, OSError, KeyError, TypeError, StopIteration, subprocess.SubprocessError,
            zipfile.BadZipFile) as error:
        if args.isolated_output:
            parser.exit(1, 'Build failed:\n' + exception_record(error)['traceback'])
        parser.exit(1, 'Build failed: %s\n' % error)


if __name__ == '__main__':
    main()
