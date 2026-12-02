"""Four native contracts, preserved calculations and isolated carousel transport."""
import ast
import json
import unittest
from pathlib import Path
from build_tools import generate_ui_catalog as catalog
from build_tools.validate_build_data import build_plan
from support.baselines import phase2_prior_build_config, baseline, changed_catalog_entries, json_hash, protected_file, text_hash

ROOT = catalog.ROOT
# Content baseline recorded from commit 501aec36 (native crew progression plugin).
BASE = baseline('native_crew')


class NativeCarouselCatalogTests(unittest.TestCase):
    def test_only_carousel_changes_and_four_resources_are_distinct(self):
        data = catalog.read_catalog()['GAMEFACE']
        self.assertEqual(changed_catalog_entries('native_crew', data),
                         ['DriftkingsFooterLauncher', 'DriftkingsProfileRatings', 'DriftkingsOwnHealth', 'DriftkingsAimingCountdown', 'DriftkingsFlightTime', 'DriftkingsPenetration', 'DriftkingsBattleEfficiency', 'DriftkingsTeamStrength', 'DriftkingsTargetInformation', 'DriftkingsMainGun', 'DriftkingsCrewDetails', 'driftkingsbattleEfficiency', 'DriftkingsCarouselStats', 'DriftkingsHangarHeaderOptions', 'DriftkingsMarksOnGunBattle', 'DriftkingsMarksOnGunTechTree', 'DriftkingsRatingPlayers'])
        native = [s for s in data.values() if s.get('transport') == 'native_user_missions']
        self.assertEqual(len(native), 4)
        self.assertEqual(len(set(s['resource'] for s in native)), 4)
        identities = [(s['plugin'].split('mono/')[1] if 'mono/' in s['plugin'] else '') or 'unknown' for s in native]
        self.assertEqual(len(set(identities)), 4)
        self.assertIn('driftkings/vehicle_carousel/carousel_plugin.js', identities)
        block = catalog.outputs()[catalog.BOOTSTRAP].split(catalog.START)[1].split(catalog.END)[0]
        for n, s in data.items():
            if s['owner'] is not None:
                self.assertEqual(n in block, s.get('transport', 'openwg') == 'openwg')
        self.assertEqual(sum(s['owner'] is not None and s.get('transport', 'openwg') == 'openwg' for s in data.values()), 0)
        # All nine battle HUD cards moved to the own battle window (transport 'own_window').
        plan = build_plan(ROOT)
        self.assertIn(catalog.asset_target(data['DriftkingsCarouselStats']['plugin']), {a['target'] for a in plan['assets']})
        self.assertEqual(plan['dependencies'], [])  # standalone: no external UI packages

    def test_protected_sources_and_calculations_are_preserved(self):
        paths = ['mod/res/scripts/client/driftkings/lobby/vehicle_carousel.py',
                 'build_data/patches/carousel_2.4.2_ct.json', 'build_data/patches/crew_tooltip_2.4.2_ct.json',
                 'mod/res/scripts/client/driftkings/gameface/lobby/crew_progression.py',
                 'mod/res/scripts/client/driftkings/gameface/lobby/crew_details.py',
                 'mod/res/scripts/client/driftkings/gameface/lobby/main.py',
                 'mod/res/scripts/client/driftkings/gameface/lobby/hangar_marks_of_excellence.py',
                 'mod/res/gui/gameface/mods/driftkings/mono/driftkings/crew_progression/crew_plugin.js',
                 'mod/res/gui/gameface/mods/driftkings/mono/driftkings/hangar_marks/marks_plugin.js',
                 'mod/res/gui/gameface/mods/driftkings/main/clock_plugin.js',
                 'mod/res/gui/gameface/mods/driftkings/launcher/launcher.js',
                 'mod/res/gui/gameface/mods/driftkings/vehicle_carousel/carousel.css',
                 'mod/res/gui/gameface/mods/driftkings/vehicle_carousel/model.html', 'build_data/build_config.json']
        for path in paths:
            if path == 'mod/res/scripts/client/driftkings/lobby/vehicle_carousel.py':
                fixture = json.loads((ROOT / 'tests/fixtures/native_baselines.json').read_text(encoding='utf-8'))
                revision = fixture['approved_revisions'][path]
                self.assertEqual(revision['baselines'], ['native_crew'])
                self.assertEqual(revision['historical_sha256'], BASE['files'][path])
                self.assertEqual(text_hash((ROOT / path).read_bytes()), revision['approved_sha256'])
                continue
            if path == 'build_data/build_config.json':
                current = json.loads((ROOT / path).read_text())
                self.assertEqual(current['generators'].pop('battleinfo_native')['kind'], 'native_battleinfo_patch')
                # New pinned document generators are validated separately; historical generators stay exact.
                for key in list(current['generators']):
                    if key.startswith('native_document_'):
                        current['generators'].pop(key)
                phase2_prior_build_config(current)
                self.assertEqual(json_hash(current), BASE['build_config'])
                continue
            self.assertIn(protected_file(BASE, path), ('historical', 'format_only'), path)
        path = 'mod/res/scripts/client/driftkings/gameface/lobby/vehicle_carousel.py'
        new = ast.parse((ROOT / path).read_text(encoding='utf-8'))
        functions = BASE['sources']['vehicle_carousel_functions']
        for name in ('get_view_config', 'CarouselController', 'install_carousel_layout', 'restore_carousel_layout'):
            old = ast.parse(functions[name]).body[0]
            self.assertEqual(old.name, name)
            self.assertEqual(ast.dump(old), ast.dump(next(n for n in new.body if getattr(n, 'name', None) == name)), name)
        path = 'mod/res/gui/gameface/mods/driftkings/vehicle_carousel/carousel_native.js'
        math = lambda s: s.split('    function config()')[1].split('    function setData')[0]
        self.assertEqual(BASE['sections']['carousel_native_math'],
                         text_hash(math((ROOT / path).read_text(encoding='utf-8'))))
