"""Validate build inputs and resolve a package plan without compiling or deploying."""
import argparse
from copy import deepcopy
import base64
import subprocess
import ast
import fnmatch
import hashlib
import json
import re
import shutil
from pathlib import Path, PurePosixPath
import sys
import xml.etree.ElementTree as ET
import zipfile

try:
    from .components import read_components
    from .validate_locales import validate_catalogs
    from .generate_defaults import check_generated as check_default_values, defaults_sha256
    from .generate_ui_catalog import validate as validate_ui_catalog
    from .validate_installer_assets import validate as validate_installer_assets
except ImportError:
    from components import read_components
    from validate_locales import validate_catalogs
    from generate_defaults import check_generated as check_default_values, defaults_sha256
    from generate_ui_catalog import validate as validate_ui_catalog
    from validate_installer_assets import validate as validate_installer_assets

ROOT = Path(__file__).resolve().parents[1]
# Stable validation record vocabulary. The enabled subset lives in game.supported_realms.
PRODUCTION_REGIONS = ('EU', 'NA', 'ASIA', 'CN')
MANIFEST_KEYS = {'schema_version', 'id', 'kind', 'enabled', 'entrypoint', 'config_files', 'assets'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, '%s: duplicate key %s' % (path, key))
            result[key] = value
        return result
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_pairs)


def supported_realms(config):
    """Realms whose clients the build and installer accept."""
    realms = config['game'].get('supported_realms')
    require(isinstance(realms, list) and realms and
            all(isinstance(item, str) and re.fullmatch(r'[A-Z]{2,5}', item) for item in realms) and
            len(set(realms)) == len(realms) and (realms == ['CT'] or set(realms) <= set(PRODUCTION_REGIONS)),
            'Invalid supported_realms: a list of unique uppercase realm codes is required')
    return realms


def client_realm(text, config):
    """Normalize a version.xml realm and require it to be supported; SEA is the former ASIA name."""
    realm = (text or '').strip().upper()
    realm = 'ASIA' if realm == 'SEA' else realm
    require(realm in supported_realms(config), 'Unsupported game realm: %s' % (realm or 'missing'))
    return realm


def target_spec(config, name):
    """Expand one legacy realm pin, CT entry or self-contained production target."""
    entry = config.get('targets', {}).get(name)
    require(isinstance(entry, dict), 'Unknown build target: %s' % name)
    realm, build = entry.get('realm'), entry.get('build')
    require(isinstance(realm, str) and isinstance(build, str) and build.isdigit(),
            'Missing realm or build for target ' + name)
    game, ref = config['game'], config['reference']
    legacy = set(entry) == {'realm', 'build'}
    if realm in game['development_realms']:
        require(name == realm.lower() + build and legacy and build in ref['ct_builds'], 'Target %s has no reviewed CT build' % name)
        return dict(name=name, realm=realm, build=build, revision=ref['ct_builds'][build],
                    game_version=ref['ct_game_version'], snapshot=None, profile_key=None, development_only=True)
    require(realm in supported_realms(config), 'Unsupported target realm: ' + realm)
    if legacy:
        pin = ref['production_clients'].get(realm, {})
        require(pin.get('build') == build, 'Target %s does not match the pinned %s client build' % (name, realm))
        version, key = game['version'], realm
        require(name not in ref['production_profiles'], 'Conflicting legacy profile for ' + name)
    else:
        required = {'realm', 'build', 'game_version', 'revision', 'snapshot', 'development_only'}
        require(set(entry) - {'overrides'} == required
                and type(entry['development_only']) is bool, 'Incomplete or invalid target identity: ' + name)
        if 'overrides' in entry:
            require(isinstance(entry['overrides'], str) and entry['overrides'].isdigit(),
                    'Invalid overrides for ' + name)
        pin, version, key = entry, entry['game_version'], name
        profile = ref['production_profiles'].get(name, {})
        require(name not in ref['production_clients'] and isinstance(profile, dict) and 'alias_of' not in profile,
                'Target requires an independent production profile: ' + name)
    require(name == realm.lower() + build, 'Target name contradicts realm/build: ' + name)
    for field, value, pattern in (('game_version', version, r'\d+(?:\.\d+){3}'),
                                  ('revision', pin.get('revision'), r'\d+'),
                                  ('snapshot', pin.get('snapshot'), r'\d+(?:\.\d+){3}')):
        require(isinstance(value, str) and re.fullmatch(pattern, value), 'Invalid %s for %s' % (field, name))
    return dict(name=name, realm=realm, build=build, revision=pin['revision'], game_version=version,
                snapshot=pin['snapshot'], profile_key=key, overrides=entry.get('overrides'),
                development_only=entry.get('development_only', False))


