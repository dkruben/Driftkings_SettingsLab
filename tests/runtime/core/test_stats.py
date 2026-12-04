# -*- coding: utf-8 -*-
"""Statistics boundaries and cache recovery without the game or network."""
from io import BytesIO
import json
import os
import shutil
import tempfile
import ssl
try:
    import urllib2 as http
except ImportError:
    from urllib import request as http
from support import RuntimeTest, module, source


class StatsTests(RuntimeTest):
    def setUp(self):
        super(StatsTests, self).setUp()
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)
        self.response = b'{"xwn8": [100, 200]}'
        self.failure = None
        self.headers = {}
        self.requests = []
        store = source('settings/store.py', {})
        filesystem = source('common/utils/filesystem.py', {'driftkings.settings.store': module(**store)})
        self.api = source('stats/vehinfo.py', {
            'urllib2': http, 'ResMgr': module(), 'nations': module(NAMES=[]),
            'items': module(vehicles=module()),
            'driftkings.core.callbacks': module(callback=lambda *args: None),
            'driftkings.common.utils.filesystem': module(**filesystem),
            'driftkings.core.cache': module(cache_directory=lambda name: self.directory),
        })
        self.filesystem = filesystem
        self.verified_factory = self.api['verified_opener']
        self.api['verified_opener'] = lambda: module(open=self.download)
        self.api['open'] = lambda *args, **kwargs: open(*args, **kwargs)
        self.scale = self.api['scaleValuesInstance']
        self.scale._inHangar = lambda: True
        self.api['LOG'] = module(exception=lambda *args: None, warning=lambda *args: None, info=lambda *args: None)

    def download(self, request, timeout):
        self.requests.append(request)
        if self.failure:
            raise self.failure
        pending = [self.response]
        def read(amount=None):
            data = pending.pop(0) if pending else b''
            if amount is not None and len(data) > amount:
                pending.insert(0, data[amount:])
                data = data[:amount]
            return data
        return module(read=read, close=lambda: None, info=lambda: self.headers, getcode=lambda: 200)

    def test_retired_scale_cache_name_is_ignored(self):
        legacy = os.path.join(self.directory, 'xvmScales.json')
        with open(legacy, 'wb') as stream:
            stream.write(b'{"xwn8": [100, 200]}')
        self.scale._loadRatingScaleData()
        self.assertEqual(self.scale.calculateRatingScale('wn8', 150), -1)
        with open(os.path.join(self.directory, 'refresh-state.json'), 'wb') as stream:
            stream.write(json.dumps({'xvmScales.json': {'success': 1000, 'retry': 0}}).encode('utf-8'))
        self.scale._loadRefreshState()
        self.assertNotIn('ratingScales.json', self.scale._refreshState)
        with open(os.path.join(self.directory, 'ratingScales.json'), 'wb') as stream:
            stream.write(b'{"xwn8": [300, 400]}')
        self.scale._loadRatingScaleData()
        self.assertEqual(self.scale.calculateRatingScale('wn8', 150), 0)

    def test_scale_endpoints_and_invalid_values(self):
        self.scale.rating_scale_data = {'xwn8': [100, 200]}
        for value, expected in ((0, 0), (99, 0), (100, 1), (199, 1), (200, 100)):
            self.assertEqual(self.scale.calculateRatingScale('wn8', value), expected)
        self.assertEqual(self.scale.calculateRatingScale('missing', 100), -1)
        for value in (None, float('nan'), float('inf')):
            self.assertEqual(self.scale.calculateRatingScale('wn8', value), -1)
        for value, expected in ((None, None), (0, 0.0), (1, '1'), (99, '99'), (100, '100'), (101, '100')):
            self.assertEqual(self.scale.ratingScaleToLabel(value), expected)

    def test_invalid_download_preserves_existing_cache(self):
        path = os.path.join(self.directory, 'ratingScales.json')
        original = b'{"xwn8": [5, 10]}'
        with open(path, 'wb') as stream:
            stream.write(original)
        for response in (b'<html>unavailable</html>', b'[]', b'{}'):
            self.response = response
            self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
            with open(path, 'rb') as stream:
                self.assertEqual(stream.read(), original)
        self.failure = IOError('offline')
        self.scale._loadRatingScaleData()
        self.assertEqual(self.scale.rating_scale_data, {'xwn8': [5, 10]})

    def wnx_response(self, damage=1000):
        return json.dumps({'meta': {'status': 'good', 'updated': '2026-12-01T00:00:00Z'},
                           'data': [dict(tank_id=ident, expected_damage=damage, expected_frags=.8,
                                         expected_spots=.9, expected_assistance=0, is_fallback=ident == 1)
                                    for ident in range(1, 501)]}).encode('utf-8')

    def test_wnx_official_json_is_normalized_and_failure_keeps_the_last_valid_cache(self):
        self.response = self.wnx_response()
        path = os.path.join(self.directory, 'wnxexp.json')
        self.assertTrue(self.scale.loadJsonData(self.api['URL_WNX'], path, self.api['valid_wnx']))
        with open(path, 'rb') as stream:
            previous = stream.read()
        self.assertEqual(len(json.loads(previous.decode('utf-8'))['data']), 500)
        self.response = b'<html>markup changed</html>'
        self.assertFalse(self.scale.loadJsonData(self.api['URL_WNX'], path, self.api['valid_wnx']))
        with open(path, 'rb') as stream:
            self.assertEqual(stream.read(), previous)

    def test_valid_download_and_publish_failure(self):
        path = os.path.join(self.directory, 'ratingScales.json')
        self.assertTrue(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
        with open(path, 'rb') as stream:
            self.assertEqual(json.load(stream), {'xwn8': [100, 200]})
        def fail(path, data):
            raise IOError('disk full')
        self.api['atomicWrite'] = fail
        self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
        with open(path, 'rb') as stream:
            self.assertEqual(json.load(stream), {'xwn8': [100, 200]})

    def test_truncated_oversized_and_invalid_downloads_keep_cache(self):
        path = os.path.join(self.directory, 'ratingScales.json')
        original = b'{"xwn8": [5, 10]}'
        with open(path, 'wb') as stream:
            stream.write(original)
        class IncompleteRead(Exception):
            """Stands for httplib.IncompleteRead, which is not an IOError in Python 2.7."""
        self.failure = IncompleteRead('partial')
        self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
        self.failure = None
        self.response = b'{"xwn8": [1]}' + b' ' * (self.api['MAX_DOWNLOAD'] + 1)
        self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
        self.response = b'{"xwn8": [1, 3]}'
        self.headers = {'Content-Length': str(len(self.response) + 10)}
        self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
        self.headers = {}
        self.response = b'{"xwn8": [3, 1]}'
        self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path, self.api['valid_rating_scales']))
        self.response = b'{"xwn8": [1, 3]}'
        self.assertTrue(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path, self.api['valid_rating_scales']))
        with open(path, 'rb') as stream:
            self.assertEqual(json.load(stream), {'xwn8': [1, 3]})

    def test_download_deadline_is_enforced(self):
        clock = iter([0.0, 1000.0, 2000.0])
        self.api['time'] = module(time=lambda: next(clock))
        self.assertRaises(IOError, self.scale.download, self.api['URL_RATING_SCALE'], 30.0)

    def test_schema_validators(self):
        v = self.api
        self.assertTrue(v['valid_wn8']({'data': [dict(IDNum=1, expDamage=1000, expSpot=1, expWinRate=50, expDef=1, expFrag=1)]}))
        for bad in ({}, {'data': []}, {'data': {}}, []):
            self.assertFalse(v['valid_wn8'](bad))
        self.assertTrue(v['valid_scaled_vehicles']({'1': {'x': [1, 2]}}))
        for bad in ({'1': {'x': [2, 1]}}, {'1': 5}, {}):
            self.assertFalse(v['valid_scaled_vehicles'](bad))
        self.assertFalse(v['valid_rating_scales']({'xwn8': 'text'}))

    def test_invalid_records_preserve_last_cache(self):
        original = {'data': [dict(IDNum=1, expDamage=1000, expSpot=1, expWinRate=50, expDef=1, expFrag=1)]}
        path = os.path.join(self.directory, 'wn8exp.json')
        with open(path, 'wb') as stream:
            stream.write(json.dumps(original).encode('utf-8'))
        for record in ({}, dict(original['data'][0], expDamage=0), dict(original['data'][0], expFrag=float('nan'))):
            self.response = json.dumps({'data': [record]}).encode('utf-8')
            self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path, self.api['valid_wn8']))
            with open(path, 'rb') as stream:
                self.assertEqual(json.load(stream), original)
        self.assertFalse(self.api['valid_rating_scales']({'xwn8': [1, 2], 'xeff': 'invalid'}))
        self.assertFalse(self.api['valid_scaled_vehicles']({'1': {'x': [1, 2]}, '2': {'x': [2, 1]}}))
        self.assertTrue(self.api['valid_rating_scales']({'xwn8': [1, 2], 'info': {'version': 1}}))

    def test_wn8_loading_advances_revision(self):
        path = os.path.join(self.directory, 'wn8exp.json')
        record = dict(IDNum=1, expDamage=1000, expSpot=1, expWinRate=50, expDef=1, expFrag=1)
        with open(path, 'wb') as stream:
            stream.write(json.dumps({'data': [record]}).encode('utf-8'))
        self.scale.vehicleInfoData[1] = {}
        revision = self.scale.wn8_revision
        self.scale._loadWn8Data()
        self.assertEqual(self.scale.wn8_revision, revision + 1)
        self.assertEqual(self.scale.vehicleInfoData[1]['wn8expDamage'], 1000)

    def test_invalid_local_wn8_preserves_active_table_and_revision(self):
        record = dict(IDNum=1, expDamage=1000, expSpot=1, expWinRate=50, expDef=1, expFrag=1)
        path = os.path.join(self.directory, 'wn8exp.json')
        self.scale.vehicleInfoData[1] = {}
        with open(path, 'w') as stream:
            json.dump({'data': [record]}, stream)
        self.scale._loadWn8Data()
        revision = self.scale.wn8_revision
        with open(path, 'w') as stream:
            json.dump({'data': [dict(record, expDamage=-1)]}, stream)
        self.scale._loadWn8Data()
        self.assertEqual(self.scale.wn8_revision, revision)
        self.assertEqual(self.scale.vehicleInfoData[1]['wn8expDamage'], 1000)

    def test_replacement_wn8_removes_obsolete_vehicle_expectations(self):
        self.scale.vehicleInfoData[1] = {'wn8expDamage': 999, 'level': 6}
        self.scale.vehicleInfoData[2] = {}
        record = dict(IDNum=2, expDamage=1000, expSpot=1, expWinRate=50, expDef=1, expFrag=1)
        with open(os.path.join(self.directory, 'wn8exp.json'), 'w') as stream:
            json.dump({'data': [record]}, stream)
        self.scale._loadWn8Data()
        self.assertNotIn('wn8expDamage', self.scale.vehicleInfoData[1])
        self.assertEqual(self.scale.vehicleInfoData[1]['level'], 6)
        self.assertEqual(self.scale.vehicleInfoData[2]['wn8expDamage'], 1000)

    def test_download_rejects_read_that_finishes_after_deadline(self):
        clock = iter([0, 0, 31])
        self.api['time'] = module(time=lambda: next(clock))
        self.assertRaises(IOError, self.scale.download, self.api['URL_RATING_SCALE'], 30)

    def test_downloads_run_off_the_client_thread_and_are_applied_by_polling(self):
        calls = []
        self.api['callback'] = lambda delay, method: calls.append(method)
        self.scale.config_path = self.directory
        self.response = b'{"xwn8": [100, 200]}'
        # The worker body is synchronous here; the point is that nothing downloads on the client path.
        self.scale._loadRatingScaleData()
        self.assertEqual(self.scale.rating_scale_data, {})
        updated = self.scale._downloadAll()
        self.assertEqual(updated, ['ratingScales.json'])  # other sources fail their schema check
        self.assertFalse(self.scale._updates.empty())
        self.scale._downloading = False
        self.scale._pollDownloads()
        self.assertEqual(self.scale.rating_scale_data, {'xwn8': [100, 200]})
        self.assertEqual(calls, [])

    def test_offline_start_uses_cache_without_blocking(self):
        with open(os.path.join(self.directory, 'ratingScales.json'), 'wb') as stream:
            stream.write(b'{"xwn8": [5, 10]}')
        self.failure = IOError('offline')
        self.assertEqual(self.scale._downloadAll(), [])
        self.scale._loadRatingScaleData()
        self.assertEqual(self.scale.rating_scale_data, {'xwn8': [5, 10]})

    def test_missing_and_degenerate_vehicle_ratings(self):
        self.assertEqual(self.scale.calculateXTE(1, 10, 1), -1)
        for data in ({}, {'ad': 0, 'td': 10, 'af': 0, 'tf': 1, 'x': [10]},
                     {'ad': 10, 'td': 10, 'af': 1, 'tf': 2, 'x': [10]}):
            self.scale.xte_data = {'1': data}
            self.assertEqual(self.scale.calculateXTE(1, 10, 1), -1)
        self.scale.xte_data = {'1': {'ad': 100, 'td': 200, 'af': 1, 'tf': 2, 'x': [500, 1000, 1500]}}
        self.assertEqual(self.scale.calculateXTE(1, 100, 1), 2)
        self.scale.xtdb_data = {'1': {'x': [100, 200]}}
        self.assertEqual(self.scale.calculateXTDB(1, 100), 1)
        self.assertEqual(self.scale.calculateXTDB(1, 200), 100)
        self.scale.xtdb_data = {'1': {'x': [200, 100]}}
        self.assertEqual(self.scale.calculateXTDB(1, 150), -1)

    def test_refresh_waits_for_hangar_and_selects_only_due_table(self):
        now = 200000.0
        self.api['time'] = module(time=lambda: now)
        started = []
        self.api['threading'] = module(Thread=lambda **kwargs: module(
            start=lambda: started.append(self.scale._downloadSources), daemon=False))
        for name, url, validate in self.scale.SOURCES:
            with open(os.path.join(self.directory, name), 'wb') as stream:
                stream.write(b'{}')
            self.scale._refreshState[name] = {'success': now - 100, 'retry': 0}
        self.scale._startDownloads()
        self.assertEqual(started, [])
        self.scale._refreshState['wn8exp.json']['success'] = now - 86400
        self.scale._inHangar = lambda: False
        self.scale._startDownloads()
        self.assertEqual(started, [])
        self.scale._inHangar = lambda: True
        self.scale._startDownloads()
        self.assertEqual([s[0] for s in started[0]], ['wn8exp.json'])

    def test_failure_backoff_is_persisted_and_blocks_early_retry(self):
        now = 200000.0
        self.api['time'] = module(time=lambda: now)
        self.scale._updates.put(('wn8exp.json', False, now, 0))
        self.scale._pollDownloads()
        self.assertEqual(self.scale._refreshState['wn8exp.json']['retry'], now + 1800)
        self.scale._refreshState = {}
        self.scale._loadRefreshState()
        self.assertEqual(self.scale._refreshState['wn8exp.json']['retry'], now + 1800)
        self.scale.SOURCES = tuple(s for s in self.scale.SOURCES if s[0] == 'wn8exp.json')
        started = []
        self.api['threading'] = module(Thread=lambda **kwargs: module(start=lambda: started.append(True)))
        self.scale._startDownloads()
        self.assertEqual(started, [])
        self.api['time'] = module(time=lambda: now + 1800)
        self.scale._startDownloads()
        self.assertEqual(started, [True])

    def test_completed_download_is_applied_only_after_returning_to_hangar(self):
        applied = []
        self.scale.APPLY = {'wn8exp.json': lambda instance: applied.append(True)}
        self.scale._updates.put(('wn8exp.json', True, 12345, 0))
        self.scale._inHangar = lambda: False
        self.scale._pollDownloads()
        self.assertEqual(applied, [])
        self.assertFalse(self.scale._updates.empty())
        self.scale._inHangar = lambda: True
        self.scale._pollDownloads()
        self.assertEqual(applied, [True])
        self.assertEqual(self.scale._refreshState['wn8exp.json']['success'], 12345)

    def test_missing_wnx_cache_is_silent_and_cache_only(self):
        errors = []
        self.api['LOG'] = module(exception=lambda *args: errors.append(args))
        self.assertEqual(self.scale._readCache('wnxexp.json'), {})
        self.assertEqual(errors, [])
        self.assertIn('wnxexp.json', self.scale._invalidCaches)
        self.scale.SOURCES = tuple(s for s in self.scale.SOURCES if s[0] == 'wnxexp.json')
        started = []
        self.api['threading'] = module(Thread=lambda **kwargs: module(start=lambda: started.append(True)))
        self.scale._startDownloads()
        self.assertEqual(started, [])
        self.assertEqual(self.scale._downloadAll(), [])
        self.assertEqual(self.requests, [])
        with open(os.path.join(self.directory, 'wnxexp.json'), 'wb') as stream:
            stream.write(b'{}')
        self.assertEqual(self.scale._readCache('wnxexp.json'), {})
        self.assertEqual(len(errors), 1)

    def test_invalid_local_cache_is_refreshed_even_with_recent_success(self):
        now = 200000.0
        self.api['time'] = module(time=lambda: now)
        self.scale.SOURCES = tuple(s for s in self.scale.SOURCES if s[0] == 'wn8exp.json')
        with open(os.path.join(self.directory, 'wn8exp.json'), 'wb') as stream:
            stream.write(b'{}')
        self.scale._refreshState['wn8exp.json'] = {'success': now - 1}
        self.scale._loadWn8Data()
        started = []
        self.api['threading'] = module(Thread=lambda **kwargs: module(start=lambda: started.append(True)))
        self.scale._startDownloads()
        self.assertEqual(started, [True])

    def test_conditional_wnx_requires_an_associated_valid_cache(self):
        url = self.api['URL_WNX']
        path = os.path.join(self.directory, 'wnxexp.json')
        self.response = self.wnx_response()
        self.headers = {'ETag': '"synthetic"', 'Last-Modified': 'Tue, 01 Dec 2026 00:00:00 GMT'}
        self.assertTrue(self.scale.loadJsonData(url, path, self.api['valid_wnx']))
        self.assertIsNone(self.requests[-1].get_header('If-none-match'))
        with open(path, 'rb') as stream:
            document = json.loads(stream.read().decode('utf-8'))
        document['metadata']['assistance_policy'] = 'radio-track-stun-sum-v1'
        original = json.dumps(document).encode('utf-8')
        with open(path, 'wb') as stream:
            stream.write(original)
        self.assertEqual(self.scale._readCache('wnxexp.json'), document)
        self.failure = http.HTTPError(url, 304, 'Not Modified', {}, BytesIO())
        self.assertTrue(self.scale.loadJsonData(url, path, self.api['valid_wnx']))
        self.assertEqual(self.requests[-1].get_header('If-none-match'), '"synthetic"')
        self.assertEqual(self.requests[-1].get_header('If-modified-since'), self.headers['Last-Modified'])
        with open(path, 'rb') as stream:
            self.assertEqual(stream.read(), original)
        os.remove(path)
        self.assertFalse(self.scale.loadJsonData(url, path, self.api['valid_wnx']))
        self.assertIsNone(self.requests[-1].get_header('If-none-match'))
        self.assertFalse(os.path.exists(path))

    def test_verified_opener_checks_context_and_does_not_use_global_opener(self):
        # The real factory is retained separately from the mock network opener.
        factory = self.verified_factory
        original = ssl.create_default_context
        captured = []
        network = module(ProxyHandler=lambda proxies: proxies,
                         HTTPSHandler=lambda context: context,
                         build_opener=lambda *handlers: captured.append(handlers))
        globals_dict = getattr(factory, '__globals__', None) or factory.func_globals
        globals_dict['urllib2'] = network
        try:
            for mode, hostname, roots in ((ssl.CERT_NONE, True, [1]),
                                          (ssl.CERT_REQUIRED, False, [1]),
                                          (ssl.CERT_REQUIRED, True, [])):
                ssl.create_default_context = lambda: module(
                    verify_mode=mode, check_hostname=hostname, get_ca_certs=lambda: roots)
                self.assertRaises(ValueError, factory)
            context = module(verify_mode=ssl.CERT_REQUIRED, check_hostname=True, get_ca_certs=lambda: [1])
            ssl.create_default_context = lambda: context
            factory()
        finally:
            ssl.create_default_context = original
            globals_dict['urllib2'] = http
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0], {})
        self.assertIs(captured[0][2], context)

    def test_redirect_policy(self):
        handler = self.api['StatisticsRedirects']()
        request = http.Request(self.api['URL_RATING_SCALE'])
        for url in ('http://static.modxvm.com/other', 'ftp://static.modxvm.com/other',
                    'https://api.tomato.gg/other', 'https://other.invalid/', 'https://static.modxvm.com@other.invalid/'):
            self.assertRaises(ValueError, handler.redirect_request, request, None, 302, '', {}, url)
        result = handler.redirect_request(request, None, 302, '', {}, 'https://static.modxvm.com/other')
        self.assertEqual(result.get_full_url(), 'https://static.modxvm.com/other')

    def test_certificate_and_hostname_failures_preserve_cache(self):
        path = os.path.join(self.directory, 'ratingScales.json')
        with open(path, 'wb') as stream:
            stream.write(b'{"xwn8":[50,100]}')
        for error in ('untrusted issuer', 'hostname mismatch'):
            self.failure = ssl.SSLError(error)
            self.assertFalse(self.scale.loadJsonData(self.api['URL_RATING_SCALE'], path))
            with open(path, 'rb') as stream:
                self.assertEqual(stream.read(), b'{"xwn8":[50,100]}')

    def test_worker_failure_and_retry_after(self):
        now = 200000.0
        self.api['time'] = module(time=lambda: now)
        self.scale._downloadSources = self.scale.SOURCES[:1]
        url = self.api['URL_RATING_SCALE']
        self.failure = http.HTTPError(url, 429, 'Retry later', {'Retry-After': '3600'}, BytesIO())
        self.scale._runDownloads()
        self.scale._pollDownloads()
        self.scale._loadRefreshState()
        state = self.scale._refreshState['ratingScales.json']
        self.assertEqual(state['retry_after'], now + 3600)
        self.assertEqual(state['retry'], now + 1800)
        self.api['time'] = module(time=lambda: now + 1801)
        self.scale.SOURCES = self.scale.SOURCES[:1]
        self.api['threading'] = module(Thread=lambda **kwargs: self.fail('unexpected early worker'))
        self.scale._startDownloads()

        def crash(*args):
            raise RuntimeError('unexpected worker failure')
        self.scale.loadJsonData = crash
        self.scale._downloading = True
        self.scale._runDownloads()
        self.assertFalse(self.scale._downloading)
        self.scale._pollDownloads()
        self.assertEqual(state['retry'], now + 1801 + 1800)

    def test_windows_rename_recovery_and_publication_failure(self):
        filesystem = self.filesystem
        target = os.path.join(self.directory, 'wnxexp.json')
        legacy = b'{"source":"https://tomato.gg/wnx","data":{"1":{"damage":1000,"frags":1,"spots":1,"assist":0}}}'
        with open(target + '.previous', 'wb') as stream:
            stream.write(legacy)
        self.assertEqual(self.scale._readCache('wnxexp.json')['data']['1']['assist'], 0)
        self.assertFalse(os.path.exists(target + '.previous'))
        with open(target, 'rb') as stream:
            self.assertEqual(stream.read(), legacy)

        def rename(source, dest):
            if os.path.basename(source).startswith('.driftkings-'):
                raise OSError('synthetic rename failure')
            os.rename(source, dest)
        filesystem['os'] = module(name='nt', path=os.path, makedirs=os.makedirs,
                                  fsync=os.fsync, fdopen=os.fdopen, rename=rename, remove=os.remove)
        self.response = self.wnx_response()
        self.assertFalse(self.scale.loadJsonData(self.api['URL_WNX'], target, self.api['valid_wnx']))
        with open(target, 'rb') as stream:
            self.assertEqual(stream.read(), legacy)
        filesystem['os'].rename = os.rename
        self.assertTrue(self.scale.loadJsonData(self.api['URL_WNX'], target, self.api['valid_wnx']))
        self.assertFalse(os.path.exists(target + '.previous'))
