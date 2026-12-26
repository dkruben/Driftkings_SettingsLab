"""Client and target preflight using isolated fixtures and read-only plans."""
import contextlib
import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import compiler, validate_build_data as data
from build_tools.compiler import CT_REFERENCE_FILES, check_client
from build_tools.validate_build_data import apply_patch_set


class ClientPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.game, self.source = self.root / 'game', self.root / 'source'
        self.game.mkdir()
        self.source.mkdir()
        self.config = json.loads((ROOT / 'build_data/build_config.json').read_text())
        self.tools = dict(game_root=str(self.game), reference_root=str(self.source))
        self.version(996, '2660091')
        for directory in ('sources', 'sources_as', 'sources_gameface', '__stubs'):
            (self.source / directory).mkdir()
        self.manifest = dict(schema=1, realm='CT', consistent=True, version_name='2.4.2.0 Common Test',
                             game_version=dict(raw='v.2.4.2.0 Common Test #996', number='2.4.2.0', suffix='Common Test',
                                               build=996, client_revision='2660091', realm='CT'),
                             entries={})
        for relative in CT_REFERENCE_FILES:
            target = self.source / 'sources/res/scripts/client' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'# fixture contract\n')
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            self.manifest['entries']['res/scripts/client/' + relative[:-3] + '.pyc'] = dict(
                sha256=digest, decompiled=dict(status='success', input_sha256=digest,
                                              output=target.relative_to(self.source).as_posix(), sha256=digest))
        (self.source / '.version_name').write_text('2.4.2.0 Common Test #996')
        self.save()

    def version(self, build, revision, realm='CT'):
        (self.game / 'version.xml').write_text(
            '<root><version>v.2.4.2.0 Common Test #%s</version><meta><realm>%s</realm>'
            '<client>%s</client></meta></root>' % (build, realm, revision))

    def save(self):
        (self.source / 'manifest.json').write_text(json.dumps(self.manifest))

    def check(self):
        return check_client(ROOT, self.config, self.tools)

    def test_accepts_996_and_ignores_historical_reports(self):
        (self.source / 'README.md').write_text('Common Test #995')
        (self.source / 'report.json').write_text('{"game_version":{"build":995}}')
        self.assertEqual(self.check(), 'CT')

    def test_modern_995_identity_still_accepted(self):
        self.version(995, '2655094')
        self.manifest['game_version'].update(raw='v.2.4.2.0 Common Test #995', build=995, client_revision='2655094')
        self.save()
        (self.source / '.version_name').write_text('2.4.2.0 Common Test #995')
        self.assertEqual(self.check(), 'CT')

    def test_configured_source_label_accepted_for_996_without_manifest(self):
        (self.source / 'manifest.json').unlink()
        (self.source / '.version_name').write_text('2.4.2.5518')
        self.assertEqual(self.check(), 'CT')

    def test_configured_source_label_rejected_for_other_builds(self):
        (self.source / 'manifest.json').unlink()
        (self.source / '.version_name').write_text('2.4.2.5518')
        self.version(995, '2655094')
        with self.assertRaisesRegex(ValueError, 'bound to CT #996'):
            self.check()

    def test_old_5516_label_no_longer_accepted(self):
        (self.source / 'manifest.json').unlink()
        (self.source / '.version_name').write_text('2.4.2.5516')
        with self.assertRaises(ValueError):
            self.check()

    def test_configured_label_does_not_hide_a_contradictory_manifest(self):
        (self.source / '.version_name').write_text('2.4.2.5518')
        self.manifest['game_version']['client_revision'] = 'wrong'
        self.save()
        with self.assertRaisesRegex(ValueError, 'contradicts'):
            self.check()

    def test_wrong_installed_build_revision_version_or_realm_rejected(self):
        for build, revision, realm in [(997, '2660091', 'CT'), (996, 'wrong', 'CT'),
                                       (996, '2660091', 'EU')]:
            with self.subTest(build=build, revision=revision, realm=realm):
                self.version(build, revision, realm)
                with self.assertRaises(ValueError):
                    self.check()
        self.version(996, '2660091')
        path = self.game / 'version.xml'
        path.write_text(path.read_text().replace('2.4.2.0', '2.4.3.0'))
        with self.assertRaises(ValueError):
            self.check()

    def test_wrong_unknown_or_legacy_reference_cannot_claim_996(self):
        for name in ('2.4.2.0 Common Test #995', '2.4.2', '2.4.2.5516',
                     '2.4.2.0 Common Test #997'):
            with self.subTest(name=name):
                (self.source / '.version_name').write_text(name)
                with self.assertRaises(ValueError):
                    self.check()

    def test_conflicting_identity_metadata_rejected(self):
        mutations = [('realm', 'EU'), ('build', 995), ('client_revision', '2655094'),
                     ('number', '2.4.3.0'), ('suffix', 'Production'), ('build', True),
                     ('raw', 'v.2.4.2.0 Common Test #995')]
        original = copy.deepcopy(self.manifest)
        for key, value in mutations:
            with self.subTest(key=key):
                self.manifest = copy.deepcopy(original)
                self.manifest['game_version'][key] = value
                self.save()
                with self.assertRaises(ValueError):
                    self.check()
        self.manifest = copy.deepcopy(original)
        self.manifest['consistent'] = False
        self.save()
        with self.assertRaises(ValueError):
            self.check()

    def test_incomplete_root_or_manifest_rejected(self):
        manifest = self.source / 'manifest.json'
        raw = manifest.read_bytes()
        manifest.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.check()
        manifest.write_bytes(raw)
        (self.source / 'sources_as').rmdir()
        with self.assertRaises(ValueError):
            self.check()
        self.version(995, '2655094')
        manifest.unlink()
        (self.source / '.version_name').write_text('2.4.2.5516')
        (self.source / 'sources/res/scripts/client' / CT_REFERENCE_FILES[0]).unlink()
        with self.assertRaises(ValueError):
            self.check()

    def test_tampered_missing_or_wrong_provenance_file_rejected(self):
        relative = CT_REFERENCE_FILES[0]
        target = self.source / 'sources/res/scripts/client' / relative
        raw = target.read_bytes()
        target.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.check()
        target.unlink()
        with self.assertRaises(ValueError):
            self.check()
        target.write_bytes(raw)
        key = 'res/scripts/client/' + relative[:-3] + '.pyc'
        self.manifest['entries'][key]['decompiled']['input_sha256'] = 'wrong'
        self.save()
        with self.assertRaises(ValueError):
            self.check()

    def test_independent_resource_hash_guard_still_rejects_wrong_bundle(self):
        self.assertEqual(self.check(), 'CT')
        patch = dict(source_sha256='0' * 64, output_sha256='0' * 64, operations=[])
        with self.assertRaisesRegex(ValueError, 'bundle hash'):
            apply_patch_set(b'wrong bundle', patch)


    def test_explicit_target_selection_and_legacy_inference(self):
        with patch.object(compiler, 'source_client', wraps=compiler.source_client) as identify:
            target = compiler.resolve_target(ROOT, self.config, self.tools, 'ct996', 'dev')
            identify.assert_called_once_with(str(self.game), self.config)
        self.assertEqual(target['name'], 'ct996')
        self.assertEqual(target['identity']['build'], '996')
        self.assertIsNone(target['profile'])
        self.assertEqual(compiler.resolve_target(ROOT, self.config, self.tools, None, 'debug')['name'], 'ct996')

    def test_wrong_unknown_or_release_ct_target_is_rejected(self):
        from build_tools.compiler import resolve_target

        for name, mode, error in (
                ('unknown', 'dev', 'Unknown build target'),
                (None, 'dev', 'requires --target'),
                ('ct995', 'dev', 'does not match target'),
                ('ct996', 'release', 'cannot be used in release'),
                (None, 'release', 'cannot be used in release')):
            with self.subTest(name=name, mode=mode), self.assertRaisesRegex(ValueError, error):
                resolve_target(ROOT, self.config, self.tools, name, mode)

    def test_target_table_must_match_pinned_client_builds(self):
        from build_tools.compiler import validate_targets

        validate_targets(self.config)
        drifted = json.loads(json.dumps(self.config))
        drifted['targets']['na1012']['build'] = '998'
        with self.assertRaisesRegex(ValueError, 'does not match the pinned NA client build'):
            validate_targets(drifted)