def validate_targets(config):
    require(isinstance(config.get('targets'), dict) and config['targets'], 'Missing build targets')
    for name in config['targets']:
        target_spec(config, name)


def client_target(config, realm, build=None):
    """Only a unique match may be inferred. A region alone may cover several patches."""
    matches = [name for name, entry in config['targets'].items()
               if entry['realm'] == realm and (build is None or entry['build'] == build)]
    require(matches, 'Production client version/build/revision mismatch for %s #%s' % (realm, build))
    require(len(matches) == 1, 'Ambiguous target for %s, specify --target' % realm)
    return target_spec(config, matches[0])


def production_target(config, identity):
    target = client_target(config, identity['realm'], identity['build'])
    require(target['profile_key'] and identity['revision'] == target['revision'],
            'Production builds require a pinned production client')
    return target


def source_client(game_root, config):
    """Read version.xml without inferring the client version from the realm."""
    xml = ET.parse(Path(game_root) / 'version.xml')
    realm = (xml.findtext('meta/realm') or '').strip().upper()
    value = (xml.findtext('version') or '').strip()
    revision = (xml.findtext('meta/client') or '').strip()
    if realm in config['game'].get('development_realms', []):
        build, revision = ct_identity(xml, config)
        require(value == 'v.%s Common Test #%s' % (config['reference']['ct_game_version'], build),
                'Installed game version differs from build target')
    else:
        realm = client_realm(realm, config)
        match = re.fullmatch(r'v\.(\d+(?:\.\d+){3}) #(\d+)', value)
        message = 'Production client version/build/revision mismatch for ' + realm
        require(match, message)
        build = match[2]
        target = client_target(config, realm, build)
        require((match[1], revision) == (target['game_version'], target['revision']), message)
        if target['overrides']:
            require((xml.findtext('meta/overrides') or '').strip() == target['overrides'],
                    'Overrides mismatch for ' + target['name'])
        info = Path(game_root) / 'game_info.xml'
        if info.is_file():
            observed = ET.parse(info).findtext('.//version_name')
            require(observed and observed.strip() == target['snapshot'], 'WGC snapshot mismatch for ' + target['name'])
    return dict(realm=realm, build=build, revision=revision)


def _profile(config, realm):
    """Return the reviewed profile for a realm; an alias shares its target's pins and evidence.

    An alias may only add realm-specific reference hashes. Shared pins are still enforced by byte
    checks against the installed client (source hashes, native movie and Flash library digests).
    """
    profiles = config['reference']['production_profiles']
    entry = profiles.get(realm)
    if entry is None or 'alias_of' not in entry:
        return entry
    base = profiles.get(entry['alias_of'])
    require(base is not None and 'alias_of' not in base and 'pinned_identity' in base,
            'Production profile alias target is not a reviewed profile: ' + entry['alias_of'])
    require(set(entry) <= {'alias_of', 'reference_sha256_overrides', 'reference_python_lf'},
            'Production profile alias has unsupported fields for ' + realm)
    overrides = entry.get('reference_sha256_overrides', {})
    require(set(overrides) <= set(base['reference_sha256']) | {'sources/version.xml'},
            'Production profile alias overrides an unknown reference file for ' + realm)
    profile = dict(base)
    profile['reference_sha256'] = dict(base['reference_sha256'], **overrides)
    profile['reference_python_lf'] = entry.get('reference_python_lf', base.get('reference_python_lf', ()))
    return profile


def resolved_production_profile(config, realm, build=None):
    if realm not in supported_realms(config):
        return None
    target = client_target(config, realm, build)
    return deepcopy(_profile(config, target['profile_key']))


def production_profile(root, config, identity):
    """Require reviewed, build-specific source/resource contracts and realm evidence."""
    realm = identity['realm']
    target = production_target(config, identity)
    profile = deepcopy(_profile(config, target['profile_key']))
    require(profile is not None, 'Production resources are not verified for %s #%s: '
            'need Gameface patches, native SWF lock, Flash library manifest and realm evidence'
            % (realm, identity['build']))
    evidence = profile.get('realm_evidence', {})
    if target['profile_key'] == target['name']:
        require(profile.get('pinned_identity') == {k: target[k] for k in ('realm', 'build', 'revision', 'snapshot')},
                'Production profile identity mismatch for ' + target['name'])
        require(set(evidence) == {realm}, 'New target needs independent realm evidence: ' + target['name'])
    require(realm in evidence, 'Owner realm evidence is missing for %s #%s' % (realm, identity['build']))
    reviewed = {realm} if target['profile_key'] == target['name'] else set(config['reference']['production_clients'])
    require(set(evidence) <= set(supported_realms(config)) and set(evidence) <= reviewed,
            'Production profile contains unsupported or unpinned runtime realms')
    for evidence_path in evidence.values():
        require(input_path(root, evidence_path).is_file(), 'Missing production realm evidence: ' + evidence_path)
    return profile


