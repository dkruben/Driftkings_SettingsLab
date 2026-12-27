"""Independent EU inputs. No installed clients, proprietary fixtures or build workers."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from build_tools import compiler, validate_build_data as data


ROOT = Path(__file__).resolve().parents[2]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class EUInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = data.read_json(ROOT / 'build_data/build_config.json')
        self.identity = dict(realm='EU', build='1018', revision='2683203')
        self.profile = data.production_profile(ROOT, self.config, self.identity)
        self.paths = self.profile['generators']
        self.flash = self.paths['battle_flash']
        self.lock = self.paths['vehicle_markers_flash']
        self.manifest = data.read_json(ROOT / self.flash)

    def store(self, path, document):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(document), encoding='utf-8')
        self.profile['manifest_sha256'][path] = digest(dest.read_bytes())

    def partial_profile(self):
        self.config['targets']['eu1018']['development_only'] = True
        names = ['carousel_bridge', 'crew_tooltip_bridge', 'battleinfo_native']
        self.profile['pending_gameface'] = names
        del self.profile['gameface_chunks']
        for name in names:
            del self.profile['manifest_sha256'][self.paths.pop(name)]

    def fixtures(self):
        for path in set(self.paths.values()) - {self.flash}:
            self.store(path, data.read_json(ROOT / path))
        for index, item in enumerate(self.manifest['libraries']):
            movie = ('fixture %d' % index).encode()
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as archive:
                archive.writestr('catalog.xml', '<swc><libraries><library path="library.swf"/></libraries></swc>')
                archive.writestr('library.swf', movie)
            item.update(sha256=digest(stream.getvalue()), library_swf_sha256=digest(movie))
            binary = self.root / Path(self.flash).parent / item['name']
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(stream.getvalue())
        self.store(self.flash, self.manifest)

    def select(self):
        return compiler.production_generators(self.root, self.config, self.profile, self.identity,
                                              diagnostics_only=True)

    def test_raw_manifest_pins_and_independent_inputs(self):
        historical = data.resolved_production_profile(self.config, 'EU', '1011')
        self.assertTrue(set(historical['generators'].values()).isdisjoint(self.paths.values()))
        self.assertEqual(len(self.manifest['libraries']), 8)
        self.assertEqual(self.manifest['source_version'], '2.4.2.5556')
        self.assertEqual(set(self.profile['manifest_sha256']), set(self.paths.values()))
        for path, sha in self.profile['manifest_sha256'].items():
            self.assertEqual(digest((ROOT / path).read_bytes()), sha)
        for lib in self.manifest['libraries']:
            self.assertTrue(lib['name'].startswith('eu1018-'))
            self.assertRegex(lib['library_swf_sha256'], r'^[0-9a-f]{64}$')
        self.assertNotEqual(data.read_json(ROOT / self.lock)['sha256'],
                            data.read_json(ROOT / historical['generators']['vehicle_markers_flash'])['sha256'])

    def test_reviewed_gameface_only_and_shared_flash_selection(self):
        self.partial_profile()
        self.fixtures()
        selected = self.select()
        pins = compiler.resource_pins(dict(generators=selected), '1018')
        self.assertEqual(set(pins), set(self.paths))
        self.assertEqual(pins['vehicle_markers_flash'], {'locks': self.lock})
        self.assertEqual({name for name, spec in pins.items() if spec.get('library_manifest') == self.flash},
                         {'battle_flash', 'panels_flash', 'reticle_flash'})
        self.assertEqual(sum('patch_file' in spec for spec in pins.values()), 10)
        for name in ('carousel_bridge', 'crew_tooltip_bridge', 'battleinfo_native'):
            self.assertNotIn(name, selected)

    def test_pending_never_builds_or_inherits_a_default(self):
        self.partial_profile()
        with self.assertRaisesRegex(ValueError, 'not verified'):
            compiler.production_generators(self.root, self.config, self.profile, self.identity)
        self.profile['pending_gameface'] = []
        with self.assertRaisesRegex(ValueError, 'Incomplete production resource pins'):
            self.select()

    def test_missing_generator_cannot_be_hidden_as_pending_gameface(self):
        self.partial_profile()
        del self.paths['battle_flash']
        self.profile['pending_gameface'].append('battle_flash')
        with self.assertRaisesRegex(ValueError, 'Invalid pending'):
            self.select()

    def test_reject_other_build_swc(self):
        self.fixtures()
        lib = self.manifest['libraries'][0]
        lib['name'] = lib['name'].replace('eu1018-', 'eu1011-')
        self.store(self.flash, self.manifest)
        with self.assertRaisesRegex(ValueError, 'foreign'):
            self.select()

    def test_missing_library(self):
        self.fixtures()
        self.manifest['libraries'].pop()
        self.store(self.flash, self.manifest)
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            self.select()

    def test_reject_modified_outer_or_inner_movie(self):
        for field, error in [('sha256', 'Flash library hash'), ('library_swf_sha256', 'Internal library.swf')]:
            with self.subTest(field=field):
                self.fixtures()
                self.manifest['libraries'][0][field] = '0' * 64
                self.store(self.flash, self.manifest)
                with self.assertRaisesRegex(ValueError, error):
                    self.select()

    def test_missing_swc_even_with_manifest(self):
        self.store(self.flash, self.manifest)
        with self.assertRaisesRegex(ValueError, 'Missing production Flash library'):
            self.select()

    def test_reject_foreign_native_lock(self):
        self.fixtures()
        for change in (dict(clientRevision='2672068'), dict(clientBuild='1011'), dict(resource='x.swf')):
            with self.subTest(change=change):
                self.store(self.lock, dict(data.read_json(ROOT / self.lock), **change))
                with self.assertRaisesRegex(ValueError, 'vehicle markers'):
                    self.select()

    def test_manifest_line_endings_are_significant(self):
        self.fixtures()
        path = self.root / self.lock
        path.write_bytes(path.read_bytes() + b'\r\n')
        with self.assertRaisesRegex(ValueError, 'manifest hash'):
            self.select()

    def test_gameface_revision_required(self):
        self.fixtures()
        path = self.paths['crew_barracks_bridge']
        patch = data.read_json(ROOT / path)
        del patch['client_revision']
        self.store(path, patch)
        with self.assertRaisesRegex(ValueError, 'Gameface patch target'):
            self.select()

    def test_complete_generator_selection_and_isolation(self):
        self.fixtures()
        original = json.dumps(self.config)
        eu = data.resolved_production_profile(self.config, 'EU', '1011')
        legacy = dict(realm='EU', build='1011', revision='2672068')
        for path in set(eu['generators'].values()):
            if path.endswith('manifest.eu1011.json'):
                manifest = data.read_json(ROOT / path)
                for entry in manifest['libraries']:
                    lib = self.root / Path(path).parent / entry['name']
                    lib.parent.mkdir(parents=True, exist_ok=True)
                    lib.write_bytes(b'historical fixture')
                    entry['sha256'] = digest(lib.read_bytes())
            else:
                manifest = data.read_json(ROOT / path)
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps(manifest))
        for identity, profile in [(self.identity, self.profile), (legacy, eu), (self.identity, self.profile)]:
            selected = compiler.production_generators(self.root, self.config, profile, identity)
            pins = compiler.resource_pins(dict(generators=selected), identity['build'])
            self.assertEqual(len(pins), 17)
            self.assertEqual(sum('patch_file' in item for item in pins.values()), 13)
            for name, item in pins.items():
                self.assertEqual(list(item.values()), [profile['generators'][name]])
                self.assertIn('.eu' + identity['build'] + '.json', next(iter(item.values())))
        self.assertEqual(json.dumps(self.config), original)

    def test_exact_operations_and_determinism(self):
        for name, count in [('carousel_bridge', 24), ('crew_tooltip_bridge', 3)]:
            patch = data.read_json(ROOT / self.paths[name])
            ops = patch['operations']
            self.assertEqual(len(ops), count)
            raw = '\n'.join(op['find'] for op in ops).encode()
            expected = '\n'.join(op['replace'] for op in ops).encode()
            patch.update(source_sha256=digest(raw), output_sha256=digest(expected))
            for _ in range(2):
                self.assertEqual(data.apply_patch_set(raw, patch), expected)
            for op in ops:
                self.assertEqual(op['count'], 1)
                for bad in (raw.replace(op['find'].encode(), b''), raw + op['find'].encode()):
                    with self.assertRaisesRegex(ValueError, 'occurrence'):
                        data.apply_patch_set(bad, dict(patch, source_sha256=digest(bad)))
            ops[0]['count'] = 2
            with self.assertRaisesRegex(ValueError, 'occurrence'):
                data.apply_patch_set(raw, patch)

    def test_reviewed_bindings_and_rejected_drift(self):
        self.fixtures()
        path = self.paths['carousel_bridge']
        patch = data.read_json(ROOT / path)
        old = data.read_json(ROOT / self.paths['carousel_bridge'].replace('1018', '1011'))
        changes = {2: 'ba(', 4: 'cs.primitive', 8: 'Es(', 9: 'Gt(', 15: '(mt,', 20: 'Wt(', 23: 'Ys()'}
        self.assertEqual([i for i, (a, b) in enumerate(zip(old['operations'], patch['operations']), 1)
                          if a['find'] != b['find']], list(changes))
        for i, symbol in changes.items():
            for field in ('find', 'replace'):
                self.assertIn(symbol, patch['operations'][i - 1][field])
        for name, number, expected, wrong in [('carousel_bridge', 4, 'cs.primitive', 'ls.primitive'),
                                             ('crew_tooltip_bridge', 2, 'l(f())', 't(x())')]:
            path = self.paths[name]
            file = self.root / path
            previous = file.read_bytes()
            self.assertIn(expected.encode(), previous)
            file.write_bytes(previous.replace(expected.encode(), wrong.encode()))
            with self.assertRaisesRegex(ValueError, 'manifest hash'):
                self.select()
            file.write_bytes(previous)

    def test_missing_and_changed_gameface_chunks(self):
        from unittest.mock import patch
        specs = self.config['generators']
        with self.assertRaisesRegex(ValueError, 'Incomplete Gameface'):
            data.verify_gameface_chunks({}, specs)
        with patch.object(data, 'read_gameface_resource', return_value=b'different exports'):
            with self.assertRaisesRegex(ValueError, 'import changed'):
                data.verify_gameface_chunks(self.profile, specs, self.root)

    def test_wrong_gameface_identity_and_missing_contract(self):
        self.fixtures()
        for name in ['battleinfo_native', 'crew_tooltip_bridge', 'carousel_bridge']:
            path = self.paths[name]
            self.store(path, data.read_json(ROOT / path.replace('1018', '1011')))
            with self.assertRaisesRegex(ValueError, 'Gameface patch target mismatch'):
                self.select()
            self.store(path, data.read_json(ROOT / path))
        del self.paths['carousel_bridge']
        with self.assertRaisesRegex(ValueError, 'Incomplete production resource pins'):
            self.select()

    def test_development_marker_is_generated_for_every_dev_build(self):
        from build_tools import publication_state
        release = data.read_json(ROOT / 'build_data/release.json')
        key = 'res/scripts/client/driftkings/__init__.pyc'
        for name in ('eu1011', 'eu1018', 'eu1011'):
            restricted = compiler.development_package(data.target_spec(self.config, name), 'dev')
            result = compiler.python_overrides(ROOT, self.config, release, release['version'], [], restricted)
            self.assertIn('DEVELOPMENT_ONLY = True', result[key])
            self.assertIn(repr(release['version']), result[key])
            report = dict(mode='release', status='success', profile='production', realm='EU',
                          development_only=restricted)
            self.assertFalse(publication_state.eligible_for_signing(report))

    def test_independent_release_requires_current_evidence_and_restores_production_updater(self):
        from build_tools.promote_release import require_target_identity
        target = data.target_spec(self.config, 'eu1018')
        self.assertFalse(target['development_only'])
        for mode in ('dev', 'debug', 'release'):
            restricted = compiler.development_package(target, mode)
            self.assertEqual(restricted, mode != 'release')
            release = data.read_json(ROOT / 'build_data/release.json')
            runtime = compiler.python_overrides(ROOT, self.config, release, release['version'], [], restricted)
            self.assertEqual('DEVELOPMENT_ONLY' in runtime['res/scripts/client/driftkings/__init__.pyc'], restricted)
        self.assertTrue(compiler.development_package(dict(target, development_only=True), 'release'))
        self.fixtures()
        pins = compiler.resource_pins(dict(generators=self.select()), '1018')
        report = dict(source_client=self.identity, realm='EU', target='eu1018', mode='release',
                      gameVersion='2.4.2.2', overrides='2683553', reference_snapshot='2.4.2.5556',
                      runtime_realms=['ASIA', 'CN', 'EU', 'NA'], evidence_realms=['EU'],
                      version='0.1.12', development_only=False, resource_pins=pins)
        require_target_identity(report, 'eu1018')
        self.assertEqual(data.production_realms(ROOT, self.config, report, '2.4.2.2'), report['runtime_realms'])
        historical = dict(report, version='0.1.11', runtime_realms=['EU'])
        del historical['evidence_realms']
        self.assertEqual(data.production_realms(ROOT, self.config, historical), ['EU'])
        with self.assertRaises(ValueError):
            data.production_realms(ROOT, self.config, dict(historical, version='0.1.12'))
        for change in (dict(evidence_realms=['EU', 'NA']), dict(runtime_realms=['EU']),
                       dict(runtime_realms=report['runtime_realms'] + ['CT'])):
            with self.assertRaises(ValueError):
                require_target_identity(dict(report, **change), 'eu1018')
        with self.assertRaises(ValueError):
            data.distribution_realms(self.config, dict(self.profile, incompatible_resources={'CN': ['battle_flash']}))
        for field in ('mode', 'development_only', 'target', 'reference_snapshot', 'overrides',
                      'gameVersion', 'resource_pins'):
            incomplete = dict(report)
            del incomplete[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                require_target_identity(incomplete, 'eu1018')
        for change in (dict(mode='dev'), dict(development_only=True), dict(overrides='0'),
                       dict(resource_pins=dict(pins, battle_flash={'library_manifest': 'legacy.json'}))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                require_target_identity(dict(report, **change), 'eu1018')
        with self.assertRaisesRegex(ValueError, 'realm evidence'):
            data.production_realms(ROOT, self.config, dict(report, runtime_realms=['EU', 'ASIA']))

    def test_inventory_includes_battleinfo_tool_and_omits_local_settings(self):
        tool = 'build_tools/native_battleinfo_patch.cjs'
        for path in (tool, 'build_data/toolchain.local.json', 'build_data/signing.local.json'):
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'fixture')
        plan = dict(python=[], assets=[], defaults=[], dependencies=[])
        self.assertEqual(compiler.source_inventory(self.root, plan), {tool: digest(b'fixture')})

    def test_locale_allowlist(self):
        locales = data.read_json(ROOT / 'build_data/locales.json')
        self.assertTrue(data.locale_coverage(locales, '2.4.2.1'))
        self.assertTrue(data.locale_coverage(locales, '2.4.2.2'))
        self.assertFalse(data.locale_coverage(locales, '2.4.2'))
        self.assertFalse(data.locale_coverage(locales, '2.4.2.3'))
        locales.pop('compatible_game_versions')
        self.assertFalse(data.locale_coverage(locales, '2.4.2.2'))

    def test_partial_profile_is_inspectable_only_for_matching_sd_client(self):
        self.partial_profile()
        self.fixtures()
        reference = self.root / 'reference'
        reference.mkdir()
        (reference / '.version_name').write_text('2.4.2.5556')
        version = ('<root><version>v.2.4.2.2 #1018</version><meta><realm>EU</realm><client>2683203</client>'
                   '<overrides>2683553</overrides></meta></root>')
        (self.root / 'version.xml').write_text(version)
        for path in self.profile['reference_sha256']:
            file = reference / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(version if path == 'sources/version.xml' else 'fixture')
            self.profile['reference_sha256'][path] = digest(file.read_bytes())
        self.profile['realm_evidence'] = {'EU': 'fixture.md'}
        (self.root / 'fixture.md').write_text('Fixture')
        self.config['reference']['production_profiles']['eu1018'] = self.profile
        tools = dict(game_root=self.root, reference_root=reference)
        app = self.root / 'app_type.xml'
        app.write_text('<protocol><app_type>hd</app_type></protocol>')
        with self.assertRaisesRegex(ValueError, 'Client type mismatch'):
            compiler.resolve_target(self.root, self.config, tools, 'eu1018', 'dev', plan=True)
        app.write_text('<protocol><app_type>sd</app_type></protocol>')
        target = compiler.resolve_target(self.root, self.config, tools, 'eu1018', 'dev', plan=True)
        self.assertEqual(len(target['blockers']), 3)
        for name, mode in [('eu1018', 'dev'), (None, 'debug'), ('eu1018', 'release')]:
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'not verified|cannot be used in release'):
                compiler.resolve_target(self.root, self.config, tools, name, mode)

    def test_reviewed_python_and_client_identity(self):
        root = self.root / 'sources'
        root.mkdir()
        (self.root / '.version_name').write_text('2.4.2.5556')
        version = ('<root><version>v.2.4.2.2 #1018</version><meta><realm>EU</realm><client>2683203</client>'
                   '<overrides>2683553</overrides></meta></root>')
        xml = root / 'version.xml'
        xml.write_bytes(version.encode())
        self.assertEqual(data.source_client(root, self.config), self.identity)
        python = self.profile['reference_python_lf']
        self.assertEqual(len(python), 8)
        for path in self.profile['reference_sha256']:
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            if file != xml:
                file.write_bytes(b'fixture\r\n')
            self.profile['reference_sha256'][path] = digest(b'fixture\n' if path in python else file.read_bytes())
        tools = dict(reference_root=self.root)
        results = compiler.check_production_reference(self.config, tools, self.identity, self.profile)
        self.assertEqual({p for p, r in results.items() if 'canonical_sha256' in r}, set(python))
        (self.root / python[0]).write_bytes(b'fixture\r')
        with self.assertRaisesRegex(ValueError, 'Bare CR'):
            compiler.check_production_reference(self.config, tools, self.identity, self.profile)
        xml.write_text(version.replace('2683553', '2683554'))
        with self.assertRaisesRegex(ValueError, 'Overrides mismatch'):
            data.source_client(root, self.config)