class ProductionReferenceTests(unittest.TestCase):
    def setUp(self):
        from build_tools.validate_build_data import production_profile

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name)
        self.config = json.loads((ROOT / 'build_data/build_config.json').read_text())
        self.identity = dict(realm='EU', build='1011', revision='2672068')
        self.profile = production_profile(ROOT, self.config, self.identity)
        self.python_path = self.profile['reference_python_lf'][0]
        for relative in self.profile['reference_sha256']:
            target = self.source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            raw = b'\xef\xbb\xbf# exact reference\nVALUE = 1\n'
            if relative == 'sources/version.xml':
                raw = (b'<root><version>v.2.4.2.1 #1011</version><meta><realm>EU</realm>'
                       b'<client>2672068</client></meta></root>\n')
            elif relative == 'sources/paths.xml':
                raw = b'<paths/>\n'
            target.write_bytes(raw)
            self.profile['reference_sha256'][relative] = hashlib.sha256(raw).hexdigest()
        (self.source / '.version_name').write_text('2.4.2.5544')

    def verify(self):
        from build_tools.compiler import check_production_reference

        return check_production_reference(
            self.config, {'reference_root': str(self.source)}, self.identity, self.profile)

    def test_reviewed_lf_and_crlf_compare_equal_with_distinct_raw_provenance(self):
        path = self.source / self.python_path
        lf = self.verify()[self.python_path]
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        crlf = self.verify()[self.python_path]
        self.assertEqual(crlf['canonical_sha256'], lf['canonical_sha256'])
        self.assertNotEqual(crlf['raw_sha256'], lf['raw_sha256'])
        self.assertEqual(crlf['raw_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_substantive_change_and_bare_cr_are_rejected(self):
        path = self.source / self.python_path
        original = path.read_bytes()
        for changed, message in (
                (original.replace(b'VALUE = 1', b'VALUE = 2'), 'source hash mismatch'),
                (original.replace(b'\n', b'\r'), 'Bare CR'),
                (original.removeprefix(b'\xef\xbb\xbf'), 'source hash mismatch'),
                (original.rstrip(b'\n'), 'source hash mismatch')):
            with self.subTest(message=message):
                path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, message):
                    self.verify()

    def test_xml_and_unlisted_python_still_use_raw_hashes(self):
        relative = 'sources/paths.xml'
        path = self.source / relative
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b'\n', b'\r\n'))
        with self.assertRaisesRegex(ValueError, 'source hash mismatch'):
            self.verify()
        self.profile['reference_python_lf'].append(relative)
        with self.assertRaisesRegex(ValueError, 'limited to reviewed Python'):
            self.verify()
        self.profile['reference_python_lf'] = []
        path.write_bytes(raw)
        path = self.source / self.python_path
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        with self.assertRaisesRegex(ValueError, 'source hash mismatch'):
            self.verify()

    def test_production_swc_pin_still_requires_exact_binary_bytes(self):
        from build_tools.compiler import production_generators

        binary = self.source / 'test.swc'
        raw = b'PK\x00\x01\r\n'
        binary.write_bytes(raw)
        (self.source / 'flash.json').write_text(json.dumps(dict(
            game_version='2.4.2.1', source_version='2.4.2.5544',
            libraries=[dict(name='test.swc', sha256=hashlib.sha256(raw).hexdigest())])))
        self.config['generators'] = {'flash': {'kind': 'flash'}}
        self.profile['generators'] = {'flash': 'flash.json'}
        production_generators(self.source, self.config, self.profile, self.identity)
        binary.write_bytes(raw.replace(b'\r\n', b'\n'))
        with self.assertRaisesRegex(ValueError, 'Flash library hash mismatch'):
            production_generators(self.source, self.config, self.profile, self.identity)