def report_target(config, report):
    identity = report.get('source_client')
    require(isinstance(identity, dict) and set(identity) == {'realm', 'build', 'revision'},
            'Build report lacks a production source identity')
    target = production_target(config, identity)
    require(report.get('realm', identity['realm']) == identity['realm'], 'Build report realm evidence mismatch')
    for field, key in (('target', 'name'), ('gameVersion', 'game_version'), ('reference_snapshot', 'snapshot')):
        require(field not in report or report[field] == target[key], 'Build report target mismatch: ' + field)
    require(not target['development_only'] and not report.get('development_only', False),
            'Development-only target cannot be released: ' + target['name'])
    if target['profile_key'] == target['name']:
        # A development artifact predating production approval must never acquire release status.
        require(report.get('mode') == 'release' and report.get('development_only') is False,
                'Independent target requires an explicit release report')
        for field, key in (('target', 'name'), ('gameVersion', 'game_version'),
                           ('reference_snapshot', 'snapshot'), ('overrides', 'overrides')):
            require(report.get(field) == target[key], 'Build report target mismatch: ' + field)
        profile = config['reference']['production_profiles'][target['name']]
        require(not profile.get('pending_gameface'), 'Incomplete production profile')
        fields = {'flash': 'library_manifest', 'vehicle_markers': 'locks',
                  'gameface_patch': 'patch_file', 'native_battleinfo_patch': 'patch_file'}
        expected = {name: {fields[spec['kind']]: profile['generators'][name]}
                    for name, spec in config['generators'].items() if spec['kind'] in fields}
        require(report.get('resource_pins') == expected, 'Build report resource pins mismatch')
    return target


def distribution_realms(config, profile):
    """Distribution policy for one shared package. Evidence describes inputs, never entitlement."""
    realms = sorted(supported_realms(config))
    require(set(realms) == set(PRODUCTION_REGIONS),
            'Shared updates require all production realms: schema 2 has no regional routing')
    # A confirmed conflict in a required native input needs a new reviewed distribution plan.
    # Never silently deliver a partial package through the shared updater.
    require(profile.get('incompatible_resources', {}) == {},
            'Known native resource incompatibility blocks shared distribution')
    return realms


def production_realms(root, config, report, game_version=None):
    target = report_target(config, report)
    require(game_version is None or game_version == target['game_version'], 'Release artifacts target another client')
    identity = report['source_client']
    profile = production_profile(root, config, identity)
    evidence = sorted(profile['realm_evidence'])
    if 'evidence_realms' in report:
        realms = distribution_realms(config, profile)
        require(report['evidence_realms'] == evidence, 'Build report realm evidence mismatch')
    else:
        # Legacy reports retain exactly their original scope. Never widen a signed installer.
        require(target['profile_key'] != target['name'] or report.get('version') == '0.1.11',
                'Missing build report realm evidence')
        realms = evidence
    require(report.get('realm') == identity['realm'] and set(realms) <= set(PRODUCTION_REGIONS)
            and report.get('runtime_realms') == realms, 'Build report realm evidence mismatch')
    return realms


def relative_path(value):
    require(isinstance(value, str) and value and '\\' not in value and ':' not in value,
            'Expected a relative POSIX path: %r' % value)
    path = PurePosixPath(value)
    require(not path.is_absolute() and all(p not in ('', '.', '..') for p in value.split('/')),
            'Unsafe path: %s' % value)
    return path


def input_path(root, value):
    relative_path(value)
    result = root / value
    require(result.resolve().is_relative_to(root.resolve()), 'Input escapes repository: %s' % value)
    return result


def expand_asset(root, asset, exclusions):
    require(set(asset) == {'source', 'target', 'generator'}, 'Invalid asset fields: %r' % asset)
    source, target = asset['source'], asset['target']
    relative_path(target)
    require(target == 'licence' or target.startswith('res/'), 'Invalid WOTMOD target: %s' % target)
    source_path = input_path(root, source)
    recursive = source.endswith('/**')
    require(recursive == target.endswith('/**'), 'Source/target glob mismatch: %s' % source)
    require('*' not in source[:-3] and '*' not in target[:-3] if recursive else '*' not in source + target,
            'Only a trailing /** is supported: %s' % source)
    if asset['generator'] is not None:
        require(not recursive, 'Generated assets must name one file')
        return [dict(asset)]
    base = input_path(root, source[:-3]) if recursive else source_path
    files = sorted(p for p in base.rglob('*') if p.is_file()) if recursive else [base]
    result = []
    for path in files:
        source_name = path.relative_to(root).as_posix()
        if any(fnmatch.fnmatchcase(source_name, pattern) for pattern in exclusions):
            continue
        require(path.is_file(), 'Missing asset: %s' % source_name)
        require(path.resolve().is_relative_to(root.resolve()), 'Asset escapes repository: %s' % path)
        destination = target[:-3] + '/' + path.relative_to(base).as_posix() if recursive else target
        result.append({'source': source_name, 'target': destination, 'generator': None})
    require(result, 'Empty asset selection: %s' % source)
    return result


