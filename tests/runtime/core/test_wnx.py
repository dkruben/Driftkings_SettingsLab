import json
import math
import os
import subprocess

from support import RuntimeTest, Settings, dossiers, game_source, module


class WnxTests(RuntimeTest):
    def setUp(self):
        super(WnxTests, self).setUp()
        self.api = self.load('core.wnx')
        with open(os.path.join(os.path.dirname(__file__), '../../fixtures/wnx_reference.json'), 'rb') as stream:
            self.reference = json.loads(stream.read().decode('utf-8'))
        self.expected = dict(damage=1000, frags=.8, spots=.9, assist=250)

    def test_matches_published_javascript_calculator(self):
        for record in self.reference['ratings']:
            self.assertAlmostEqual(self.api.calculate(*(record['input'] + [self.expected])), record['result'])

    def test_assistance_increases_rating_without_changing_direct_damage(self):
        self.assertGreater(self.api.calculate(1000, 1, 1, 500, self.expected),
                           self.api.calculate(1000, 1, 1, 0, self.expected))

    def test_missing_and_invalid_data_are_not_reported_as_zero(self):
        for value in (None, -1, float('inf'), float('nan'), True, 'bad'):
            self.assertIsNone(self.api.calculate(1000, 1, 1, value, self.expected))
        self.assertIsNone(self.api.calculate(1000, 1, 1, 0, None))
        self.assertIsNone(self.api.calculate(1000, 1, 1, 0, dict(self.expected, damage=0)))
        self.assertEqual(self.api.calculate(0, 0, 0, 0, self.expected), 0)

    def test_overall_weights_expected_values_by_battles_and_skips_unmatched_tanks(self):
        records = [dict(damage=2000, frags=2, spots=2, assistance=1000, battles=2, expected=self.expected),
                   dict(damage=999999, frags=50, spots=50, assistance=99999, battles=20, expected=None)]
        result = self.api.calculate_overall(records)
        exp = dict((key, value * 2) for key, value in self.expected.items())
        self.assertEqual(result, self.api.calculate(2000, 2, 2, 1000, exp, overall=True))
        self.assertIsNone(self.api.calculate_overall([]))

    def test_expected_values_are_unavailable_until_stats_applies_reference(self):
        self.assertIsNone(self.api.get_expected(1))
        self.api.set_reference({'data': {'1': self.expected}})
        self.assertEqual(self.api.get_expected(1), self.expected)
        self.assertIsNone(self.api.get_expected(0))
        with self.assertRaises(ValueError):
            self.api.set_reference({'data': {}})
        self.assertEqual(self.api.get_expected(1), self.expected)

    def test_account_assistance_requires_radio_and_track_only(self):
        self.api.set_reference({'data': {'1': self.expected}})
        stats = dict(battles=1, damage_dealt=1000, frags=1, spotted=1)
        tanks = [dict(tank_id=1, statistics=stats)]
        for radio, track in ((0, 0), (200, 0), (0, 100), (200, 100)):
            stats.update(radio_assisted_damage=radio, track_assisted_damage=track,
                         stun_assisted_damage=5000, smoke_assisted_damage=5000,
                         inspire_assisted_damage=5000)
            score = self.api.calculate(1000, 1, 1, radio + track, self.expected, overall=True)
            self.assertEqual(self.api.account_from_tanks(tanks, 1), score)
            del stats['stun_assisted_damage']
            self.assertEqual(self.api.account_from_tanks(tanks, 1), score)
        for key in ('radio_assisted_damage', 'track_assisted_damage'):
            valid = stats.pop(key)
            self.assertIsNone(self.api.account_from_tanks(tanks, 1))
            for invalid in (-1, 'bad', float('nan'), True):
                stats[key] = invalid
                self.assertIsNone(self.api.account_from_tanks(tanks, 1))
            stats[key] = valid

    def test_mixed_account_weights_expected_values_and_excludes_spg_stun(self):
        spg = dict(damage=800, frags=.7, spots=.5, assist=120)
        self.api.set_reference({'data': {'1': self.expected, '2': spg}})
        tanks = [
            dict(tank_id=1, statistics=dict(battles=2, damage_dealt=2000, frags=2, spotted=2,
                                           radio_assisted_damage=400, track_assisted_damage=200)),
            dict(tank_id=2, statistics=dict(battles=8, damage_dealt=6400, frags=6, spotted=4,
                                           radio_assisted_damage=0, track_assisted_damage=0,
                                           stun_assisted_damage=16000))]
        expected = dict((key, 2 * self.expected[key] + 8 * spg[key]) for key in spg)
        self.assertEqual(self.api.calculate(8400, 8, 6, 16600, expected, overall=True), 3484)
        self.assertEqual(self.api.account_from_tanks(tanks, 10), 1212)
        self.assertIsNone(self.api.account_from_tanks(tanks, 11))
        self.api.set_reference({'data': {'1': self.expected}})
        self.assertIsNone(self.api.account_from_tanks(tanks, 10))

    def test_official_adapter_validates_envelope_and_every_row(self):
        row = dict(tank_id=1, expected_damage=1000, expected_frags=.8,
                   expected_spots=.9, expected_assistance=0, is_fallback=True)
        meta = {'status': 'good', 'updated': '2026-12-01T00:00:00Z'}

        def encode(data):
            return json.dumps(data).encode('utf-8')

        valid = {'meta': meta, 'data': [row]}
        document = self.api.normalize_reference(encode(valid), minimum=1)
        self.assertEqual(document['data']['1'], dict(self.expected, assist=0))
        self.assertEqual(document['metadata']['fallback_vehicle_ids'], [1])
        self.assertEqual(document['metadata']['assistance_policy'], 'radio-track-sum-v1')
        self.assertIs(document['metadata']['assistance_policy_verified'], False)
        self.assertEqual(document['metadata']['publisher_response_timestamp'], meta['updated'])
        self.assertNotIn('publisher_revision', document['metadata'])
        self.assertEqual(len(document['metadata']['raw_sha256']), 64)
        self.assertEqual(len(document['metadata']['calculation_sha256']), 64)
        bad_rows = [dict(row, **change) for change in (
            {'tank_id': True}, {'tank_id': 1.0}, {'tank_id': 0},
            {'expected_damage': 0}, {'expected_frags': True}, {'expected_spots': float('nan')},
            {'expected_damage': float('inf')}, {'expected_assistance': -1},
            {'expected_assistance': '0'}, {'is_fallback': 0})]
        bad_rows.append(dict((key, value) for key, value in row.items() if key != 'expected_assistance'))
        for malformed in ([], {'data': [row]}, {'meta': {'status': 'bad'}, 'data': [row]},
                          {'meta': meta, 'data': {}}, {'meta': meta, 'data': [row, row]}):
            with self.assertRaises(ValueError):
                self.api.normalize_reference(encode(malformed), minimum=1)
        for bad in bad_rows:
            with self.assertRaises(ValueError):
                self.api.normalize_reference(encode({'meta': meta, 'data': [bad]}), minimum=1)
        with self.assertRaises(ValueError):
            self.api.normalize_reference(encode(valid))

    def test_reference_revision_ignores_response_and_provenance_changes(self):
        row = dict(tank_id=1, expected_damage=1000, expected_frags=.8, expected_spots=.9,
                   expected_assistance=0, is_fallback=True)

        def normalize(updated, rows):
            body = json.dumps({'meta': {'status': 'good', 'updated': updated}, 'data': rows}).encode('utf-8')
            return self.api.normalize_reference(body, minimum=1)

        first = normalize('2026-12-01T00:00:00Z', [row, dict(row, tank_id=2)])
        equivalent = normalize('2026-12-01T00:01:00Z', [dict(row, tank_id=2), dict(row, is_fallback=False)])
        self.assertNotEqual(first['metadata']['raw_sha256'], equivalent['metadata']['raw_sha256'])
        self.assertEqual(first['metadata']['calculation_sha256'], equivalent['metadata']['calculation_sha256'])
        revision = self.api.reference_revision()
        self.api.set_reference(first)
        self.assertEqual(self.api.reference_revision(), revision + 1)
        self.api.set_reference(equivalent)
        self.assertEqual(self.api.reference_revision(), revision + 1)
        self.api.set_reference(normalize('2026-12-01T00:02:00Z', [dict(row, expected_damage=999)]))
        self.assertEqual(self.api.reference_revision(), revision + 2)
        self.assertEqual(self.api.get_expected(1)['damage'], 999)
        self.assertIsNone(self.api.get_expected(2))

    def test_independent_javascript_reference(self):
        vectors = [record['input'] for record in self.reference['ratings']]
        group = [dict(battles=2, damage=2000, frags=2, spots=2, assistance=0, expected=self.expected),
                 dict(battles=3, damage=3100, frags=1, spots=2, assistance=500,
                      expected=dict(self.expected, damage=850)),
                 dict(battles=10, damage=99999, frags=30, spots=30, assistance=100, expected=None)]
        groups = [group, group[:1], group[1:]]
        path = os.path.join(os.path.dirname(__file__), '../../fixtures/wnx_reference.js')
        try:
            process = subprocess.Popen(['node', path], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except OSError:
            self.skipTest('Node is required for the independent JavaScript comparison')
        output, _ = process.communicate(json.dumps(dict(vectors=vectors, expected=self.expected,
                                                       groups=groups)).encode('utf-8'))
        self.assertEqual(process.returncode, 0)
        reference = json.loads(output.decode('utf-8'))
        actual = [self.api.calculate(*(vector + [self.expected])) for vector in vectors]
        self.assertTrue(any(value != int(value) for value in actual))
        for value, expected in zip(actual, reference['single']):
            self.assertAlmostEqual(value, expected)
        self.assertEqual([self.api.calculate_overall(records) for records in groups], reference['overall'])

    def test_tomato_wn8_gradient_matches_published_javascript(self):
        colors = self.load('common.utils.colorratting')
        self.assertEqual(colors.color_tables[3]['ScaleColor'], 'Tomato.gg')
        for record in self.reference['colors']:
            self.assertEqual(colors.getStatisticColor('wn8', record['value'], 3), record['wn8'])
        self.assertEqual(colors.getStatisticColor('wnx', None, 3), '#CCCCCC')

    def test_existing_palettes_can_color_a_real_wnx_value(self):
        colors = self.load('common.utils.colorratting')
        for palette in range(3):
            self.assertEqual(colors.getStatisticColor('wnx', 1500, palette),
                             colors.getStatisticColor('wn8', 1500, palette))

    def test_carousel_calculates_wnx_from_native_vehicle_dossier(self):
        stats = module(**dict((name, lambda value=value: value) for name, value in {
            'getBattlesCount': 10, 'getBattlesCountVer2': 10, 'getAvgDamage': 1000,
            'getAvgDamageReceived': 500, 'getDamageAssistedEfficiency': 300,
            'getAvgDamageBlocked': 0, 'getAvgDamageAssistedStun': 50, 'getAvgFrags': 1,
            'getAvgEnemiesSpotted': 1, 'getWinsEfficiency': .5, 'getHitsCount': 10,
            'getShotsCount': 20, 'getCapturePoints': 0, 'getDroppedCapturePoints': 0,
            'getDamageAssistedRadio': 2000, 'getDamageAssistedTrack': 1000,
            'getDamageAssistedStun': 500}.items()))
        dossier = module(getRandomStats=lambda: stats, getRecordValue=lambda *args: 0,
                         getTotalStats=lambda: module(getAchievement=lambda *args: None))
        api, _ = game_source('lobby/vehicle_carousel.py', {
            'driftkings.interface_catalog': module(gameface_spec=lambda name: {'resource': 'test'}),
            'driftkings.core.wnx': module(calculate=self.api.calculate, get_expected=lambda ident: self.expected,
                                               FORMULA_ID=self.api.FORMULA_ID,
                                               ASSISTANCE_POLICY=self.api.ASSISTANCE_POLICY),
            'driftkings.core.carousel_tiers': module(battle_tiers=lambda *args: (8, 10)),
            'driftkings.stats.vehinfo': module(getVehicleInfoData=lambda ident: {}, calculateRatingScale=lambda *args: 0),
            'gui.shared.personality': module(ServicesLocator=module(itemsCache=module(
                items=module(getVehicleDossier=lambda ident: dossier)))),
            'driftkings.settings.service': Settings({'colorRating': 3}).service(),
            'driftkings.common.utils.dossiers': dossiers(),
        }, real=('driftkings._constants', 'driftkings.common.utils.numbers',
                 'driftkings.common.utils.colorratting', 'driftkings.core.carousel'))
        vehicle = module(intCD=1, level=8, type='heavyTank', name='tank', shortUserName='Tank',
                         isPremium=False, nationName='germany', descriptor=module(maxHealth=1500))
        values = api['collect'](vehicle)
        score = int(math.floor(self.api.calculate(1000, 1, 1, 300, self.expected) + .5))
        self.assertEqual(values['wnx'], score)
        self.assertEqual(values['avgStun'], 50)
        values['_wnx_identity'] = (self.expected, self.api.FORMULA_ID, 'radio-track-stun-sum-v1')
        values['_wnx_assistance'] = 350
        values['wnx'] = int(math.floor(self.api.calculate(1000, 1, 1, 350, self.expected) + .5))
        self.assertNotEqual(values['wnx'], score)
        api['update_wnx'](values, vehicle.intCD)
        self.assertEqual(values['wnx'], score)
        self.assertEqual(values['_wnx_identity'][2], 'radio-track-sum-v1')
        self.assertEqual(values['avgStun'], 50)

        stats.getBattlesCountVer2 = lambda: 8
        self.assertIsNone(api['collect'](vehicle)['wnx'])
        stats.getBattlesCountVer2 = lambda: 10
        expected, self.expected = self.expected, None
        values = api['collect'](vehicle)
        self.assertIsNone(values['wnx'])
        self.expected = expected
        api['update_wnx'](values, vehicle.intCD)
        self.assertIsNotNone(values['wnx'])
        previous = values['wnx']
        self.expected = dict(expected, damage=500)
        api['update_wnx'](values, vehicle.intCD)
        self.assertGreater(values['wnx'], previous)
        self.expected = None
        api['update_wnx'](values, vehicle.intCD)
        self.assertIsNone(values['wnx'])
