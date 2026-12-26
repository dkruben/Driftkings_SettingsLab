# -*- coding: utf-8 -*-
import threading
import time
try:
    import Queue as queue
except ImportError:
    import queue

from support import RuntimeTest, module, source


class PlayerRatingsTests(RuntimeTest):
    def test_statistics_region_follows_the_account_id_ranges_on_supported_clients(self):
        events = self.api['Events']
        self.assertEqual(events.userRegion(1500000000), 'com')
        self.assertEqual(events.userRegion(2500000000), 'asia')

    def test_cn_client_has_no_statistics_region_and_never_calls_another_api(self):
        self.api['CURRENT_REALM'] = 'CN'
        events = self.api['Events']
        self.assertIsNone(events.userRegion(1500000000))
        self.assertIsNone(events.userRegion(2500000000))
        self.assertIsNone(events.request(None, 'wot/account/info', account_id='1'))
        self.api['CURRENT_REALM'] = ' cn '
        for region in ('eu', 'com', 'asia'):
            self.assertIsNone(events.request(region, 'wot/account/info', account_id='1'))

    def test_marker_consumer_uses_stats_even_with_roster_hidden_but_respects_stats_switch(self):
        self.api['GLOBAL'] = module(ENABLED='enabled')
        self.api['TEAM_PANELS'] = module(STATS_ENABLED='statsEnabled')
        settings = {'enabled': False, 'statsEnabled': True}
        self.api['settings_service'] = module(getComponentDict=lambda config: settings)
        stats = self.api['Statistics']()
        self.assertFalse(stats.enabled())
        stats._consumers.add(object())
        self.assertTrue(stats.enabled())
        settings['statsEnabled'] = False
        self.assertFalse(stats.enabled())

    def setUp(self):
        super(PlayerRatingsTests, self).setUp()
        colors = self.load('common.utils.colorratting')
        self.api = source('core/player_ratings.py', {
            'urllib2': module(), 'Queue': queue,
            'realm': module(CURRENT_REALM='NA'),
            'gui.battle_control.arena_info.interfaces': module(IArenaVehiclesController=object),
            'gui.battle_control.arena_info.settings': module(ARENA_LISTENER_SCOPE=module(VEHICLES=2)),
            'gui.battle_control.battle_constants': module(BATTLE_CTRL_ID=module(MOD=19)),
            'gui.shared.gui_items.Vehicle': module(getVehicleClassTag=lambda value: None),
            'gui.shared.personality': module(ServicesLocator=object()),
            'helpers': module(dependency=module(descriptor=lambda value: None)),
            'messenger': module(g_settings=object()),
            'skeletons.gui.battle_session': module(IBattleSessionProvider=object),
            'driftkings._constants': self.load('_constants'),
            'BigWorld': module(player=lambda: None),
            'driftkings.common.utils.wgutils': module(logWarning=lambda *args: None,
                                       getStatisticColor=colors.getStatisticColor,
                                       callback=lambda *args: None, cancelCallback=lambda *args: None),
            'driftkings.common.utils.colorratting': module(logWarning=lambda *args: None,
                                       getStatisticColor=colors.getStatisticColor,
                                       callback=lambda *args: None, cancelCallback=lambda *args: None),
            'driftkings.core.callbacks': module(logWarning=lambda *args: None,
                                       getStatisticColor=colors.getStatisticColor,
                                       callback=lambda *args: None, cancelCallback=lambda *args: None),
            'driftkings.core.hooks': module(override=lambda *args: None),
            'driftkings.settings.service': module(settings_service=object()),
            'driftkings.stats.vehinfo': module(calculateRatingScale=lambda metric, value: value,
                                      getVehicleInfoData=lambda value: None, scaleValuesInstance=object())})

    def test_surviving_player_snapshot_recalculates_wnx_without_api_requests(self):
        wnx = self.load('core.wnx')
        stats = self.api['Statistics']()
        tank = {'tank_id': 1, 'statistics': dict(battles=1, damage_dealt=1300, frags=1, spotted=1,
                                                radio_assisted_damage=0, track_assisted_damage=0,
                                                stun_assisted_damage=0)}
        stats.playersInfo['42'] = {'wnx': None, 'wn8': 1234}
        stats._wnxSnapshots['42'] = (wnx.reference_revision(), [tank], 1)
        expected = dict(damage=1000, frags=.8, spots=.9, assist=0)
        self.assertIsNone(stats.getPlayersInfo(42)['wnx'])
        wnx.set_reference({'data': {'1': expected}})
        score = stats.getPlayersInfo(42)['wnx']
        self.assertGreater(score, 0)
        self.assertEqual(stats.getPlayersInfo(42)['wn8'], 1234)
        wnx.set_reference({'data': {'1': dict(expected, damage=1500)}})
        self.assertLess(stats.getPlayersInfo(42)['wnx'], score)
        wnx.set_reference({'data': {'2': expected}})
        self.assertIsNone(stats.getPlayersInfo(42)['wnx'])
        self.assertEqual(stats.statsCache, {})

    def test_policy_change_recalculates_local_wnx_with_the_same_expected_table(self):
        wnx = self.load('core.wnx')
        stats = self.api['Statistics']()
        expected = dict(damage=800, frags=.7, spots=.5, assist=120)
        document = {'data': {'1': expected}, 'metadata': {'assistance_policy': 'radio-track-stun-sum-v1'}}
        wnx.set_reference(document)
        revision = wnx.reference_revision()
        table_hash = wnx.calculation_hash(document['data'])
        wnx._identity = (table_hash, wnx.FORMULA_ID, 'radio-track-stun-sum-v1')
        tank = {'tank_id': 1, 'statistics': dict(battles=1, damage_dealt=800, frags=1, spotted=1,
                                                radio_assisted_damage=0, track_assisted_damage=0,
                                                stun_assisted_damage=2000)}
        previous = wnx.calculate(800, 1, 1, 2000, expected, overall=True)
        stats.playersInfo['42'] = {'wnx': previous, 'wn8': 1234}
        stats._wnxSnapshots['42'] = (revision, [tank], 1)
        wnx.set_reference(document)
        self.assertEqual(wnx.reference_revision(), revision + 1)
        self.assertEqual(wnx._identity, (table_hash, wnx.FORMULA_ID, 'radio-track-sum-v1'))
        corrected = wnx.calculate(800, 1, 1, 0, expected, overall=True)
        self.assertGreater(previous, corrected)
        self.assertEqual(stats.getPlayersInfo(42), {'wnx': corrected, 'wn8': 1234})

    def test_unavailable_ratings_have_missing_marker_and_neutral_color(self):
        result = self.api['format_rating']('{{wn8}} {{c:wn8}} {{r}}', {}, {}, False)
        self.assertEqual(result, u'\u2014 #AAAAAA \u2014')

    def test_available_ratings_use_the_configured_palette(self):
        colors = self.load('common.utils.colorratting')
        for index in range(3):
            result = self.api['format_rating']('{{wn8}} {{c:wn8}}', {'wn8': 2000}, {}, True, index)
            self.assertEqual(result, '2000 ' + colors.getStatisticColor('wn8', 2000, index))

    def test_battles_below_a_thousand_are_shown_instead_of_0k(self):
        template = '{{kb%2d~k|--k}}'
        for battles, expected in ((99, '99'), (850, '850'), (999, '999'), (1000, ' 1k'), (23400, '23k')):
            self.assertEqual(self.api['format_rating'](template, {'battles': battles}, {}, True), expected)
        self.assertEqual(self.api['format_rating'](template, {}, {}, False), '--k')

    def test_names_are_escaped_and_macros_do_not_traverse_objects(self):
        result = self.api['format_rating']('{{name}} {{clan}}', {}, {'name': '<Admin>', 'clanAbbrev': 'A&B'}, True)
        self.assertEqual(result, '&lt;Admin&gt; [A&amp;B]')
        formatter = self.api['RatingFormatter']()
        self.assertEqual(formatter.vformat('{name.__class__}', (), {'name': 'unsafe'}), u'\u2014')

    def test_damage_ratio_missing_denominators_and_valid_value(self):
        ratio = self.api['tank_damage_ratio']
        for battles, hp, damage in ((0, 100, 100), (-1, 100, 100), (2, 0, 100), (2, -1, 100), (2, 100, None)):
            self.assertEqual(ratio({'battles': battles, 'damage_dealt': damage}, hp), u'\u2014')
        self.assertEqual(ratio({'battles': 4, 'damage_dealt': 6000}, 1000), 1.5)

    def test_expected_values_recover_when_download_arrives(self):
        api = self.api
        calculator = api['CalculatorRating']
        vehicle = {'level': 8, 'vClass': 'heavyTank'}
        scales = module(wn8_revision=0, getVehicleInfoDataArray=lambda: [vehicle])
        api['scaleValuesInstance'] = scales
        api['getVehicleInfoData'] = lambda ident: vehicle
        self.assertIsNone(calculator.getExpectedWn8(1))
        vehicle.update(wn8expDamage=1000, wn8expFrag=1, wn8expSpot=1, wn8expDef=1, wn8expWinRate=50)
        scales.wn8_revision += 1
        self.assertEqual(calculator.getExpectedWn8(1)['expDamage'], 1000)
        vehicle['wn8expDamage'] = 1200
        scales.wn8_revision += 1
        self.assertEqual(calculator.getExpectedWn8(1)['expDamage'], 1200)

    def test_fallback_counts_only_valid_samples_and_refreshes(self):
        api = self.api
        vehicle = {'level': 8, 'vClass': 'heavyTank'}
        sample = dict(vehicle, wn8expDamage=1000, wn8expFrag=1, wn8expSpot=1, wn8expDef=1, wn8expWinRate=50)
        scales = module(wn8_revision=0, getVehicleInfoDataArray=lambda: [vehicle, sample])
        api['scaleValuesInstance'] = scales
        api['getVehicleInfoData'] = lambda ident: vehicle
        calculator = api['CalculatorRating']
        self.assertEqual(calculator.getExpectedWn8(1)['expDamage'], 1000)
        sample['wn8expDamage'] = 1200
        scales.wn8_revision += 1
        self.assertEqual(calculator.getExpectedWn8(1)['expDamage'], 1200)
        sample['vClass'] = 'mediumTank'
        scales.wn8_revision += 1
        self.assertEqual(calculator.getExpectedWn8(1)['expDamage'], 1200)

    def test_statistics_download_is_bounded_and_closes_response(self):
        api = self.api
        closed, pending = [], [b'1234', b'5678']
        api['urllib2'] = module(urlopen=lambda *args, **kwargs: module(
            read=lambda amount: pending.pop(0) if pending else b'', close=lambda: closed.append(True)))
        api['MAX_STATS_RESPONSE'] = 5
        self.assertRaises(IOError, api['Events'].read_response, 'test', 1)
        self.assertEqual(closed, [True])
        api['MAX_STATS_RESPONSE'] = 100
        pending[:] = [b'{}']
        self.assertEqual(api['Events'].read_response('test', 1), b'{}')
        self.assertEqual(closed, [True, True])

    def test_api_statistics_pair_random_account_and_vehicle_counts(self):
        api = self.api
        requests = []
        def request(region, endpoint, **kwargs):
            requests.append((endpoint, kwargs))
            if endpoint == 'wot/account/info':
                return {'511': {'statistics': {'random': {'battles': 10}, 'all': {'battles': 90}}}}
            return {'511': [{'tank_id': 1, 'mark_of_mastery': 3,
                             'random': {'battles': 10, 'wins': 6, 'damage_dealt': 10000},
                             'all': {'battles': 90, 'wins': 80, 'damage_dealt': 900000}}]}
        api['g_event'] = module(userRegion=lambda account: 'eu', request=request)
        stats = api['Statistics']()
        info, tanks = stats.fetchPlayerStats(['511'])
        self.assertEqual(info['511']['statistics']['random']['battles'], 10)
        self.assertEqual(tanks['511'][0]['statistics']['battles'], 10)
        self.assertEqual(tanks['511'][0]['damageStats']['damage_dealt'], 10000)
        self.assertEqual(tanks['511'][0]['mark_of_mastery'], 3)
        self.assertEqual(requests[0][1]['extra'], 'statistics.random')
        self.assertEqual(requests[1][0], 'wot/tanks/stats')
        self.assertEqual(requests[1][1]['extra'], 'random')
        self.assertEqual(requests[1][1]['account_id'], '511')
        self.assertNotIn('statistics.all', requests[0][1]['fields'])

    def test_vehicle_requests_run_in_parallel_and_deliver_each_account(self):
        api = self.api
        lock, active, peak, delivered = threading.Lock(), [0], [0], []

        def request(region, endpoint, **kwargs):
            if endpoint == 'wot/account/info':
                return dict((dbID, {'statistics': {'random': {'battles': 1}}})
                            for dbID in kwargs['account_id'].split(','))
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return {kwargs['account_id']: [{'tank_id': 1, 'random': {'battles': 1}}]}
        api['g_event'] = module(userRegion=lambda account: 'eu', request=request)
        ids = [str(500000000 + number) for number in range(8)]
        info, tanks = api['Statistics']().fetchPlayerStats(ids, lambda *args: delivered.append(args))
        self.assertEqual(sorted(tanks), ids)
        self.assertEqual(sorted(item[0] for item in delivered), ids)
        for dbID, accountInfo, accountTanks in delivered:
            self.assertEqual(list(accountInfo), [dbID])
            self.assertEqual(accountTanks[dbID][0]['tank_id'], 1)
        self.assertGreater(peak[0], 1)
        self.assertLessEqual(peak[0], api['STATS_WORKERS'])

    def test_accounts_queued_between_polls_are_applied_in_one_update(self):
        stats = self.api['Statistics']()
        applied = []
        stats.applyPlayerStats = lambda info, tanks: applied.append((dict(info), dict(tanks)))
        stats._pending.update(['1', '2'])
        for dbID in ('1', '2'):
            stats._responses.put((stats._generation, [dbID], {dbID: {'battles': 1}}, {dbID: [{'tank_id': 1}]}))
        stats.pollStats()
        self.assertEqual(len(applied), 1)
        self.assertEqual(sorted(applied[0][0]), ['1', '2'])
        self.assertEqual(stats._pending, set())
        self.assertEqual(stats._received, set(['1', '2']))

    def test_delivered_accounts_are_applied_within_a_frame_budget(self):
        api = self.api
        vehicles = dict((number, {'accountDBID': number}) for number in range(1, 7))
        api['BigWorld'] = module(player=lambda: module(arena=module(vehicles=vehicles)))
        api['g_settings'] = module(getColorScheme=lambda name: None)
        api['settings_service'] = module(getComponentDict=lambda config: {'performance': {'cacheEnabled': False}})
        scheduled, clock = [], [0.0]
        api['callback'] = lambda delay, method: scheduled.append(method) or len(scheduled)
        api['default_timer'] = lambda: clock[0]
        stats = api['Statistics']()
        applied = []

        def applyPlayer(vehicleID, value, dbID, info, tanks, hasStats, scheme):
            # Each account costs 2 ms; the budget is 3 ms per frame.
            clock[0] += 0.002
            applied.append(dbID)
            stats.playersInfo[dbID] = {'stats': dbID in info}
        stats.applyPlayer = applyPlayer
        notified = []

        def failing():
            raise RuntimeError('listener')
        stats.listeners.extend([failing, lambda: notified.append(len(applied))])
        ids = [str(number) for number in range(1, 7)]
        stats.applyPlayerStats(dict((dbID, {}) for dbID in ids), dict((dbID, []) for dbID in ids))
        self.assertEqual(len(applied), 2)
        self.assertEqual(len(scheduled), 1)
        # Views redraw once the batch is applied, not after every slice.
        self.assertEqual(notified, [])
        # Accounts delivered while a slice is pending join it instead of starting another chain.
        stats.applyPlayerStats({'1': {'late': True}}, {'1': []})
        self.assertEqual(len(scheduled), 1)
        while scheduled:
            scheduled.pop(0)()
        self.assertEqual(sorted(set(applied)), ids)
        self.assertEqual(applied.count('1'), 2)
        # A failing listener does not keep the others from hearing about the batch.
        self.assertEqual(notified, [len(applied)])
        self.assertEqual(stats._deferredInfo, {})
        self.assertEqual(stats._deferredTanks, {})

    def test_reset_drops_accounts_still_waiting_to_be_applied(self):
        api = self.api
        cancelled = []
        api['cancelCallback'] = cancelled.append
        api['settings_service'] = module(getComponentDict=lambda config: {'performance': {'cacheEnabled': False}})
        stats = api['Statistics']()
        stats._deferredInfo['1'] = {}
        stats._deferredTanks['1'] = []
        stats._apply = 7
        stats.reset()
        self.assertEqual(cancelled, [7])
        self.assertIsNone(stats._apply)
        self.assertEqual((stats._deferredInfo, stats._deferredTanks), ({}, {}))

    def test_api_vehicle_failure_is_not_cached_as_empty_statistics(self):
        api = self.api
        api['g_event'] = module(userRegion=lambda account: 'eu', request=lambda *args, **kwargs: None)
        info, tanks = api['Statistics']().fetchPlayerStats(['511'])
        self.assertEqual(info, {})
        self.assertEqual(tanks, {})

    def test_statistics_download_checks_deadline_after_read_and_closes(self):
        api = self.api
        closed, clock = [], iter([0, 0, 31])
        api['time'] = module(time=lambda: next(clock))
        api['urllib2'] = module(urlopen=lambda *args, **kwargs: module(
            read=lambda amount: b'{}', close=lambda: closed.append(True)))
        self.assertRaises(IOError, api['Events'].read_response, 'test', 1)
        self.assertEqual(closed, [True])