def apply_patch_set(raw, patch):
    """Apply a version-pinned text patch in memory; refuse different game bundles."""
    require(hashlib.sha256(raw).hexdigest() == patch['source_sha256'], 'Unsupported carousel bundle hash')
    text = raw.decode('utf-8')
    for operation in patch['operations']:
        require(text.count(operation['find']) == operation['count'], 'Carousel patch occurrence mismatch')
        text = text.replace(operation['find'], operation['replace'])
    result = text.encode('utf-8')
    require(hashlib.sha256(result).hexdigest() == patch['output_sha256'], 'Carousel patch output hash mismatch')
    return result


def ct_client_build(game_root, config):
    """Return (build, revision) of an installed CT client; unknown builds or revisions are refused."""
    return ct_identity(ET.parse(Path(game_root) / 'version.xml'), config)


def ct_identity(version, config):
    match = re.fullmatch(r'v\.(\d+\.\d+\.\d+\.\d+) Common Test #(\d+)', (version.findtext('version') or '').strip())
    require(match is not None, 'Unknown installed CT build identifier')
    build = match.group(2)
    revision = (version.findtext('meta/client') or '').strip()
    require(config['reference']['ct_builds'].get(build) == revision, 'Unsupported installed CT build or revision')
    return build, revision


def gameface_patch_for_build(root, spec, build):
    """Select the pinned variant for exactly this CT build; never fall back to another build's patch.

    Single-file generators (native documents, crew barracks) keep their historical pin unchanged;
    their exact source hash is still enforced by apply_patch_set.
    """
    if 'patch_files' not in spec:
        return read_json(input_path(root, spec['patch_file']))
    require(build in spec['patch_files'], 'No Gameface patch pinned for CT #%s: %s' % (build, spec['resource']))
    patch = read_json(input_path(root, spec['patch_files'][build]))
    require(patch['client_build'] == build and patch['resource'] == spec['resource'],
            'Gameface patch build identity mismatch for CT #' + build)
    return patch


def read_gameface_resource(game_root, packages, resource):
    raw = None
    for name in packages:
        with zipfile.ZipFile(Path(game_root) / name) as archive:
            if resource in archive.namelist():
                require(raw is None, 'Ambiguous Gameface resource')
                raw = archive.read(resource)
    require(raw is not None, 'Gameface resource not found')
    return raw


JAVASCRIPT_TOOLS = 'build_tools/javascript'
JAVASCRIPT_SETUP = 'npm --prefix build_tools/javascript ci --ignore-scripts'


def battleinfo_parser_pin(root, patch):
    """Static check: manifest, package.json and lockfile must name the same exact parser version."""
    tools = Path(root) / JAVASCRIPT_TOOLS
    wanted = patch['parser_version']
    declared = read_json(tools / 'package.json').get('devDependencies', {}).get('acorn')
    locked = read_json(tools / 'package-lock.json').get('packages', {}).get('node_modules/acorn', {}).get('version')
    require(declared == wanted and locked == wanted,
            'BattleInfo AST parser acorn %s is not pinned in %s (package.json: %s, package-lock.json: %s)'
            % (wanted, JAVASCRIPT_TOOLS, declared, locked))


def require_battleinfo_toolchain(root, patch, which=shutil.which):
    """Fail early and clearly when Node.js or the locked parser is missing; never installs anything."""
    battleinfo_parser_pin(root, patch)
    node = which('node')
    require(node, 'Node.js was not found on PATH; the BattleInfo AST patch needs it. Install Node.js, then run: '
            + JAVASCRIPT_SETUP)
    package = Path(root) / JAVASCRIPT_TOOLS / 'node_modules/acorn/package.json'
    require(package.is_file(), 'acorn is not installed in %s/node_modules; run: %s' % (JAVASCRIPT_TOOLS, JAVASCRIPT_SETUP))
    installed = read_json(package).get('version')
    require(installed == patch['parser_version'], 'acorn %s is installed in %s/node_modules but %s is required; run: %s'
            % (installed, JAVASCRIPT_TOOLS, patch['parser_version'], JAVASCRIPT_SETUP))
    return node


