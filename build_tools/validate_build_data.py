"""Validate build inputs and resolve a package plan without compiling or deploying."""
import argparse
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
            len(set(realms)) == len(realms),
            'Invalid supported_realms: a list of unique uppercase realm codes is required')
    return realms


def client_realm(text, config):
    """Normalize a version.xml realm and require it to be supported; SEA is the former ASIA name."""
    realm = (text or '').strip().upper()
    realm = 'ASIA' if realm == 'SEA' else realm
    require(realm in supported_realms(config), 'Unsupported game realm: %s' % (realm or 'missing'))
    return realm


def source_client(game_root, config):
    """Identify an installed client against the pinned source identities."""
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
        pin = config['reference']['production_clients'].get(realm)
        require(pin is not None, 'No pinned production client identity for ' + realm)
        build = pin['build']
        require(value == 'v.%s #%s' % (config['game']['version'], build) and revision == pin['revision'],
                'Production client version/build/revision mismatch for ' + realm)
    return dict(realm=realm, build=build, revision=revision)


def resolved_production_profile(config, realm):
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


def production_profile(root, config, identity):
    """Require reviewed, build-specific source/resource contracts and realm evidence."""
    realm = identity['realm']
    pin = config['reference']['production_clients'].get(realm)
    require(pin is not None and (identity['build'], identity['revision']) == (pin['build'], pin['revision']),
            'Production builds require a pinned production client')
    profile = resolved_production_profile(config, realm)
    require(profile is not None, 'Production resources are not verified for %s #%s: '
            'need Gameface patches, native SWF lock, Flash library manifest and realm evidence'
            % (realm, identity['build']))
    evidence = profile['realm_evidence']
    require(realm in evidence, 'Owner realm evidence is missing for %s #%s' % (realm, identity['build']))
    require(set(evidence) <= set(supported_realms(config))
            and set(evidence) <= set(config['reference']['production_clients']),
            'Production profile contains unsupported or unpinned runtime realms')
    for evidence_path in evidence.values():
        require(input_path(root, evidence_path).is_file(), 'Missing production realm evidence: ' + evidence_path)
    return profile


def production_realms(root, config, report):
    identity = report.get('source_client')
    require(isinstance(identity, dict) and set(identity) == {'realm', 'build', 'revision'},
            'Build report lacks a production source identity')
    profile = production_profile(root, config, identity)
    realms = sorted(profile['realm_evidence'])
    require(report.get('realm') == identity['realm']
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


def build_plan(root=ROOT, check_generated=False, check_game=False, check_component_list=True, game_root=None,
               check_defaults=True):
    root = Path(root).resolve()
    config = read_json(root / 'build_data/build_config.json')
    require(config['schema_version'] == 1, 'Unsupported build schema')
    require(not {'root', 'realm'} & set(config['game']) and 'root' not in config['reference'],
            'Machine-specific game/reference paths belong in build_data/toolchain.local.json')
    supported_realms(config)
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
                    require(generator in config['generators'], 'Unknown generator: %s' % generator)
                    spec = config['generators'][generator]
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
    require(locales['schema_version'] == 1 and locales['game_version'] == config['game']['version'],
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
            require(libraries['game_version'] == config['reference']['ct_game_version'] and
                    libraries['source_version'] == config['reference']['version'], 'Flash reference version mismatch')
            for library in libraries['libraries']:
                path = input_path(library_manifest.parent, library['name'])
                require(hashlib.sha256(path.read_bytes()).hexdigest().lower() == library['sha256'].lower(),
                        'Flash library hash mismatch: %s' % library['name'])
        elif spec['kind'] == 'vehicle_markers':
            require(input_path(root, spec['entrypoint']).is_file(), 'Missing vehicle marker Flash source')
            require(spec['locks'] and set(spec['locks']) <= set(config['reference']['ct_builds']),
                    'Vehicle marker lock pinned to an unknown CT build')
            digests = set()
            for build, relative in sorted(spec['locks'].items()):
                lock = read_json(input_path(root, relative))
                require(lock['gameVersion'] == config['reference']['ct_game_version'], 'Vehicle marker version mismatch')
                # The historical lock predates build tagging and stays byte-identical: it is #995 only.
                require(lock.get('clientBuild', '995') == build, 'Vehicle marker lock belongs to another CT build')
                require(re.match(r'^[a-f0-9]{64}$', lock['sha256']), 'Invalid marker movie digest')
                digests.add(lock['sha256'])
            require(len(digests) == len(spec['locks']), 'Vehicle marker locks must pin distinct native movies')
        elif spec['kind'] == 'gameface_patch':
            require(spec['implementation'] == 'replace_exact', 'Unsupported patch implementation')
            variants = spec.get('patch_files')
            if variants is not None:
                require(variants and set(variants) <= set(config['reference']['ct_builds']),
                        'Gameface patch pinned to an unknown CT build')
            for build, relative in sorted((variants or {'995': spec['patch_file']}).items()):
                patch = read_json(input_path(root, relative))
                require(patch['schema_version'] == 1 and patch['game_version'] == config['reference']['ct_game_version']
                        and patch['realm'] in config['game']['development_realms'] and patch['resource'] == spec['resource']
                        and patch['client_build'] == build,
                        'Gameface patch target mismatch for CT #' + build)
                require(patch['operations'], 'Empty Gameface patch for CT #' + build)
                for operation in patch['operations']:
                    require(set(operation) == {'find', 'replace', 'count'} and isinstance(operation['find'], str)
                            and operation['find'] and isinstance(operation['replace'], str)
                            and type(operation['count']) is int and operation['count'] > 0,
                            'Invalid Gameface patch operation for CT #' + build)
            if check_game:
                require(game_root, 'A game installation is required to check game resources')
                build, _ = ct_client_build(game_root, config)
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
                    and patch['game_version'] == config['reference']['ct_game_version'] and patch['realm'] == 'CT'
                    and patch['client_build'] == '995' and patch['resource'] == spec['resource']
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
    return plan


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
