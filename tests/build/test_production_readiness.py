"""Fail closed on source identity and keep research out of distributions."""
import tempfile
import unittest
from pathlib import Path

from build_tools.validate_build_data import (ROOT, build_plan, production_profile, production_realms,
                                             read_json, resolved_production_profile, source_client)


class ProductionReadinessTests(unittest.TestCase):
    def setUp(self):
        self.config = read_json(ROOT / 'build_data/build_config.json')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def identify(self, realm, version, revision):
        (self.root / 'version.xml').write_text(
            '<root><version>%s</version><meta><client>%s</client><realm>%s</realm></meta></root>'
            % (version, revision, realm))
        return source_client(self.root, self.config)

    def test_identity_distinguishes_client_builds_and_revisions(self):
        for realm, build in [('NA', '1012'), ('EU', '1011'), ('ASIA', '1014'), ('CN', '1013')]:
            identity = self.identify(realm, 'v.2.4.2.1 #' + build, '2672068')
            self.assertEqual(identity, dict(realm=realm, build=build, revision='2672068'))
            with self.assertRaisesRegex(ValueError, 'version/build/revision mismatch'):
                self.identify(realm, 'v.2.4.2.1 #' + build, '2660091')
        # The outdated EU client (2.4.1.1 #993) is refused by its version, not by a missing pin.
        with self.assertRaisesRegex(ValueError, 'version/build/revision mismatch for EU'):
            self.identify('EU', 'v.2.4.1.1 #993', '2653317')
        # The superseded EU 1000 build of the NA999 era is no longer a production identity.
        with self.assertRaisesRegex(ValueError, 'version/build/revision mismatch for EU'):
            self.identify('EU', 'v.2.4.2.0 #1000', '2664941')

    def test_ct_can_be_identified_but_cannot_be_a_production_source(self):
        identity = self.identify('CT', 'v.2.4.2.0 Common Test #996', '2660091')
        with self.assertRaisesRegex(ValueError, 'pinned production client'):
            production_profile(self.root, self.config, identity)

    def test_unreviewed_profile_is_blocked_and_realms_use_profile_evidence(self):
        identity = self.identify('ASIA', 'v.2.4.2.1 #1014', '2672068')
        self.config['reference']['production_profiles'].pop('ASIA')
        with self.assertRaisesRegex(ValueError, 'Production resources are not verified'):
            production_profile(self.root, self.config, identity)
        (self.root / 'fixture.md').write_text('Test evidence')
        self.config['reference']['production_profiles']['ASIA'] = {
            'realm_evidence': {'ASIA': 'fixture.md', 'NA': 'fixture.md'}}
        report = dict(realm='ASIA', source_client=identity, runtime_realms=['ASIA', 'NA'])
        self.assertEqual(production_realms(self.root, self.config, report), ['ASIA', 'NA'])
        report['runtime_realms'].append('CN')
        with self.assertRaisesRegex(ValueError, 'realm evidence mismatch'):
            production_realms(self.root, self.config, report)

    def test_eu_uses_its_reviewed_pins_and_requires_evidence(self):
        identity = self.identify('EU', 'v.2.4.2.1 #1011', '2672068')
        self.assertEqual(identity, dict(realm='EU', build='1011', revision='2672068'))
        profile = production_profile(ROOT, self.config, identity)
        self.assertEqual(profile['pinned_identity']['realm'], 'EU')
        self.assertEqual(profile['pinned_identity']['build'], '1011')
        self.assertEqual(profile['reference_sha256']['sources/version.xml'],
                         'd46277e5b4ccde21d6c3e58196e133e478262bb7c00b624109fe48a591ea6003')
        self.assertEqual(set(profile['realm_evidence']), {'EU', 'NA', 'ASIA', 'CN'})
        profile['realm_evidence'].pop('EU')
        self.assertIn('EU', self.config['reference']['production_profiles']['EU']['realm_evidence'])
        self.config['reference']['production_profiles']['EU']['realm_evidence'].pop('EU')
        with self.assertRaisesRegex(ValueError, 'Owner realm evidence is missing for EU #1011'):
            production_profile(ROOT, self.config, identity)
        with self.assertRaisesRegex(ValueError, 'version/build/revision mismatch'):
            self.identify('EU', 'v.2.4.2.0 #1007', '2671446')

    def test_na_asia_and_cn_are_aliases_of_the_eu_profile(self):
        expected = {
            'NA': 'f931be55fe54d1472267b378408b36222ba12c58d32e36cd40757f614e8ebb66',
            'ASIA': '859767a6f5c207e0586a9f0fb6cc79ae5f84c7e246b273b15caace8fe88b0348',
            'CN': '29e3f26df689ba0094778a0af88b02f09a3dce118c681c3fee51d3ef016638b9',
        }
        builds = {'NA': '1012', 'ASIA': '1014', 'CN': '1013'}
        for realm, version_hash in expected.items():
            identity = self.identify(realm, 'v.2.4.2.1 #' + builds[realm], '2672068')
            profile = production_profile(ROOT, self.config, identity)
            self.assertEqual(profile['reference_sha256']['sources/version.xml'], version_hash)
            self.assertEqual(profile['pinned_identity']['realm'], 'EU')
            self.assertEqual(set(profile['realm_evidence']), {'EU', 'NA', 'ASIA', 'CN'})
        cn = production_profile(ROOT, self.config, self.identify('CN', 'v.2.4.2.1 #1013', '2672068'))
        self.assertEqual(cn['reference_sha256']['sources/paths.xml'],
                         '27aaeb6db63ab1c2725a19822c009ad76650ce4ecb056cfefa021a5b5c1f2ec8')

    def test_alias_is_resolved_only_against_a_reviewed_profile(self):
        profiles = self.config['reference']['production_profiles']
        profiles['NA'] = profiles['EU']
        profiles['EU'] = {'alias_of': 'ASIA'}
        with self.assertRaisesRegex(ValueError, 'not a reviewed profile'):
            resolved_production_profile(self.config, 'EU', '1011')
        profiles['EU'] = {'alias_of': 'NA', 'generators': {}}
        with self.assertRaisesRegex(ValueError, 'unsupported fields'):
            resolved_production_profile(self.config, 'EU', '1011')
        profiles['EU'] = {'alias_of': 'NA', 'reference_sha256_overrides': {'sources/res/other.py': 'x' * 64}}
        with self.assertRaisesRegex(ValueError, 'unknown reference file'):
            resolved_production_profile(self.config, 'EU', '1011')

    def test_russian_realms_are_never_supported(self):
        for realm in ('RU', 'PT_RU', 'LESTA'):
            self.assertNotIn(realm, self.config['game']['supported_realms'])
            self.assertNotIn(realm, self.config['reference']['production_clients'])
            self.assertIsNone(resolved_production_profile(self.config, realm))

    def test_plan_excludes_research_sources_and_packages_the_optional_fog_helper(self):
        plan = build_plan(ROOT)
        targets = {file['target'].lower() for group in ('python', 'assets')
                   for file in plan[group]}
        self.assertTrue(any(target.endswith('/gameface/lobby/main.pyc') for target in targets))
        for target in targets:
            self.assertNotIn('clock_diagnostics.pyc', target)
        # Remove Fog is an optional, default-OFF feature: its controller and helper are packaged, never enabled.
        self.assertTrue(any(target.endswith('/core/fog_package.pyc') for target in targets))
        self.assertTrue(any(target.endswith('/gui/driftkings/fog/driftkings.fogpackage.exe') for target in targets))