def apply_battleinfo_patch(raw, patch, root=ROOT):
    require(patch['resource'] == 'gui/gameface/_dist/production/mono/post_battle/random/bundle.js', 'Invalid BattleInfo target')
    if patch['realm'] != 'CT':
        require(hashlib.sha256(raw).hexdigest() == patch['source_sha256'], 'BattleInfo source hash mismatch')
    node = require_battleinfo_toolchain(root, patch)
    job = json.dumps({'input': base64.b64encode(raw).decode('ascii'), 'manifest': patch}).encode('utf-8')
    from build_tools.isolated_output import active_output, tool_environment
    scope = active_output()
    process_options = dict(cwd=str(scope.path / 'workspace'), env=tool_environment()) if scope else {}
    result = subprocess.run([node, str(Path(root) / 'build_tools/native_battleinfo_patch.cjs')], input=job,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, **process_options)
    require(result.returncode == 0, 'BattleInfo AST patch failed: ' + result.stderr.decode('utf-8', 'replace'))
    output = base64.b64decode(json.loads(result.stdout)['output'])
    require(hashlib.sha256(output).hexdigest() == patch['output_sha256'], 'BattleInfo output hash mismatch')
    return output


def verify_gameface_chunks(profile, generators, game_root=None):
    """Pin the imports used by the hangar bridges and the BattleInfo React factory."""
    required = {}
    for name in ('carousel_bridge', 'crew_tooltip_bridge', 'battleinfo_native'):
        if name not in generators:
            continue
        spec = generators[name]
        folder = relative_path(spec['resource']).parent.parent / 'chunks'
        for chunk in ('lib.js', 'rolldown-runtime.js'):
            resource = (folder / chunk).as_posix()
            required.setdefault(resource, set()).update(spec['game_packages'])
    hashes = profile.get('gameface_chunks', {})
    require(set(hashes) == set(required), 'Incomplete Gameface chunk pins')
    for resource, packages in required.items():
        require(re.fullmatch(r'[0-9a-f]{64}', hashes[resource]), 'Invalid Gameface chunk hash')
        if game_root:
            raw = read_gameface_resource(game_root, sorted(packages), resource)
            require(hashlib.sha256(raw).hexdigest() == hashes[resource],
                    'Gameface import changed: ' + resource)


def locale_coverage(locales, version):
    """Reuse the same catalogs only for explicitly reviewed game versions."""
    extra = locales.get('compatible_game_versions', [])
    require(isinstance(extra, list) and all(isinstance(item, str) and re.fullmatch(r'\d+(?:\.\d+){3}', item)
                                            for item in extra), 'Invalid locale compatibility list')
    return version == locales['game_version'] or version in extra


