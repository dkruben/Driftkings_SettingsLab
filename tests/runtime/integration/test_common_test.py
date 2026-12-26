# -*- coding: utf-8 -*-
"""Common Test enters the mod without using the production update channel."""
from support import RuntimeTest, module, source


def package(ct=False, dev=False):
    return module(VERSION='0.1.12', DEVELOPMENT_ONLY=ct or dev,
                  RUNTIME_REALMS=('CT',) if ct else ('ASIA', 'CN', 'EU', 'NA'),
                  GAME_VERSION='2.4.2.2')


def helpers(ct=False):
    value = 'v.2.4.2.2 Common Test #1' if ct else 'v.2.4.2.2 #1'
    return module(getClientVersion=lambda: value)


class CommonTestStartupTests(RuntimeTest):
    def test_supported_realms_start_and_stop_the_core_once(self):
        for realm in ('EU', 'NA', 'ASIA', 'SEA', 'CN', 'CT'):
            calls = []

            class Core(object):
                def start(self):
                    calls.append('start')

                def stop(self):
                    calls.append('stop')

            api = source('../gui/mods/mod_driftkings.py', {
                'driftkings': package(realm == 'CT'), 'helpers': helpers(realm == 'CT'),
                'realm': module(CURRENT_REALM=realm), 'driftkings.core': module(Core=Core)})
            api['init']()
            api['init']()
            api['fini']()
            api['fini']()
            self.assertEqual(calls, ['start', 'stop'], realm)

    def test_unknown_realms_do_not_import_the_core(self):
        def unexpected():
            self.fail('The excluded realm reached Core')
        for realm in ('RU', 'PT_RU', 'LESTA', 'UNKNOWN', '', 'CT', None, 'EU|NA'):
            api = source('../gui/mods/mod_driftkings.py', {
                'driftkings': package(), 'helpers': helpers(),
                'realm': module(CURRENT_REALM=realm), 'driftkings.core': module(Core=unexpected)})
            api['init']()
            api['fini']()
            self.assertIsNone(api['_core'], realm)

    def test_partial_startup_cleans_up_and_releases_core_even_if_stop_fails(self):
        calls = []

        class Core(object):
            def start(self):
                calls.append('start')
                raise RuntimeError('partial start')

            def stop(self):
                calls.append('stop')
                raise RuntimeError('partial cleanup')

        self.capture_log('Driftkings.Loader')
        api = source('../gui/mods/mod_driftkings.py', {
            'driftkings': package(), 'helpers': helpers(),
            'realm': module(CURRENT_REALM='CN'), 'driftkings.core': module(Core=Core)})
        api['init']()
        self.assertIsNone(api['_core'])
        api['fini']()
        api['init']()
        self.assertEqual(calls, ['start', 'stop', 'start', 'stop'])

    def test_development_only_eu_never_opens_production_transport(self):
        api = source('core/updater/lifecycle.py', {
            'realm': module(CURRENT_REALM='EU'),
            'driftkings': module(VERSION='0.1.10', DEVELOPMENT_ONLY=True)})
        service = api['LifecycleMixin']()
        service.active = False
        service._runtime_transport = True
        service.start()
        self.assertFalse(service.active)

    def test_common_test_does_not_start_production_updater(self):
        api = source('core/updater/lifecycle.py', {'realm': module(CURRENT_REALM='CT'),
                                                   'driftkings': package(ct=True), 'helpers': helpers(True)})
        service = api['LifecycleMixin']()
        service.active = False
        service._runtime_transport = True
        service.start()
        self.assertFalse(service.active)

    def test_manual_install_mismatched_version_and_missing_metadata_are_inert(self):
        def unexpected():
            self.fail('Invalid destination reached Core')
        for version in ('v.2.4.2.1 #1011', '', None, 'v.2.4.2.2 Common Test #1', 'v.2.4.2.2 #bad'):
            api = source('../gui/mods/mod_driftkings.py', {
                'driftkings': package(), 'helpers': module(getClientVersion=lambda: version),
                'realm': module(CURRENT_REALM='EU'), 'driftkings.core': module(Core=unexpected)})
            api['init']()
            api['fini']()
            self.assertIsNone(api['_core'])
        api = source('../gui/mods/mod_driftkings.py', {
            'realm': module(), 'driftkings.core': module(Core=unexpected)})
        api['init']()
        self.assertIsNone(api['_core'])

    def test_updater_stops_before_transport_or_crosses_the_boundary_once(self):
        class Boundary(Exception):
            pass

        def reached():
            raise Boundary()

        for realm, enabled in (('EU', True), ('NA', True), ('SEA', True), ('ASIA', True), ('CN', True),
                               ('CT', False), ('RU', False), ('LESTA', False), ('PT_RU', False),
                               ('UNKNOWN', False), ('', False), (None, False)):
            api = source('core/updater/lifecycle.py', {
                'driftkings': package(), 'realm': module(CURRENT_REALM=realm), 'helpers': helpers(),
                'driftkings.core.updater.https_transport': module(runtime_transport=reached)})
            service = api['LifecycleMixin']()
            service.active = False
            service._runtime_transport = True
            service.api = service.safe_spaces = object()
            if enabled:
                self.assertRaises(Boundary, service.start)
            else:
                service.start()
            self.assertFalse(service.active)

    def test_account_region_aliases_do_not_rewrite_stored_accounts(self):
        accounts = self.load('core.accounts')
        record = {'realm': 'SEA'}
        for realm, foreign in (('ASIA', False), ('NA', True), ('SEA', False), ('CN', True)):
            service = accounts.AccountService(None, None, None, lambda: [], realm)
            self.assertEqual(service.foreign(record), foreign)
            self.assertEqual(record, {'realm': 'SEA'})

    def test_dev_and_ct_packages_cannot_use_production_updates(self):
        accepts = self.load('regions').accepts
        for code in ('EU', 'NA', 'CN', 'SEA', 'ASIA'):
            self.assertTrue(accepts(package(dev=True), code, 'v.2.4.2.2 #1'))
            self.assertFalse(accepts(package(dev=True), code, 'v.2.4.2.2 #1', updates=True))
            self.assertFalse(accepts(package(ct=True), code, 'v.2.4.2.2 #1'))
        self.assertFalse(accepts(package(), 'CT', 'v.2.4.2.2 Common Test #1'))
        self.assertFalse(accepts(package(), 'EU', 'v.2.4.2.1 #1', updates=True))