class MultiTargetTests(unittest.TestCase):
    """Only synthetic clients and a temporary reference tree. No compiler workers."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.game = self.root / 'game'
        self.reference = self.root / 'reference'
        self.tools = dict(game_root=str(self.game), reference_root=str(self.reference))
        self.config = json.loads((ROOT / 'build_data/build_config.json').read_text())
        self.install('eu1018')

    def install(self, name):
        target = data.target_spec(self.config, name)
        for folder in (self.game, self.reference / 'sources'):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'version.xml').write_text(
                '<root><version>v.{game_version} #{build}</version><meta><realm>{realm}</realm>'
                '<client>{revision}</client><overrides>{overrides}</overrides></meta></root>'.format(**target))
        (self.reference / '.version_name').write_text(target['snapshot'])

    def test_alternating_clients_and_distribution_versions(self):
        saved = copy.deepcopy(self.config)
        for name, game, build, revision, snapshot in (
                ('eu1011', '2.4.2.1', '1011', '2672068', '2.4.2.5544'),
                ('eu1018', '2.4.2.2', '1018', '2683203', '2.4.2.5556'),
                ('eu1011', '2.4.2.1', '1011', '2672068', '2.4.2.5544')):
            self.install(name)
            client = data.source_client(self.game, self.config)
            self.assertEqual(client, dict(realm='EU', build=build, revision=revision))
            target = data.production_target(self.config, client)
            self.assertEqual((target['name'], target['game_version'], target['snapshot']), (name, game, snapshot))
            self.assertEqual(compiler.distribution_root(target['game_version']), 'mods/' + game + '/')
        self.assertEqual(self.config, saved)

    def test_region_alone_is_ambiguous(self):
        with self.assertRaisesRegex(ValueError, 'Ambiguous target'):
            data.resolved_production_profile(self.config, 'EU')
        self.assertEqual(data.resolved_production_profile(self.config, 'EU', '1018')['pinned_identity']['build'],
                         '1018')
        self.assertIsNotNone(data.resolved_production_profile(self.config, 'EU', '1011'))

    def test_unknown_wrong_and_incomplete_targets(self):
        with self.assertRaisesRegex(ValueError, 'Unknown build target'):
            data.target_spec(self.config, 'eu9999')
        with self.assertRaisesRegex(ValueError, 'does not match target'):
            compiler.resolve_target(ROOT, self.config, self.tools, 'eu1011', 'dev')
        for change in ({'revision': ''}, {'build': '1011'}, {'game_version': '2.4'}, {'development_only': 0}):
            broken = copy.deepcopy(self.config)
            broken['targets']['eu1018'].update(change)
            with self.assertRaises(ValueError):
                compiler.validate_targets(broken)
        del self.config['targets']['eu1018']['snapshot']
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            compiler.validate_targets(self.config)

    def test_installed_version_revision_and_overrides_must_match(self):
        file = self.game / 'version.xml'
        original = file.read_text()
        for value in ('2.4.2.2', '2683203', '2683553'):
            file.write_text(original.replace(value, '9999'))
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                data.source_client(self.game, self.config)
        file.write_text(original)
        (self.game / 'game_info.xml').write_text('<x><version_name>2.4.2.5544</version_name></x>')
        with self.assertRaisesRegex(ValueError, 'WGC snapshot mismatch'):
            data.source_client(self.game, self.config)

    def test_wrong_reference_rejected_even_in_pending_plan(self):
        del self.config['reference']['production_profiles']['eu1018']
        (self.reference / '.version_name').write_text('2.4.2.5544')
        with self.assertRaisesRegex(ValueError, 'reference snapshot mismatch'):
            compiler.resolve_target(ROOT, self.config, self.tools, 'eu1018', 'dev', plan=True)
        self.install('eu1018')
        file = self.reference / 'sources/version.xml'
        file.write_text(file.read_text().replace('2683203', '2672068'))
        with self.assertRaisesRegex(ValueError, 'revision mismatch'):
            compiler.resolve_target(ROOT, self.config, self.tools, 'eu1018', 'dev', plan=True)

    def test_pending_plan_never_uses_legacy_generators_or_builds(self):
        args = compiler.argument_parser().parse_args(['--mode', 'dev', '--target', 'eu1018', '--plan'])
        del self.config['reference']['production_profiles']['eu1018']

        def read(path):
            return self.config if path.name == 'build_config.json' else data.read_json(path)

        with (patch.object(compiler, 'discover', return_value=self.tools),
              patch.object(compiler, 'read_json', side_effect=read),
              patch.object(compiler, 'run_worker') as worker,
              patch.object(compiler, 'IsolatedOutput') as output,
              patch.object(compiler, 'build_plan') as full_plan,
              contextlib.redirect_stdout(io.StringIO()) as log):
            with self.assertRaisesRegex(ValueError, 'Plan blocked for eu1018'):
                compiler.build(args)
            preview = json.loads(log.getvalue())
            self.assertEqual(preview['version'], data.read_json(ROOT / 'build_data/release.json')['version'])
            self.assertEqual(preview['gameVersion'], '2.4.2.2')
            self.assertEqual(preview['distribution_root'], 'mods/2.4.2.2/')
            self.assertEqual(preview['profile_key'], 'eu1018')
            self.assertEqual(preview['pins'], {})
            self.assertFalse(preview['buildable'])
            self.assertIn('Gameface patch manifests', preview['blockers'])
            args.plan = False
            with self.assertRaisesRegex(ValueError, 'Production resources are not verified'):
                compiler.build(args)
            worker.assert_not_called()
            output.assert_not_called()
            full_plan.assert_not_called()

    def test_release_and_implicit_debug_cannot_bypass_pending_profile(self):
        del self.config['reference']['production_profiles']['eu1018']
        restricted = copy.deepcopy(self.config)
        restricted['targets']['eu1018']['development_only'] = True
        for name in ('eu1018', None):
            with self.assertRaisesRegex(ValueError, 'cannot be used in release'):
                compiler.resolve_target(ROOT, restricted, self.tools, name, 'release')
            with self.assertRaisesRegex(ValueError, 'not verified'):
                compiler.resolve_target(ROOT, self.config, self.tools, name, 'release')
        with self.assertRaisesRegex(ValueError, 'not verified'):
            compiler.resolve_target(ROOT, self.config, self.tools, None, 'debug')

    def test_alias_or_copied_profile_is_not_evidence(self):
        profiles = self.config['reference']['production_profiles']
        profiles['eu1018'] = {'alias_of': 'EU'}
        with self.assertRaisesRegex(ValueError, 'independent production profile'):
            compiler.validate_targets(self.config)
        profiles['eu1018'] = copy.deepcopy(profiles['EU'])
        with self.assertRaisesRegex(ValueError, 'profile identity mismatch'):
            compiler.resolve_target(ROOT, self.config, self.tools, 'eu1018', 'dev', plan=True)

    def test_reject_older_manifests_even_under_new_profile_key(self):
        identity = data.source_client(self.game, self.config)
        profile = data.resolved_production_profile(self.config, 'EU', '1011')
        profile['pinned_identity'] = dict(identity, snapshot='2.4.2.5556')
        for name, error in (('battle_flash', 'Flash library manifest'), ('carousel_bridge', 'Gameface patch'),
                            ('vehicle_markers_flash', 'vehicle markers lock')):
            with self.subTest(name=name):
                config = dict(self.config, generators={name: self.config['generators'][name]})
                pins = dict(profile, generators={name: profile['generators'][name]})
                with self.assertRaisesRegex(ValueError, error):
                    compiler.production_generators(ROOT, config, pins, identity)

    def test_missing_swc_and_no_shared_generator_mutation(self):
        self.install('eu1011')
        identity = data.source_client(self.game, self.config)
        profile = dict(pinned_identity=dict(identity, snapshot='2.4.2.5544'), generators={'one': 'flash.json'})
        config = dict(self.config, generators={'one': dict(kind='flash', library_manifest='legacy.json')})
        raw = b'synthetic fixture'
        lib = dict(name='fixture.swc', sha256=hashlib.sha256(raw).hexdigest())
        manifest = dict(identity, game_version='2.4.2.1', source_version='2.4.2.5544', libraries=[lib])
        (self.root / 'flash.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'Missing production Flash library'):
            compiler.production_generators(self.root, config, profile, identity)
        (self.root / lib['name']).write_bytes(raw)
        generators = compiler.production_generators(self.root, config, profile, identity)
        self.assertEqual(generators['one']['library_manifest'], 'flash.json')
        self.assertEqual(config['generators']['one']['library_manifest'], 'legacy.json')

    def test_historical_alias_and_release_binding(self):
        identity = dict(realm='ASIA', build='1014', revision='2672068')
        report = dict(source_client=identity, realm='ASIA', gameVersion='2.4.2.1', target='asia1014',
                      runtime_realms=['ASIA', 'CN', 'EU', 'NA'])
        self.assertEqual(data.production_realms(ROOT, self.config, report), report['runtime_realms'])
        for change in ({'target': 'eu1018'}, {'gameVersion': '2.4.2.2'}, {'reference_snapshot': '2.4.2.5556'}):
            with self.assertRaisesRegex(ValueError, 'target mismatch'):
                data.production_realms(ROOT, self.config, dict(report, **change))
        with self.assertRaisesRegex(ValueError, 'another client'):
            data.production_realms(ROOT, self.config, report, '2.4.2.2')

    def test_release_identity_rejects_version_drift_and_development_only_target(self):
        from build_tools.promote_release import require_target_identity

        report = dict(target='eu1011', gameVersion='2.4.2.1',
                      source_client=dict(realm='EU', build='1011', revision='2672068'))
        require_target_identity(report, 'eu1011')
        with self.assertRaisesRegex(ValueError, 'gameVersion'):
            require_target_identity(dict(report, gameVersion='2.4.2.2'), 'eu1011')
        with self.assertRaisesRegex(ValueError, 'Development-only'):
            require_target_identity(dict(development_only=True), 'eu1018')
        with self.assertRaisesRegex(ValueError, 'source identity'):
            require_target_identity({}, 'eu1018')

    def test_release_evidence_filters_targets_by_game_version(self):
        from build_tools import release

        self.assertEqual(release.validation_game(self.config, {'target': 'eu1011'}, None), '2.4.2.1')
        self.assertEqual(release.validation_game(self.config, {'target': 'eu1018'}, None), '2.4.2.2')
        restricted = copy.deepcopy(self.config)
        restricted['targets']['eu1018']['development_only'] = True
        with self.assertRaisesRegex(release.ReleaseError, 'Development-only'):
            release.validation_game(restricted, {'target': 'eu1018'}, None)
        with self.assertRaisesRegex(release.ReleaseError, 'gameVersion'):
            release.validation_game(self.config, {}, dict(target='eu1011', gameVersion='2.4.2.2'))
        with patch.object(release, '_blob', return_value=None):
            builds, _ = release._regions({'commit': 'fixture'}, '2.4.2.1', None)
            self.assertEqual(builds['EU'], '#1011')
            builds, _ = release._regions({'commit': 'fixture'}, '2.4.2.2', None)
            self.assertEqual(builds, {'EU': '#1018'})

    def test_distribution_uses_selected_version_without_writing_files(self):
        package = self.root / 'input.fixture'
        package.write_bytes(b'fixture')
        for name, version in (('eu1011', '2.4.2.1'), ('eu1018', '2.4.2.2')):
            target = data.target_spec(self.config, name)
            plan = dict(game_version=target['game_version'], defaults=[], dependencies=[])
            with patch.object(compiler, 'zip_entries') as writer:
                compiler.write_distribution(self.root, self.config, plan, self.root, package, '1.2.3', 'stable')
            archive, contents, _ = writer.call_args.args
            self.assertEqual(archive.name, 'Driftkings-1.2.3-WoT-%s.zip' % version)
            self.assertIn('mods/%s/driftkings.wotmod' % version, contents)
            self.assertIn(('World of Tanks ' + version).encode(), contents['INSTALL.txt'])
        self.assertFalse(list(self.root.rglob('*.wotmod')))

    def test_missing_contract_stays_blocked_even_if_legacy_files_exist(self):
        profiles = self.config['reference']['production_profiles']
        identity = data.source_client(self.game, self.config)
        profiles['eu1018'] = dict(pinned_identity=dict(identity, snapshot='2.4.2.5556'),
                                  realm_evidence={'EU': 'docs/AI_CONTEXT.md'})
        with self.assertRaisesRegex(ValueError, 'Incomplete production source contract'):
            compiler.resolve_target(ROOT, self.config, self.tools, 'eu1018', 'dev', plan=True)

    def test_complete_historical_profile_is_unaffected_by_pending_plan(self):
        del self.config['reference']['production_profiles']['eu1018']
        self.install('eu1011')
        profile = self.config['reference']['production_profiles']['EU']
        for relative in profile['reference_sha256']:
            path = self.reference / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.name != 'version.xml':
                path.write_bytes(b'fixture')
            profile['reference_sha256'][relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.config['generators'] = {'one': dict(kind='flash', library_manifest='legacy.json')}
        profile['generators'] = {'one': 'reviewed.json'}
        profile['realm_evidence'] = {'EU': 'evidence.md'}
        (self.root / 'evidence.md').write_text('Synthetic EU1011 evidence')
        (self.root / 'build_data').mkdir()
        (self.root / 'build_data/locales.json').write_text('{"game_version":"2.4.2.1"}')
        (self.root / 'library.fixture').write_bytes(b'fixture')
        library = dict(name='library.fixture', sha256=hashlib.sha256(b'fixture').hexdigest())
        (self.root / 'reviewed.json').write_text(json.dumps(dict(
            game_version='2.4.2.1', source_version='2.4.2.5544', libraries=[library])))
        saved = copy.deepcopy(self.config)

        def resolve(name):
            self.install(name)
            return compiler.resolve_target(self.root, self.config, self.tools, name, 'dev', plan=True)

        first = resolve('eu1011')
        self.assertEqual(first['blockers'], [])
        self.assertEqual(first['generators']['one']['library_manifest'], 'reviewed.json')
        pending = resolve('eu1018')
        self.assertTrue(pending['blockers'])
        self.assertIsNone(pending['profile'])
        self.assertNotIn('generators', pending)
        last = resolve('eu1011')
        self.assertEqual(first, last)
        self.assertIsNot(first['generators'], last['generators'])
        self.assertEqual(self.config, saved)