def build_plan(root=ROOT, check_generated=False, check_game=False, check_component_list=True, game_root=None,
               check_defaults=True, production=None, *, diagnostics_only=False):
    root = Path(root).resolve()
    config = read_json(root / 'build_data/build_config.json')
    require(config['schema_version'] == 1, 'Unsupported build schema')
    require(not {'root', 'realm'} & set(config['game']) and 'root' not in config['reference'],
            'Machine-specific game/reference paths belong in build_data/toolchain.local.json')
    supported_realms(config)
    validate_targets(config)
    pending = set()
    if production is not None:
        selected = production_target(config, production['identity'])
        require(all(production[k] == value for k, value in selected.items()),
                'Plan contradicts configured production target')
        profile = production_profile(root, config, production['identity'])
        require(profile == production['profile'], 'Production profile changed during planning')
        pin = profile['pinned_identity']
        pending = set(profile.get('pending_gameface', []))
        require(not pending or (diagnostics_only and selected['development_only'] and
                                production['blockers']), 'Incomplete production plan')
        require(not pending.intersection(production['generators']) and
                set(production['generators']) | pending == set(config['generators']),
                'Production generator inventory mismatch')
        # Pending outputs still belong to components, but have no selectable patch or fallback.
        pending_outputs = {name: config['generators'][name]['output'] for name in pending}
        config = dict(config, generators=production['generators'])
        resource_version, resource_snapshot = selected['game_version'], pin['snapshot']
        if selected['profile_key'] == selected['name']:
            verify_gameface_chunks(profile, config['generators'], game_root if check_game else None)
    else:
        pin = None
        resource_version, resource_snapshot = config['reference']['ct_game_version'], config['reference']['version']
    require(config['python']['version'] == '2.7', 'WoT client requires Python 2.7 bytecode')
    require(config['python']['optimize'] == 0, 'Only Python optimize=0 is supported for the runtime contract')
    require(config['package']['name'] == 'driftkings.wotmod', 'Package filename must match the updater contract')
    require(config['package']['compression'] == 'stored', 'WOTMOD must use ZIP_STORED')
    require(config['defaults']['install_policy'] == 'missing_only' and config['defaults']['in_wotmod'] is False,
            'Defaults must be installed separately without overwriting user settings')
    relative_path(config['python']['archive_root'])
    relative_path(config['defaults']['install_root'])
    python_root = input_path(root, config['python']['source_root'])
    manifest_path = input_path(root, config['components']['source'])
    defaults_root = input_path(root, config['defaults']['source_root'])
    plan = {'python': [], 'assets': [], 'defaults': [], 'dependencies': [], 'components': [], 'warnings': []}
    owners = {}

    def claim(target, owner):
        relative_path(target)
        key = target.casefold()
        require(key not in owners, 'Duplicate archive target %s (%s, %s)' % (target, owners.get(key), owner))
        owners[key] = owner

    python_files = set()
    for pattern in config['python']['include']:
        python_files.update(p for p in python_root.glob(pattern) if p.is_file())
    exclusions = {input_path(python_root, value) for value in config['python'].get('exclude', [])}
    require(exclusions <= python_files, 'Unknown Python source exclusion')
    python_files -= exclusions
    for path in sorted(python_files):
        source = path.relative_to(python_root).as_posix()
        input_path(root, path.relative_to(root).as_posix())
        target = config['python']['archive_root'] + '/' + str(PurePosixPath(source).with_suffix('.pyc'))
        claim(target, 'python')
        plan['python'].append({'source': path.relative_to(root).as_posix(), 'target': target})
    require(python_files, 'No Python sources')
    require((python_root / config['python']['entrypoint']).is_file(), 'Missing mod entrypoint')
    active_entrypoints, declared_configs = [], set()
    manifests = read_components(root, config['components']['source'])
    for manifest in manifests:
        path = manifest_path
        require(set(manifest) == MANIFEST_KEYS and manifest['schema_version'] == 1,
                '%s: invalid component schema' % path.name)
        require(type(manifest['enabled']) is bool, '%s: enabled must be boolean' % path.name)
        require(manifest['kind'] in ('feature', 'shared'), '%s: unknown kind' % path.name)
        require(isinstance(manifest['config_files'], list) and isinstance(manifest['assets'], list),
                '%s: expected config_files and assets lists' % path.name)
        entrypoint = manifest['entrypoint']
        if manifest['kind'] == 'feature':
            require(isinstance(entrypoint, str) and entrypoint and all(p.isidentifier() for p in entrypoint.split('.')),
                    '%s: invalid entrypoint' % path.name)
            module = python_root / 'driftkings' / (entrypoint.replace('.', '/') + '.py')
            require(module.is_file(), '%s: missing entrypoint source' % path.name)
            if manifest['enabled']:
                active_entrypoints.append(entrypoint)
        else:
            require(entrypoint is None, '%s: shared modules cannot be startup features' % path.name)
        for name in manifest['config_files']:
            default = input_path(defaults_root, name)
            require(default.is_file(), '%s: missing default %s' % (path.name, name))
            require(name not in declared_configs, 'Duplicate config owner: %s' % name)
            declared_configs.add(name)
        # Validate disabled declarations too; only enabled assets enter the plan.
        for asset in manifest['assets']:
            for item in expand_asset(root, asset, config['assets']['exclude']):
                generator = item['generator']
                if generator is not None:
                    require(generator in config['generators'] or generator in pending,
                            'Unknown generator: %s' % generator)
                    spec = ({'output': pending_outputs[generator]} if generator in pending
                            else config['generators'][generator])
                    require(item['source'] in (spec['output'], spec.get('metadata')),
                            'Generator output mismatch: %s' % generator)
                    input_path(root, spec['output'])
                    if check_generated:
                        require((root / item['source']).is_file(), 'Missing generated asset: %s' % item['source'])
                    elif manifest['enabled'] and not (root / item['source']).is_file():
                        plan['warnings'].append('Pending generation: ' + item['source'])
                if manifest['enabled']:
                    claim(item['target'], manifest['id'])
                    plan['assets'].append(item)
        plan['components'].append(manifest)

    plan['warnings'].extend(validate_installer_assets(root, plan['assets'])['warnings'])
    component_list = input_path(python_root, config['python']['component_list'])
    tree = ast.parse(component_list.read_text(encoding='utf-8'))
    current = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == 'COMPONENTS' for t in n.targets))
    require(len(set(active_entrypoints)) == len(active_entrypoints), 'Duplicate component entrypoint')
    if check_component_list:
        require(tuple(sorted(active_entrypoints)) == tuple(current),
                'component_list.py does not match enabled manifests')

    selected_defaults = set()
    for pattern in config['defaults']['include']:
        selected_defaults.update(p for p in defaults_root.glob(pattern) if p.is_file())
    for path in sorted(selected_defaults):
        read_json(path)
        name = path.relative_to(defaults_root).as_posix()
        input_path(defaults_root, name)
        plan['defaults'].append({'source': path.relative_to(root).as_posix(),
                                 'target': config['defaults']['install_root'] + '/' + name})
    require({p.relative_to(defaults_root).as_posix() for p in selected_defaults} == declared_configs | {'load.json'},
            'Default profile files and component declarations differ')

    # Standalone distribution: OpenWG Gameface and ModsListAPI are neither declared nor shipped.
    require('ui_dependencies' not in config, 'External UI dependencies are not part of the standalone distribution')
    obsolete = root / 'res/wotmods'
    require(not obsolete.is_dir() or not any(obsolete.glob('*.wotmod')), 'Obsolete external UI packages present in res/wotmods')

    locales = read_json(root / 'build_data/locales.json')
    locale_version = resource_version if pin else config['game']['version']
    require(locales['schema_version'] == 1 and locale_coverage(locales, locale_version),
            'Locale target mismatch')
    require(len(set(locales['locales'])) == len(locales['locales']), 'Duplicate locales')
    locale_source = ast.parse((python_root / 'driftkings/locale_support.py').read_text(encoding='utf-8'))
    languages = next(ast.literal_eval(node.value) for node in locale_source.body
                     if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'LANGUAGES'
                                                            for target in node.targets))
    require([code for code, _ in languages] == locales['locales'], 'Runtime and build locale lists differ')
    require(set(locales['regions']) == {'EU', 'NA', 'ASIA'}, 'Missing locale region')
    for region, codes in locales['regions'].items():
        require(set(codes) <= set(locales['locales']), 'Unknown locale in region: %s' % region)
    for language in locales['locales']:
        resource = 'res/mods/driftkings/text/' + language + '.yml'
        require((root / 'mod' / resource).is_file(), 'Missing locale: %s' % language)
        require(any(item['target'] == resource for item in plan['assets']),
                'Locale is not packaged: %s' % language)
    validate_catalogs(root)
    validate_ui_catalog(root, plan)
    if check_defaults:
        check_default_values(root)
    snapshot = read_json(root / 'build_data/defaults_snapshot.json')
    require({item['path'] for item in snapshot['files']} == {p.relative_to(defaults_root).as_posix()
                                                             for p in selected_defaults},
            'Defaults snapshot inventory mismatch')
    for item in snapshot['files']:
        path = input_path(defaults_root, item['path'])
        require(defaults_sha256(path) == item['sha256'], 'Defaults snapshot hash mismatch: %s' % item['path'])
    for generator, spec in config['generators'].items():
        if spec['kind'] == 'flash':
            require(input_path(root, spec['entrypoint']).is_file(), 'Missing Flash entrypoint')
            for name in spec['source_paths']:
                require(input_path(root, name).is_dir(), 'Missing Flash source directory: %s' % name)
            library_manifest = input_path(root, spec['library_manifest'])
            libraries = read_json(library_manifest)
            require(libraries['game_version'] == resource_version and
                    libraries['source_version'] == resource_snapshot, 'Flash reference version mismatch')
            for library in libraries['libraries']:
                path = input_path(library_manifest.parent, library['name'])
                require(hashlib.sha256(path.read_bytes()).hexdigest().lower() == library['sha256'].lower(),
                        'Flash library hash mismatch: %s' % library['name'])
        elif spec['kind'] == 'vehicle_markers':
            require(input_path(root, spec['entrypoint']).is_file(), 'Missing vehicle marker Flash source')
            allowed = {selected['build']} if pin else set(config['reference']['ct_builds'])
            require(spec['locks'] and set(spec['locks']) <= allowed, 'Vehicle marker lock pinned to an unknown build')
            digests = set()
            for build, relative in sorted(spec['locks'].items()):
                lock = read_json(input_path(root, relative))
                require(lock['gameVersion'] == resource_version, 'Vehicle marker version mismatch')
                # The historical lock predates build tagging and stays byte-identical: it is #995 only.
                require(lock.get('clientBuild', '995') == (pin['build'] if pin else build),
                        'Vehicle marker lock belongs to another build')
                require(re.match(r'^[a-f0-9]{64}$', lock['sha256']), 'Invalid marker movie digest')
                if check_game and pin:
                    require(game_root, 'A game installation is required to check game resources')
                    package = input_path(Path(game_root) / 'res/packages', lock['package'])
                    with zipfile.ZipFile(package) as archive:
                        require(archive.namelist().count(lock['resource']) == 1 and
                                hashlib.sha256(archive.read(lock['resource'])).hexdigest() == lock['sha256'],
                                'Vehicle marker native movie mismatch')
                digests.add(lock['sha256'])
            require(len(digests) == len(spec['locks']), 'Vehicle marker locks must pin distinct native movies')
        elif spec['kind'] == 'gameface_patch':
            require(spec['implementation'] == 'replace_exact', 'Unsupported patch implementation')
            variants = spec.get('patch_files')
            if variants is not None:
                require(variants and set(variants) <= set(config['reference']['ct_builds']),
                        'Gameface patch pinned to an unknown CT build')
            default_build = pin['build'] if pin else '995'
            realms = [pin['realm']] if pin else config['game']['development_realms']
            for build, relative in sorted((variants or {default_build: spec['patch_file']}).items()):
                patch = read_json(input_path(root, relative))
                require(patch['schema_version'] == 1 and patch['game_version'] == resource_version
                        and patch['realm'] in realms and patch['resource'] == spec['resource']
                        and patch['client_build'] == build,
                        'Gameface patch target mismatch for #' + build)
                require(patch['operations'], 'Empty Gameface patch for #' + build)
                for operation in patch['operations']:
                    require(set(operation) == {'find', 'replace', 'count'} and isinstance(operation['find'], str)
                            and operation['find'] and isinstance(operation['replace'], str)
                            and type(operation['count']) is int and operation['count'] > 0,
                            'Invalid Gameface patch operation for #' + build)
            if check_game:
                require(game_root, 'A game installation is required to check game resources')
                build = selected['build'] if pin else ct_client_build(game_root, config)[0]
                patch = gameface_patch_for_build(root, spec, build)
                raw = None
                for name in spec['game_packages']:
                    relative_path(name)
                    package = Path(game_root) / name
                    require(package.is_file(), 'Missing game resource package: %s' % package)
                    with zipfile.ZipFile(package) as archive:
                        if spec['resource'] in archive.namelist():
                            require(raw is None, 'Ambiguous carousel bundle in game packages')
                            raw = archive.read(spec['resource'])
                require(raw is not None, 'Carousel bundle not found in game packages')
                apply_patch_set(raw, patch)
        elif spec['kind'] == 'native_battleinfo_patch':
            require(spec['implementation'] == 'ast_battleinfo', 'Invalid BattleInfo implementation')
            patch = read_json(input_path(root, spec['patch_file']))
            require(patch['schema_version'] == 1 and patch['runtime_normalization'] == 'lf'
                    and patch['game_version'] == resource_version and patch['realm'] == (pin['realm'] if pin else 'CT')
                    and patch['client_build'] == (pin['build'] if pin else '995') and patch['resource'] == spec['resource']
                    and spec['resource'] == 'gui/gameface/_dist/production/mono/post_battle/random/bundle.js',
                    'BattleInfo version/target mismatch')
            for item in patch['runtime_inputs']:
                require(hashlib.sha256(input_path(root, item['path']).read_text(encoding='utf-8').encode('utf-8')).hexdigest() == item['sha256'],
                        'BattleInfo runtime input mismatch')
            require(re.match(r'^[a-f0-9]{64}$', patch['output_sha256']), 'Invalid BattleInfo output hash')
            battleinfo_parser_pin(root, patch)
            if check_game:
                apply_battleinfo_patch(read_gameface_resource(game_root, spec['game_packages'], spec['resource']), patch, root)
        elif spec['kind'] == 'csharp':
            require(input_path(root, spec['source']).is_file(), 'Missing C# source: %s' % spec['source'])
            require(isinstance(spec.get('additional_sources', []), list), 'Invalid additional C# sources')
            for source in spec.get('additional_sources', []):
                require(input_path(root, source).is_file(), 'Missing additional C# source: ' + source)
            input_path(root, spec['metadata'])
            require(isinstance(spec['references'], list), 'Invalid C# references')
        else:
            raise ValueError('Unknown generator kind: ' + generator)
    return None if diagnostics_only else plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-generated', action='store_true', help='Require generated outputs to exist')
    parser.add_argument('--check-game', action='store_true',
                        help='Verify carousel patches against read-only game packages')
    parser.add_argument('--game-root',
                        help='Read-only game installation; defaults to the local toolchain configuration')
    parser.add_argument('--write-plan', type=Path, help='Write a resolved JSON plan for compiler development')
    args = parser.parse_args()
    try:
        game_root = None
        if args.check_game:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from build_tools.toolchain import discover, require_game_root
            game_root = require_game_root(discover(ROOT, dict(game_root=args.game_root)))
        plan = build_plan(check_generated=args.check_generated, check_game=args.check_game, game_root=game_root)
    except (ValueError, KeyError, TypeError, OSError, StopIteration, zipfile.BadZipFile) as error:
        parser.exit(1, 'Build data error: %s\n' % error)
    if args.write_plan:
        args.write_plan.parent.mkdir(parents=True, exist_ok=True)
        args.write_plan.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print('Valid: %d manifests, %d Python modules, %d assets, %d defaults, %d dependencies' %
          tuple(len(plan[key]) for key in ('components', 'python', 'assets', 'defaults', 'dependencies')))
    for warning in plan['warnings']:
        print('NOTE: ' + warning)


if __name__ == '__main__':
    main()
