# -*- coding: utf-8 -*-
"""Aiming reticles: client globals are changed while enabled and always restored."""
import collections
import json
import math
import os
import re
import struct
from xml.etree import ElementTree

from support import Event, RuntimeTest, Settings, game_source, module, stub

ROOT = os.path.join(os.path.dirname(__file__), '..', '..', '..')
with open(os.path.join(ROOT, 'res', 'configs', 'driftkings', 'default', 'aiming_reticles.json'), 'rb') as stream:
    DEFAULTS = json.loads(stream.read().decode('utf-8-sig'))
MarkerInfo = collections.namedtuple('MarkerInfo', ('size', 'dualAccSize', 'position', 'direction', 'sizeOffset'))
ViewSettings = collections.namedtuple('ViewSettings', ('viewID', 'linkage', 'name', 'hasView'))
FlashSettings = collections.namedtuple('FlashSettings', ('alias', 'url', 'rootPath', 'initCallback'))
MODES = module(ARCADE='arcade', STRATEGIC='strategic', SNIPER='sniper', ARTY='arty')


class Marker(object):
    def __init__(self, kind, view, name, linkage, provider, active=False):
        self.name, self.linkage, self.view = name, linkage, view
        self.setDataProvider(kind, provider)

    def setDataProvider(self, kind, provider):
        self.kind, self.provider = kind, provider

    def getName(self):
        return self.name


class MarkerSet(tuple):
    def getViewSettings(self):
        return [module(hasView=bool(item), name='marker %d' % index) for index, item in enumerate(self)]


class NewMarkers(object):
    """An arcade and a sniper marker. The native container attaches the missing views."""
    def __init__(self, *attached):
        self.items = [module(hasView=name in attached, name=name + '-SERVER', viewID=view)
                      for view, name in enumerate(('arcade', 'sniper'), 1)]

    def getViewSettings(self):
        return self.items


class NativeFactory(object):
    """Stand-in for native selection, provider lookup and component reuse."""
    def __init__(self, info=None, vehicle=None, components=None):
        self._markersInfo, self._vehicleInfo, self._components = info, vehicle, components

    def create(self):
        if self._vehicleInfo.isSPG():
            return self._createSPGMarkers()
        if not getattr(self._vehicleInfo, 'variant', None):
            return self._createDefaultMarkers()
        kind = self._getMarkerType()
        return tuple(self._createMarker(self._vehicleInfo.component, view, kind, self._markersInfo.serverMarkerDataProvider,
                                        self._vehicleInfo.variant + '_' + view + '_MARKER_NAME')
                     for view in ('ARCADE', 'SNIPER'))

    def _createDefaultMarkers(self):
        return tuple(self._createMarker(Marker, view, self._getMarkerType(), self._markersInfo.serverMarkerDataProvider,
                                        view + '_GUN_MARKER_NAME') for view in ('ARCADE', 'SNIPER'))

    def _createSPGMarkers(self):
        kind = self._getMarkerType()
        return self._createArcadeMarker(kind, 'ARCADE_GUN_MARKER_NAME'), self._createSPGMarker(kind, 'SPG_GUN_MARKER_NAME')

    def _findMarker(self, name):
        return self._components.popComponent(name) if self._components is not None else None

    def _createMarker(self, cls, view, kind, provider, name, isActive=False):
        item = self._findMarker(name)
        if item is not None:
            item.setDataProvider(kind, provider)
            return item
        return cls(kind, view, name, self.linkages[name], provider, isActive)


class MarkerComponent(object):
    """Native marker state without its movie view."""
    def __init__(self, kind, view, name, linkage, provider, active=False):
        self._markerType, self._viewID, self._name, self._linkage = kind, view, name, linkage
        self._dataProvider, self._isActive, self._scale, self._view = provider, active, 1.0, None

    def getName(self):
        return self._name

    def getViewSettings(self):
        return ViewSettings(self._viewID, self._linkage, self._name, self._view is not None)

    def setScale(self, scale):
        self._scale = scale

    def setDataProvider(self, kind, provider):
        self._markerType, self._dataProvider = kind, provider

    def destroy(self):
        self._dataProvider = None


class Item(object):
    """An engine GUI component, as far as the texture marker uses one."""
    def __init__(self, text):
        self.text, self.children, self.position, self.visible = text, {}, [0, 0, 0], True

    def addChild(self, item, name):
        self.children[name] = item

    def addShader(self, shader, name):
        setattr(self, name, shader)


class Text(Item):
    """Engine text. It uses its default font in place of one that it cannot load."""
    fonts = ('driftkings_reticle.font',)
    _font = 'default_medium.font'

    @property
    def font(self):
        return self._font

    @font.setter
    def font(self, name):
        self._font = name if name in self.fonts else Text._font


class Screen(object):
    """The engine's GUI module. It keeps the components that the player could see."""
    Window, Text = Item, Text
    # Only its names are here: the engine ignores the colour and the opacity of a plain texture.
    Simple = module(eSizeMode=module(PIXEL='pixel size'), ePositionMode=module(CLIP='clip position'),
                    eMaterialFX=module(SOLID='solid', BLEND='blend'), eFilterType=module(LINEAR='linear'))

    def __init__(self):
        self.roots, self.size, self.error = [], (1920.0, 1080.0), None

    def addRoot(self, item):
        if self.error is not None:
            raise self.error
        self.roots.append(item)

    def delRoot(self, item):
        self.roots.remove(item)

    def screenResolution(self):
        return self.size

    MatrixShader = WorldToClipMP = staticmethod(lambda: module(target=None, eta=None))


class Rotator(object):
    """Native gun rotator: start reads the stored option, and a changed value asks the server."""
    def __init__(self, option, started=False):
        self.option, self._VehicleGunRotator__isStarted = option, started
        self._show, self.requests = False, []

    def start(self):
        self.showServerMarker = self.option()
        self._VehicleGunRotator__isStarted = True
        return 'native'

    def applySettings(self, diff):
        if 'useServerAim' in diff:
            self.showServerMarker = diff['useServerAim']
        return sorted(diff)

    @property
    def showServerMarker(self):
        return self._show

    @showServerMarker.setter
    def showServerMarker(self, value):
        if self._show != value:
            self._show = value
            self.requests.append(value)


class CrosshairPanelContainer(object):
    """Native container order: the movie is created, bound to Python, populated and then set up."""
    EXTERNAL_FLASH_SETTINGS = 'native'

    def __init__(self):
        self.log, self.movie, self.settings = [], None, self.EXTERNAL_FLASH_SETTINGS
        self.plugins = self._getPlugins()

    @property
    def flashObject(self):
        return self.movie

    def _getPlugins(self):
        return dict((name, name + ' plugin') for name in ('core', 'events', 'gunMarkersInvalidate', 'settings', 'ammo'))

    def createComponent(self, swf):
        self.log.append('create')

    def __configure(self):
        self.log.append('configure')

    def createExternalComponent(self):
        self.createComponent(swf=self.settings)
        self._populate()
        self.__configure()

    def _setSharedLayout(self):
        self.movie.as_setSharedLayout(1)

    def _populate(self):
        self.log.append('populate')
        self.movie.as_populate()
        self._setSharedLayout()
        self.as_setScaleS(2.0)
        self.as_setViewS(1, 1)
        self.as_setSizeS(1920, 1080)
        self.as_recreateDeviceS(0, 0)
        self.as_setZoomS('', 0)
        self.as_isFadedS(True)
        self.as_createGunMarkerS(1, 'GunMarkerUI', 'arcade-SERVER')
        self.as_destroyGunMarkerS('arcade-SERVER')
        self.movie.as_dispose()


def _forward(name):
    return lambda self, *args: getattr(self.movie, name)(*args)


for _name in ('as_setScale', 'as_setView', 'as_setSize', 'as_recreateDevice', 'as_setZoom', 'as_isFaded',
              'as_createGunMarker', 'as_destroyGunMarker'):
    setattr(CrosshairPanelContainer, _name + 'S', _forward(_name))


class Movie(object):
    """Offers exactly the methods that the reticle movie declares, with their argument counts."""
    with open(os.path.join(ROOT, 'flash_source', 'reticle', 'src', 'driftkings', 'reticle', 'ReticlePanel.as'),
              'rb') as _stream:
        METHODS = dict((name, len([item for item in arguments.split(',') if item.strip()])) for name, arguments in
                       re.findall(r'public function (as_\w+)\(([^)]*)\)', _stream.read().decode('utf-8')))

    def __init__(self, log):
        self.log = log

    def __getattr__(self, name):
        if name not in self.METHODS:
            raise AttributeError(name)

        def call(*args):
            if len(args) != self.METHODS[name]:
                raise TypeError(name)
            self.log.append((name,) + args)
        return call


class AimingReticlesTests(RuntimeTest):
    def setUp(self):
        super(AimingReticlesTests, self).setUp()
        self.data = dict(DEFAULTS, gunMarkerMinimumSize=18, percentCorrection=50)
        self.synced = True
        self.cache = module(isSynced=lambda: self.synced, onSyncCompleted=Event())
        self.account = {'useServerAim': False, 'volume': 42}
        self.writes = []
        self.core = module(getSetting=self.account.get, isChangesConfirmed=False,
                           applySettings=self.account.update, applyStorages=self.writes.append,
                           confirmChanges=self.writes.append, clearStorages=lambda: self.writes.append('clear'))
        self.playing = False
        self.rotator = Rotator(lambda: self.account['useServerAim'])
        self.info = module(isServerMarkerActivated=True, isClientMarkerActivated=True,
                           serverMarkerDataProvider=object(), clientMarkerDataProvider=object())
        self.constants = stub('aih_constants', GUN_MARKER_MIN_SIZE=32, CTRL_MODE_NAME=MODES)
        self.factory = stub('gm_factory', _GUN_MARKER_LINKAGES={'native': 'linkage'})
        self.service = Settings(self.data)
        self.listeners = []
        self.service.onModSettingsChanged = module(connect=lambda handler, section: self.listeners.append(handler),
                                                   disconnect=self.listeners.remove)
        self.service.affects = lambda changes, *keys: any(key in changes for key in keys)
        self.api, self.hooks = game_source('battle/aiming_reticles.py', {
            'driftkings.settings.service': module(settings_service=self.service, affects=self.service.affects),
            'aih_constants': self.constants,
            'driftkings.game_constants': self.constants,
            'driftkings.flash.battle.aiming_reticles': module(
                CUSTOM_GUN_MARKER_LINKAGES={'server': 'custom'},
                get_linkages=lambda: self.factory._GUN_MARKER_LINKAGES,
                set_linkages=lambda value: setattr(self.factory, '_GUN_MARKER_LINKAGES', value),
                set_state=lambda state: None),
            'gui.Scaleform.daapi.view.battle.shared.crosshair': stub('crosshair', gm_factory=self.factory),
            'helpers': module(dependency=module(instance=lambda key: self.cache if key == 'cache' else self.core,
                                                DependencyError=LookupError)),
            'skeletons.account_helpers.settings_core': module(ISettingsCache='cache', ISettingsCore='core'),
            'BattleReplay': module(isPlaying=lambda: self.playing),
            'BigWorld': module(player=lambda: module(gunRotator=self.rotator)),
            'gui.battle_control.controllers.crosshair_proxy': module(GunMarkersSetInfo=lambda: self.info),
        }, real=('driftkings._constants',))
        self.reticle = self.api['reticle']
        self.variants = ('DUAL_GUN', 'TWIN_GUN', 'ACCURACY_GUN', 'CHARGE_GUN', 'LOW_CHARGE_SHOT_GUN',
                         'AUXILIARY_ROCKET_LAUNCHER_GUN')
        names = [variant + '_' + view + '_MARKER_NAME' for variant in self.variants for view in ('ARCADE', 'SNIPER')]
        names.extend(('ARCADE_GUN_MARKER_NAME', 'SNIPER_GUN_MARKER_NAME', 'SPG_GUN_MARKER_NAME'))
        constants = stub('MarkerNames', **dict((name, name) for name in names))
        self.linkages = dict((name, name + '_UI') for name in names)
        native = module(_ControlMarkersFactory=NativeFactory, _GUN_MARKER_LINKAGES=self.linkages)
        self.screen = Screen()

        class Matrix(object):
            def setTranslate(self, place):
                self.place = place
        flash, hooks = game_source('flash/battle/aiming_reticles.py', {
            'GUI': self.screen,
            'Math': module(Matrix=Matrix, Vector3=lambda *values: values),
            'constants': module(SERVER_TICK_LENGTH=0.1),
            'aih_constants': self.constants,
            'gui.Scaleform.daapi.view.battle.shared.crosshair.gm_factory': native,
            'gui.Scaleform.daapi.view.battle.shared.crosshair.gm_components': module(
                GunMarkerComponent=MarkerComponent, GunMarkersComponents=MarkerSet),
            'gui.Scaleform.daapi.view.battle.shared.crosshair': module(
                gm_factory=native, CrosshairPanelContainer=CrosshairPanelContainer),
            'gui.Scaleform.daapi.view.battle.shared.crosshair.settings': module(
                CROSSHAIR_ITEM_PATH_FORMAT='_level0.root.main.{}', CROSSHAIR_RADIUS_MC_NAME='radiusMC'),
            'gui.battle_control.battle_constants': module(
                CROSSHAIR_VIEW_ID=module(ARCADE=1, SNIPER=2, STRATEGIC=3)),
            'gui.Scaleform.daapi.view.external_components': module(ExternalFlashSettings=FlashSettings),
            'gui.Scaleform.genConsts.GUN_MARKER_VIEW_CONSTANTS': module(GUN_MARKER_VIEW_CONSTANTS=constants),
            'driftkings.game_constants': self.constants,
        })
        self.linkages.update(flash['CUSTOM_GUN_MARKER_LINKAGES'])
        self.flash, self.flashHooks = flash, hooks
        flash['set_state'](self.reticle)
        self.initPage = hooks.get('SharedPage', '__init__')
        self.reticle.start()
        self.addCleanup(self.reticle.stop)

    def test_start_applies_size_and_correction_then_stop_restores_them(self):
        self.assertEqual(self.constants.GUN_MARKER_MIN_SIZE, 18)
        self.assertAlmostEqual(self.reticle.reticleScaleFactor, 1.355)
        self.reticle.stop()
        self.assertEqual(self.constants.GUN_MARKER_MIN_SIZE, 32)
        self.assertEqual((self.reticle.reticleScaleFactor, self.reticle.showClientAndServerReticle), (1, False))
        self.assertEqual(self.factory._GUN_MARKER_LINKAGES, {'native': 'linkage'})

    def test_disabling_the_module_restores_native_values(self):
        self.data['enabled'] = False
        self.reticle.onModSettingsChanged('aiming_reticles', {'enabled': False})
        self.assertEqual((self.constants.GUN_MARKER_MIN_SIZE, self.reticle.reticleScaleFactor), (32, 1))

    def test_a_change_only_updates_its_own_option(self):
        self.data.update(gunMarkerMinimumSize=24, percentCorrection=0)
        self.reticle.onModSettingsChanged('aiming_reticles', {'gunMarkerMinimumSize': 24})
        self.assertEqual(self.constants.GUN_MARKER_MIN_SIZE, 24)
        self.assertAlmostEqual(self.reticle.reticleScaleFactor, 1.355)

    def change(self, **changes):
        self.data.update(changes)
        self.reticle.onModSettingsChanged('aiming_reticles', changes)

    def openPage(self):
        page = module(_external=[])
        self.initPage(lambda *args: None, page)
        self.assertEqual(len(page._external), int(self.reticle.showClientAndServerReticle))
        return bool(page._external)

    def assertAccount(self, enabled):
        self.assertEqual(self.account, {'useServerAim': enabled, 'volume': 42})
        self.assertFalse(self.core.isChangesConfirmed)
        self.assertEqual(self.writes, [])

    def test_beta_works_without_the_native_option_and_never_writes_it(self):
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        self.assertAccount(False)
        self.assertGreater(len(self.factory._GUN_MARKER_LINKAGES), 1)

    def test_server_reticle_adds_linkages_only_with_beta(self):
        self.account['useServerAim'] = True
        self.assertFalse(self.openPage())
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        self.assertIn('native', self.factory._GUN_MARKER_LINKAGES)
        self.assertGreater(len(self.factory._GUN_MARKER_LINKAGES), 1)
        self.change(showClientAndServerReticleBeta=False)
        self.assertFalse(self.openPage())
        self.assertAccount(True)
        self.assertEqual(self.factory._GUN_MARKER_LINKAGES, {'native': 'linkage'})

    def test_unsynced_account_neither_blocks_the_page_nor_adds_callbacks(self):
        self.synced = False
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        self.assertEqual(self.cache.onSyncCompleted.handlers, [])
        self.assertAccount(False)

    def test_missing_cache_preserves_profile(self):
        self.cache = None
        self.change(showClientAndServerReticleBeta=True)
        profile = dict(self.data)
        self.assertTrue(self.openPage())
        self.change(showClientAndServerReticleBeta=False)
        self.assertFalse(self.openPage())
        self.assertEqual(self.data, dict(profile, showClientAndServerReticleBeta=False))
        self.assertAccount(False)

    def test_cleanup_before_sync_cannot_change_next_account(self):
        self.synced = False
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        old = self.cache
        self.change(enabled=False)
        self.reticle.stop()
        self.reticle.stop()
        self.assertEqual(self.listeners, [])
        self.cache = module(isSynced=lambda: True, onSyncCompleted=Event())
        self.account = {'useServerAim': False, 'volume': 42}
        self.core.getSetting = self.account.get
        self.data['enabled'] = True
        self.reticle.start()
        self.reticle.start()
        self.assertEqual(len(self.listeners), 1)
        old.onSyncCompleted()
        self.assertEqual(old.onSyncCompleted.handlers, [])
        self.assertFalse(self.reticle.showClientAndServerReticle)
        self.assertAccount(False)

    def test_native_choice_does_not_decide_the_server_reticle(self):
        self.change(showClientAndServerReticleBeta=True)
        for choice in (True, False, True):
            self.account['useServerAim'] = choice
            self.assertTrue(self.openPage())
            self.assertAccount(choice)
        self.assertEqual(self.cache.onSyncCompleted.handlers, [])

    def test_unregistered_settings_service_leaves_server_aim_untouched(self):
        def unavailable(key):
            raise LookupError(key)
        self.enableBeta()
        self.startRotator()
        self.api['dependency'].instance = unavailable
        self.change(showClientAndServerReticleBeta=False)
        self.assertEqual(self.rotator.requests, [True])
        self.assertAccount(False)

    def test_player_changes_survive_beta_and_module_deactivation(self):
        self.account['useServerAim'] = True
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        self.account['useServerAim'] = False
        self.change(showClientAndServerReticleBeta=False)
        self.assertAccount(False)
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        self.account['useServerAim'] = True
        self.change(enabled=False)
        self.assertFalse(self.openPage())
        self.reticle.stop()
        self.assertAccount(True)

    def startRotator(self):
        return self.hooks.get('VehicleGunRotator', 'start')(Rotator.start, self.rotator)

    def test_rotator_start_asks_for_server_aim_only_with_beta(self):
        self.assertEqual(self.startRotator(), 'native')
        self.assertEqual(self.rotator.requests, [])
        self.enableBeta()
        self.rotator = Rotator(lambda: self.account['useServerAim'])
        self.assertEqual(self.startRotator(), 'native')
        self.assertEqual(self.rotator.requests, [True])
        self.assertAccount(False)

    def test_page_opened_after_the_rotator_started_asks_for_server_aim(self):
        self.startRotator()
        self.enableBeta()
        self.assertEqual(self.rotator.requests, [True])

    def test_rotator_outside_the_arena_is_not_asked(self):
        self.enableBeta()
        self.hooks.get('VehicleGunRotator', 'start')(lambda rotator: None, self.rotator)
        self.assertEqual(self.rotator.requests, [])
        self.rotator = None
        self.assertTrue(self.openPage())

    def test_releasing_the_reticle_restores_the_players_choice(self):
        for choice, expected in ((False, [True, False]), (True, [True])):
            self.account['useServerAim'] = choice
            self.rotator = Rotator(lambda: self.account['useServerAim'])
            self.change(showClientAndServerReticleBeta=True)
            self.assertTrue(self.openPage())
            self.startRotator()
            self.change(showClientAndServerReticleBeta=False)
            self.assertEqual(self.rotator.requests, expected)
            self.assertAccount(choice)

    def test_unreadable_choice_is_never_guessed(self):
        self.account['useServerAim'] = True
        self.startRotator()
        self.synced = False
        self.assertFalse(self.openPage())
        self.assertEqual(self.rotator.requests, [True])

    def test_closing_the_page_leaves_the_rotator_to_the_game(self):
        self.enableBeta()
        self.startRotator()
        page = module(_external=[])
        self.initPage(lambda *args: None, page)
        self.flashHooks.get('SharedPage', '_dispose')(lambda owner: None, page)
        self.assertFalse(self.reticle.showClientAndServerReticle)
        self.assertEqual(self.rotator.requests, [True])

    def test_option_changed_in_battle_waits_until_the_reticle_is_released(self):
        apply = self.hooks.get('VehicleGunRotator', 'applySettings')
        self.enableBeta()
        self.startRotator()
        self.assertEqual(apply(Rotator.applySettings, self.rotator, {'useServerAim': False, 'other': 1}), ['other'])
        self.assertEqual(self.rotator.requests, [True])
        self.change(showClientAndServerReticleBeta=False)
        self.assertEqual(apply(Rotator.applySettings, self.rotator, {'useServerAim': True}), ['useServerAim'])
        self.assertEqual(self.rotator.requests, [True, False, True])

    def test_arena_uses_server_aim_with_beta_but_never_in_replays(self):
        use = self.hooks.get('gun_marker_ctrl', 'useServerGunMarker')
        self.assertEqual([use(lambda: value) for value in (0, 1)], [0, 1])
        self.enableBeta()
        self.assertTrue(use(lambda: 0))
        self.playing = True
        self.assertFalse(use(lambda: False))
        self.startRotator()
        self.assertEqual(self.rotator.requests, [])

    def test_replay_keeps_only_the_server_size_while_both_are_shown(self):
        writer = self.hooks.get('_DefaultGunMarkerController', '_replayWriter')
        types = self.constants.GUN_MARKER_TYPE
        def record(serverAim):
            sizes = []
            for kind in (types.CLIENT, types.SERVER):
                writer(lambda marker, replay: sizes.append, module(_gunMarkerType=kind),
                       module(isServerAim=serverAim))(kind)
            return sizes
        self.assertEqual(record(True), [types.CLIENT, types.SERVER])
        self.enableBeta()
        self.assertEqual(record(True), [types.SERVER])
        self.assertEqual(record(False), [types.CLIENT, types.SERVER])

    def test_second_accuracy_circle_stays_on_the_client_reticle(self):
        check = self.hooks.get('_ControlMarkersFactory', '_hasDualAccuracyMarkers')
        types = self.constants.GUN_MARKER_TYPE
        def vehicle(player, dual):
            return module(isPlayerVehicle=lambda: player, hasDualAccuracy=lambda: dual)
        client = module(_getMarkerType=lambda: types.CLIENT, _vehicleInfo=vehicle(True, True))
        server = module(_getMarkerType=lambda: types.SERVER, _vehicleInfo=vehicle(True, True))
        self.assertEqual(check(lambda factory: 'native', client), 'native')
        self.enableBeta()
        self.assertTrue(check(lambda factory: False, client))
        self.assertEqual(check(lambda factory: 'native', server), 'native')
        for player, dual in ((False, True), (True, False)):
            client._vehicleInfo = vehicle(player, dual)
            self.assertFalse(check(lambda factory: True, client))
        self.playing = True
        self.assertEqual(check(lambda factory: 'native', client), 'native')

    def test_replay_does_not_require_or_write_native_preference(self):
        self.playing = True
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())
        self.assertAccount(False)

    def enableBeta(self):
        self.change(showClientAndServerReticleBeta=True)
        self.assertTrue(self.openPage())

    def test_native_rotator_and_arena_methods_are_not_replaced(self):
        # Structural guard. The portable hook recorder does not install property setters.
        self.assertNotIn('new_VehicleGunRotator_clientMode_setter', self.api)
        for target, name in (('VehicleGunRotator', 'clientMode'),
                             ('VehicleGunRotator', 'setShotPosition'),
                             ('VehicleGunRotator', 'updateRotationAndGunMarker'),
                             ('AvatarInputHandler', '_AvatarInputHandler__onArenaStarted'),
                             ('AvatarInputHandler', 'showServerGunMarker'),
                             ('AvatarInputHandler', 'showClientGunMarkers')):
            self.assertNotIn((target, name), self.hooks.overrides)

    def simulateArena(self, server):
        # Native ordering: control, server choice, default client flag, final client choice.
        flags = self.constants.GUN_MARKER_FLAG
        calls = []
        def native(ctrl, value, bit):
            calls.append((value, bit))
            if bit == flags.SERVER_MODE_ENABLED:
                self.info.isServerMarkerActivated = value
            if bit == flags.CLIENT_MODE_ENABLED:
                self.info.isClientMarkerActivated = value
            return 'native'
        update = self.hooks.get('_GunControlMode', 'setGunMarkerFlag')
        for value, bit in ((True, flags.CONTROL_ENABLED), (server, flags.SERVER_MODE_ENABLED),
                           (not server, flags.CLIENT_MODE_ENABLED), (False, flags.CLIENT_MODE_ENABLED)):
            self.assertEqual(update(native, None, value, bit), 'native')
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[:2], [(True, flags.CONTROL_ENABLED), (server, flags.SERVER_MODE_ENABLED)])
        return [value for value, bit in calls[2:]]

    def test_beta_preserves_server_decision_and_adds_only_client_visibility(self):
        self.enableBeta()
        for server in (True, False, True):
            self.assertEqual(self.simulateArena(server), [True, server])
        self.assertAccount(False)

    def test_disabled_module_and_playback_leave_flags_native(self):
        self.assertEqual(self.simulateArena(True), [False, False])
        self.enableBeta()
        self.playing = True
        self.assertEqual(self.simulateArena(True), [False, False])
        self.playing = False
        self.change(enabled=False)
        self.assertEqual(self.simulateArena(True), [False, False])

    def test_missing_server_source_removes_secondary_views_and_restores_native_selection(self):
        self.enableBeta()
        factory = self.flash['_CustomServerControlMarkersFactory']()
        factory._markersInfo = self.info
        factory._vehicleInfo = module(isSPG=lambda: False, isDualGunVehicle=lambda: False,
                                      isTwinGunVehicle=lambda: False)
        factory._createDefaultMarkers = lambda: ('arcade', 'sniper')
        select = self.hooks.get('_ControlMarkersFactory', '_getMarkerType')
        def native(instance):
            return 'native'
        for key in ('isServerMarkerActivated', 'isClientMarkerActivated', 'serverMarkerDataProvider',
                    'clientMarkerDataProvider'):
            value = getattr(self.info, key)
            setattr(self.info, key, None)
            self.assertEqual(factory.create(False), ())
            self.assertEqual(select(native, factory), 'native')
            setattr(self.info, key, value)
        self.assertEqual(factory.create(False), ('arcade', 'sniper'))
        self.assertEqual(select(native, factory), self.constants.GUN_MARKER_TYPE.CLIENT)
        self.playing = True
        self.assertEqual(factory.create(False), ())
        self.assertEqual(select(native, factory), 'native')

    def test_repeated_page_setup_and_teardown_keep_one_owner(self):
        self.account['useServerAim'] = True
        self.change(showClientAndServerReticleBeta=True)
        for unused in range(2):
            page = module(_external=[])
            for attempt in range(2):
                self.initPage(lambda *args: None, page)
            self.assertEqual(len(page._external), 1)
            self.assertEqual(page._external[0].customSettings, self.reticle.customServerReticleSettings)
            self.assertEqual(len(self.listeners), 1)
            dispose = self.flashHooks.get('SharedPage', '_dispose')
            closed = []
            dispose(lambda owner: closed.append(owner._external.pop()), page)
            self.assertEqual(len(closed), 1)
            self.assertFalse(self.reticle.showClientAndServerReticle)
            self.assertEqual(self.factory._GUN_MARKER_LINKAGES, {'native': 'linkage'})
        self.assertAccount(True)

    def variantFactory(self, variant, components=None):
        vehicle = module(variant=variant, isSPG=lambda: False, component=Marker)
        factory = self.flash['_CustomServerControlMarkersFactory'](self.info, vehicle, components)
        factory.linkages = self.linkages
        return factory

    def test_native_variants_use_their_own_server_linkages(self):
        self.enableBeta()
        for variant in self.variants:
            markers = self.variantFactory(variant).create(False)
            self.assertEqual(len(markers), 2)
            for marker, view in zip(markers, ('ARCADE', 'SNIPER')):
                name = variant + '_' + view + '_MARKER_NAME'
                self.assertEqual(marker.getName(), name + '-SERVER')
                self.assertEqual(marker.linkage, self.linkages[name])
                self.assertEqual(marker.kind, self.constants.GUN_MARKER_TYPE.SERVER)
                self.assertIs(marker.provider, self.info.serverMarkerDataProvider)

    def test_standard_server_pair_does_not_duplicate_client_dual_accuracy(self):
        self.enableBeta()
        factory = self.variantFactory(None)
        self.info.dualAccMarkerDataProvider = object()
        pair = factory.create(False)
        self.assertEqual([item.name for item in pair], ['ARCADE_GUN_MARKER_NAME-SERVER',
                                                       'SNIPER_GUN_MARKER_NAME-SERVER'])
        for item in pair:
            self.assertIs(item.provider, self.info.serverMarkerDataProvider)

    def test_missing_component_or_incompatible_linkage_skips_secondary_pair(self):
        self.enableBeta()
        factory = self.variantFactory('LOW_CHARGE_SHOT_GUN')
        factory._vehicleInfo.component = None
        self.assertEqual(factory.create(False), ())
        factory._vehicleInfo.component = Marker
        self.linkages['LOW_CHARGE_SHOT_GUN_ARCADE_MARKER_NAME-SERVER'] = 'other'
        self.assertEqual(factory.create(False), ())

    def test_variant_requires_beta_and_available_native_info(self):
        factory = self.variantFactory('AUXILIARY_ROCKET_LAUNCHER_GUN')
        self.assertFalse(self.openPage())
        self.assertEqual(factory.create(False), ())
        self.enableBeta()
        factory._markersInfo = None
        self.assertEqual(factory.create(False), ())
        factory._markersInfo = self.info
        self.assertEqual(len(factory.create(False)), 2)
        self.change(enabled=False)
        self.assertEqual(factory.create(False), ())
        self.assertAccount(False)

    def test_flash_rejection_clears_partial_views_and_allows_retry(self):
        self.enableBeta()
        container = self.flash['GetCustomServerCrosshair']({}, False)
        changes = []
        container._CrosshairPanelContainer__clearGunMarkers = lambda: changes.append('clear')
        container._CrosshairPanelContainer__setGunMarkers = changes.append
        container.as_destroyGunMarkerS = lambda name: changes.append(('destroy', name))
        container._installMarkers(MarkerSet(('arcade', None)))
        # The native cleanup skips a marker without a view, so the drawn one goes first.
        self.assertEqual(changes, [('arcade', None), ('destroy', 'marker 1'), 'clear', ()])
        container._installMarkers(MarkerSet(('arcade', 'sniper')))
        self.assertEqual(changes[-1], ('arcade', 'sniper'))
        self.assertEqual(changes.count('clear'), 1)

    def markerContainer(self, style=0, members=(), error=None):
        """A server container whose movie holds the given members. The engine rejects the first marker on error."""
        self.enableBeta()
        container = self.flash['getServerCrosshairs'](dict(style=style), False)[0]
        log = []

        def attach(markers):
            log.append('attach')
            for item in markers.getViewSettings():
                if not item.hasView and error is not None:
                    raise error
                item.hasView = True
        container._CrosshairPanelContainer__setGunMarkers = attach
        container._CrosshairPanelContainer__clearGunMarkers = lambda: log.append('clear')
        container.as_destroyGunMarkerS = lambda name: log.append('destroy ' + name)
        container.getMember = lambda path: path in members
        container.EXTERNAL_FLASH_SETTINGS = FlashSettings(None, 'movie.swf', None, None)
        self.flash['GunMarkersComponents'] = lambda markers: NewMarkers('arcade', 'sniper')
        self.flash['LOG'] = module(info=lambda text, *args: log.append(text % args),
                                   warning=lambda text, *args: log.append(text % args),
                                   exception=lambda text: log.append('exception'))
        return container, log

    def test_marker_check_reports_the_lookup_and_the_engine_result(self):
        root = '_level0.root.main.'
        container, log = self.markerContainer(style=0, members=(
            root + 'arcade-SERVER', root + 'arcade-SERVER.radiusMC', 'root.main.sniper-SERVER'))
        container._installMarkers(NewMarkers())
        self.assertEqual(log, [
            'attach',
            'Marker check: movie=movie.swf style=0 mode=arcade path=' + root + 'arcade-SERVER marker=found '
            'radiusMC=found WGCrosshairFlash=accepted',
            'Marker check: movie=movie.swf style=0 mode=sniper path=' + root + 'sniper-SERVER '
            'marker=found without _level0 radiusMC=missing WGCrosshairFlash=accepted'])

    def test_marker_check_runs_before_a_rejected_marker_is_removed(self):
        path = '_level0.root.main.arcade-SERVER'
        error = TypeError("gunMarkerPath='%s'" % path)
        container, log = self.markerContainer(members=(path,), error=error)
        container._installMarkers(NewMarkers())
        self.assertEqual(log, [
            'attach', 'exception',
            'Marker check: movie=movie.swf style=0 mode=arcade path=' + path + ' marker=found radiusMC=missing '
            'WGCrosshairFlash=rejected',
            'Marker check: movie=movie.swf style=0 mode=sniper path=_level0.root.main.sniper-SERVER marker=missing '
            'radiusMC=missing WGCrosshairFlash=no result',
            'destroy arcade-SERVER', 'destroy sniper-SERVER', 'clear', 'attach'])

    def test_marker_check_skips_reused_markers_and_never_breaks_the_reticle(self):
        container, log = self.markerContainer()
        container._installMarkers(NewMarkers('arcade', 'sniper'))
        self.assertEqual(log, ['attach'])

        def fail(path):
            raise RuntimeError('lookup')
        container.getMember = fail
        markers = NewMarkers()
        container._installMarkers(markers)
        self.assertTrue(all(item.hasView for item in markers.items))
        self.assertEqual([line[:19] for line in log], ['attach', 'attach', 'Marker check failed'])

    def test_unknown_or_missing_variant_never_uses_generic_server_views(self):
        self.enableBeta()
        self.assertEqual(self.variantFactory('UNKNOWN').create(False), ())
        key = 'CHARGE_GUN_SNIPER_MARKER_NAME-SERVER'
        linkage = self.linkages.pop(key)
        self.assertEqual(self.variantFactory('CHARGE_GUN').create(False), ())
        self.linkages[key] = linkage
        self.assertEqual(len(self.variantFactory('CHARGE_GUN').create(False)), 2)

    def test_reuse_transfers_only_complete_server_pairs(self):
        self.enableBeta()
        variant = 'ACCURACY_GUN'
        pair = self.variantFactory(variant).create(False)
        previous = dict((item.getName(), item) for item in pair)
        components = module(getComponentByName=previous.get, popComponent=lambda key: previous.pop(key, None))
        key = 'ACCURACY_GUN_SNIPER_MARKER_NAME-SERVER'
        linkage = self.linkages.pop(key)
        self.assertEqual(self.variantFactory(variant, components).create(False), ())
        self.assertEqual(len(previous), 2)
        self.linkages[key] = linkage
        self.info.serverMarkerDataProvider = object()
        self.assertEqual(self.variantFactory(variant, components).create(False), pair)
        self.assertEqual(previous, {})
        for item in pair:
            self.assertIs(item.provider, self.info.serverMarkerDataProvider)

    def test_strategic_view_requires_native_spg_providers(self):
        self.enableBeta()
        factory = self.flash['_CustomServerControlMarkersFactory']()
        factory._markersInfo = self.info
        factory._vehicleInfo = module(isSPG=lambda: True)
        factory._createArcadeMarker = lambda kind, name: 'arcade'
        factory._createSPGMarker = lambda kind, name: 'strategic'
        self.info.clientSPGMarkerDataProvider = object()
        self.info.serverSPGMarkerDataProvider = None
        self.assertEqual(factory.create(True), ('arcade',))
        self.info.serverSPGMarkerDataProvider = object()
        self.assertEqual(factory.create(False), ('arcade',))
        self.assertEqual(factory.create(True), ('arcade', 'strategic'))

    def crosshairs(self, spg=False, **changes):
        self.change(showClientAndServerReticleBeta=True, showServerSpgStrategicReticle=spg, **changes)
        page = module(_external=['native'])
        self.initPage(lambda *args: None, page)
        self.assertEqual(page._external[0], 'native')
        return page._external[1:]

    def test_native_style_is_the_default_and_the_fallback(self):
        self.assertEqual(DEFAULTS['serverReticleStyle'], 0)
        native, textures = self.flash['CustomCrosshairContainer'], self.flash['TextureCrosshairContainer']
        for style in (0, -1, 7):
            containers = self.crosshairs(spg=True, serverReticleStyle=style)
            self.assertEqual([type(item) for item in containers], [native], style)
            self.assertTrue(containers[0].enableSpgStrategicReticle)
            self.assertEqual(containers[0].settings, 'native')
        for style in range(1, 7):
            self.assertEqual([type(item) for item in self.crosshairs(serverReticleStyle=style)], [textures], style)

    def test_artwork_keeps_the_native_marker_in_the_strategic_view(self):
        artwork, strategic = self.crosshairs(spg=True, serverReticleStyle=2)
        self.assertIs(type(strategic), self.flash['CustomCrosshairContainer'])
        self.assertFalse(artwork.enableSpgStrategicReticle)
        self.info.clientSPGMarkerDataProvider = self.info.serverSPGMarkerDataProvider = object()
        NativeFactory.linkages = self.linkages
        self.addCleanup(delattr, NativeFactory, 'linkages')
        NativeFactory._createArcadeMarker = lambda factory, kind, name: factory._createMarker(
            Marker, 'ARCADE', kind, factory._markersInfo.serverMarkerDataProvider, name)
        NativeFactory._createSPGMarker = lambda factory, kind, name: factory._createMarker(
            Marker, 'STRATEGIC', kind, factory._markersInfo.serverSPGMarkerDataProvider, name)
        self.addCleanup(delattr, NativeFactory, '_createArcadeMarker')
        self.addCleanup(delattr, NativeFactory, '_createSPGMarker')

        def views(container, spg):
            vehicle = module(isSPG=lambda: spg)
            return [getattr(item, '_viewID', None) or item.view
                    for item in container.createMarkers(self.info, vehicle, container.enableSpgStrategicReticle)]
        self.assertEqual((views(artwork, True), views(strategic, True)), (['ARCADE'], ['STRATEGIC']))
        self.assertEqual((views(artwork, False), views(strategic, False)), (['ARCADE', 'SNIPER'], []))
        self.info.serverSPGMarkerDataProvider = None
        self.assertEqual((views(artwork, True), views(strategic, True)), (['ARCADE'], []))

    def test_artwork_movie_is_ready_before_markers_and_gets_only_its_own_methods(self):
        artwork, = self.crosshairs(serverReticleStyle=3, serverReticleColor='#FF8000', serverReticleSize=150,
                                   serverReticleAimingCircleOpacity=40, serverReticleGunMarkerOpacity=80)
        self.assertEqual(artwork.settings, ('driftkingsServerReticle', 'driftkingsreticle.swf', 'root.main', None))
        self.assertEqual(sorted(artwork.plugins), ['core', 'events', 'gunMarkersInvalidate'])
        artwork.movie = Movie(artwork.log)
        artwork.createExternalComponent()
        self.assertEqual(artwork.log, [
            'create', 'configure', ('as_setStyle', 2, 0xFF8000, 1.5, 0.4, 0.8), 'populate', ('as_populate',),
            ('as_setScale', 2.0), ('as_isFaded', True), ('as_createGunMarker', 1, 'GunMarkerUI', 'arcade-SERVER'),
            ('as_destroyGunMarker', 'arcade-SERVER'), ('as_dispose',), 'configure'])

    def test_client_can_reach_each_marker_by_name(self):
        # The client looks up root.main.<marker>.radiusMC. A marker in a plain Sprite is not found.
        def source(name):
            path = os.path.join(ROOT, 'flash_source', 'reticle', 'src', 'driftkings', 'reticle', name + '.as')
            with open(path, 'rb') as stream:
                return stream.read().decode('utf-8')
        panel, marker = source('ReticlePanel'), source('ServerReticle')
        self.assertIn('public dynamic class ReticlePanel extends MovieClip', panel)
        self.assertIn('this[name] = marker;', panel)
        self.assertIn('public class ServerReticle extends MovieClip', marker)
        self.assertIn('public var radiusMC:MovieClip', marker)

    def textureMarkers(self, **changes):
        """The arcade and sniper markers of the diamond, or of the given style, from their own factory."""
        self.enableBeta()
        self.change(**dict({'serverReticleStyle': 4}, **changes))
        NativeFactory.linkages = self.linkages
        self.addCleanup(delattr, NativeFactory, 'linkages')
        self.flash['GUN_MARKER_TYPE'] = module(CLIENT=1, SERVER=2)
        self.crosshair = module(onGunMarkerStateChanged=Event())
        marker = self.flash['TextureGunMarker']
        marker.sessionProvider = module(shared=module(crosshair=self.crosshair))
        marker.serverState = (module(size=0.0), ())
        self.log = []
        self.flash['LOG'] = module(info=lambda text, *args: self.log.append(text % args), exception=self.log.append)
        self.info.serverMarkerDataProvider = module(positionMatrixProvider='server position')
        return self.newMarkers()

    def newMarkers(self):
        marker = self.flash['TextureGunMarker']
        created = self.flash['_createTextureComponents'](self.info, module(isSPG=lambda: False), False)
        self.assertEqual([type(item) for item in created], [marker, marker])
        # With a view already present, the native container adds nothing to the movie.
        self.assertTrue(all(item.getViewSettings().hasView for item in created))
        return created

    def serverSize(self, size, kind=2):
        self.crosshair.onGunMarkerStateChanged(kind, module(size=size), ())

    def pieces(self):
        """Distance in pixels from the aim to each piece on the only visible window."""
        window, = [item for item in self.screen.roots if item.visible]
        width, height = self.screen.size
        places = dict((name, item.mover.target.place) for name, item in window.children.items())
        return dict((name, (round(x * width / 2, 3), round(y * height / 2, 3))) for name, (x, y, _) in places.items())

    def test_texture_marker_follows_the_server_size_without_a_second_correction(self):
        arcade, sniper = self.textureMarkers()
        self.assertNotEqual(self.reticle.reticleScaleFactor, 1)
        arcade.setShown(True)
        arcade.setActive(True)
        window, = self.screen.roots
        self.assertFalse(window.visible)  # Nothing to show before the first server size.
        self.assertEqual(window.mover.target.target, 'server position')
        self.assertTrue(window.mover.target.onlyFront)
        self.serverSize(300.0, kind=1)
        self.assertFalse(window.visible)  # The client reticle's size is not for this marker.
        for size, distance in ((60.0, 59.1), (90.0, 84.9), (5000.0, 936.3), (3.0, 22.98)):
            self.serverSize(size)
            self.assertEqual(self.pieces(), {'top': (0, distance), 'right': (distance, 0), 'bottom': (0, -distance),
                                             'left': (-distance, 0), 'centre': (0, 0)})
        self.assertEqual(window.children['top'].mover.eta, 0.1)
        self.assertEqual(self.log, [
            'Texture marker created: mode=ARCADE open=1 style=4 colour=#35E0F2 size=120% '
            'circle=50% marker=50%',
            'Texture marker size: mode=ARCADE size=60.0 radius=51.6 screen=1920x1080 scale=1.0 correction=1.355'])

    def test_texture_marker_matches_the_native_circle_measured_in_game(self):
        arcade, sniper = self.textureMarkers()
        sniper.setShown(True)
        sniper.setActive(True)
        # Aim closed, sniper x16, 2560x1440: T-34 on EU #1011 and Tiger I on NA #1012.
        for size, circle in ((87.5, 75.5), (89.4, 77.0)):
            self.serverSize(size)
            self.assertAlmostEqual(self.pieces()['top'][1] - 7.5, circle, delta=0.5)

    def test_texture_marker_uses_the_options_of_the_panel(self):
        arcade, sniper = self.textureMarkers(serverReticleColor='#CD00F4', serverReticleAimingCircleOpacity=40,
                                             serverReticleGunMarkerOpacity=100)
        arcade.setShown(True)
        arcade.setActive(True)
        items = self.screen.roots[0].children
        for name in ('top', 'right', 'bottom', 'left'):
            self.assertEqual(items[name].colour, (205.0, 0.0, 244.0, self.flash['_textOpacity'](40)))
        self.assertEqual(items['centre'].colour, (205.0, 0.0, 244.0, 255.0))
        self.assertEqual(dict((name, item.text) for name, item in items.items()),
                         {'top': 'P', 'right': 'P', 'bottom': 'P', 'left': 'P', 'centre': 'Q'})
        self.assertEqual(set((item.font, item.explicitSize, item.materialFX, item.filterType) for item in items.values()),
                         {('driftkings_reticle.font', True, 'blend', 'linear')})

    def assertOnlyPieces(self, names, **changes):
        """Use the V key and change the view again and again, in every style: the missing pieces never come back."""
        self.textureMarkers(**changes)
        visible = lambda: [sorted(item.children) for item in self.screen.roots if item.visible]
        for style in self.flash['TEXTURE_STYLES']:
            self.change(serverReticleStyle=style)
            arcade, sniper = self.newMarkers()
            type(arcade).serverState = (module(size=60.0), ())
            arcade.setActive(True)
            for active, other in ((arcade, sniper), (sniper, arcade), (arcade, sniper)):
                other.setActive(False)
                active.setActive(True)
                for shown, expected in ((True, [names]), (False, []), (True, [names])):
                    for marker in (arcade, sniper):
                        marker.setShown(shown)
                    self.serverSize(80.0)
                    self.assertEqual(visible(), expected, style)
            for marker in (arcade, sniper):
                marker.destroy()
            self.assertEqual(self.screen.roots, [])
            self.assertTrue(self.log[-1].endswith('open=0'))

    def test_two_layers_of_text_give_the_opacity_of_the_option(self):
        sent = [self.flash['_textOpacity'](percent) for percent in range(101)]
        for percent, value in enumerate(sent):
            self.assertAlmostEqual(1 - (1 - value / 255) ** 2, percent / 100.0)
        self.assertEqual((sent[0], sent[100]), (0.0, 255.0))
        self.assertAlmostEqual(sent[50] / 255, 0.293, places=3)
        # The engine keeps only whole numbers, and 1 % must stay visible.
        self.assertEqual([int(value) for value in sent[:2]], [0, 1])

    def test_opacity_outside_the_panel_range_counts_as_the_nearest_limit(self):
        for percent, value in ((-1, 0.0), (-250, 0.0), (-0.5, 0.0), (100.5, 255.0), (101, 255.0), (1000, 255.0)):
            self.assertEqual(self.flash['_textOpacity'](percent), value)

    def test_circle_below_zero_and_gun_marker_above_one_hundred(self):
        self.assertSent(['centre'], serverReticleAimingCircleOpacity=-20, serverReticleGunMarkerOpacity=120)

    def test_circle_above_one_hundred_and_gun_marker_below_zero(self):
        self.assertSent(['bottom', 'left', 'right', 'top'], serverReticleAimingCircleOpacity=120,
                        serverReticleGunMarkerOpacity=-20)

    def assertSent(self, names, **changes):
        """Only these pieces exist, and they are opaque."""
        arcade, sniper = self.textureMarkers(**changes)
        arcade.setShown(True)
        arcade.setActive(True)
        pieces = self.screen.roots[0].children
        self.assertEqual(dict((name, item.colour[3]) for name, item in pieces.items()), dict.fromkeys(names, 255.0))

    def test_both_opacity_options_use_the_same_conversion(self):
        arcade, sniper = self.textureMarkers(serverReticleAimingCircleOpacity=50, serverReticleGunMarkerOpacity=25)
        arcade.setShown(True)
        arcade.setActive(True)
        sent = dict((name, item.colour[3]) for name, item in self.screen.roots[0].children.items())
        self.assertEqual(sent, dict(dict.fromkeys(('top', 'right', 'bottom', 'left'), self.flash['_textOpacity'](50)),
                                    centre=self.flash['_textOpacity'](25)))

    def test_texture_marker_without_circle_opacity_has_only_the_centre(self):
        self.assertOnlyPieces(['centre'], serverReticleAimingCircleOpacity=0, serverReticleGunMarkerOpacity=100)

    def test_texture_marker_without_gun_marker_opacity_has_only_the_four_pieces(self):
        self.assertOnlyPieces(['bottom', 'left', 'right', 'top'], serverReticleAimingCircleOpacity=100,
                              serverReticleGunMarkerOpacity=0)

    def test_texture_marker_without_any_opacity_has_no_pieces(self):
        self.assertOnlyPieces([], serverReticleAimingCircleOpacity=0, serverReticleGunMarkerOpacity=0)

    def test_texture_marker_with_little_opacity_keeps_every_piece(self):
        self.assertOnlyPieces(['bottom', 'centre', 'left', 'right', 'top'], serverReticleAimingCircleOpacity=1,
                              serverReticleGunMarkerOpacity=1)

    def test_texture_marker_is_not_drawn_with_a_font_of_the_game(self):
        arcade, sniper = self.textureMarkers()
        self.addCleanup(setattr, Text, 'fonts', Text.fonts)
        Text.fonts = ()
        for unused in range(2):
            arcade.setShown(True)
            arcade.setActive(True)
            self.serverSize(60.0)
        self.assertEqual(self.screen.roots, [])
        self.assertEqual(self.log, ['Could not draw the texture marker'])

    def test_texture_marker_size_option_changes_the_pieces_and_not_their_places(self):
        self.textureMarkers()
        for percent, pixels in ((50, 12.0), (120, 28.8), (200, 48.0)):
            self.change(serverReticleSize=percent)
            for scale in (1.0, 2.0):  # The interface scale applies to the pieces and to their distance, as before.
                marker = list(self.newMarkers())[1]
                marker.setScale(scale)
                marker.setShown(True)
                marker.setActive(True)
                window, = self.screen.roots
                self.assertEqual(set(item.size for item in window.children.values()), {(pixels * scale, pixels * scale)})
                self.serverSize(87.5)
                self.assertEqual(self.pieces()['top'], (0, 75.25 + 7.5 * scale))
                marker.destroy()

    def test_every_style_follows_the_same_circle_with_its_own_pieces(self):
        self.textureMarkers(serverReticleColor='#CD00F4', serverReticleAimingCircleOpacity=25,
                            serverReticleGunMarkerOpacity=75)
        styles = self.flash['TEXTURE_STYLES']
        self.assertEqual(sorted(styles), [1, 2, 3, 4, 5, 6])
        for style, (symbols, angle, gap) in styles.items():
            self.change(serverReticleStyle=style)
            marker = list(self.newMarkers())[1]
            marker.setShown(True)
            marker.setActive(True)
            window, = self.screen.roots
            names = ('top', 'right', 'bottom', 'left', 'centre')
            self.assertEqual(''.join(window.children[name].text for name in names), symbols)
            for name, item in window.children.items():
                self.assertEqual(item.font, 'driftkings_reticle.font')
                self.assertEqual(item.colour, (205.0, 0.0, 244.0,
                                               self.flash['_textOpacity'](75 if name == 'centre' else 25)))
            for size in (87.5, 200.0):
                self.serverSize(size)
                distance = 0.86 * size + gap
                for index, name in enumerate(names[:4]):
                    turn = math.radians(angle + 90 * index)
                    for place, expected in zip(self.pieces()[name], (math.sin(turn), math.cos(turn))):
                        self.assertAlmostEqual(place, distance * expected, places=2, msg=(style, name))
                self.assertEqual(self.pieces()['centre'], (0, 0))
            self.assertIn(' style=%d colour=#CD00F4 size=120%% circle=25%% marker=75%%' % style, self.log[-2])
            marker.destroy()

    def test_texture_marker_is_visible_only_in_its_view_and_is_removed_with_it(self):
        arcade, sniper = self.textureMarkers()
        for marker in (arcade, sniper):
            marker.setShown(True)
        arcade.setActive(True)
        self.serverSize(60.0)
        first, = self.screen.roots
        type(arcade).serverState = (module(size=60.0), ())
        arcade.setActive(False)
        sniper.setActive(True)
        self.assertEqual([item.visible for item in self.screen.roots], [False, True])
        self.assertIsNone(first.mover.target)
        self.assertEqual(len(self.crosshair.onGunMarkerStateChanged.handlers), 1)
        self.serverSize(80.0)
        self.assertEqual(self.pieces()['top'], (0, 76.3))
        self.assertFalse(first.visible)
        sniper.setShown(False)  # The V key.
        self.serverSize(90.0)
        self.assertFalse(any(item.visible for item in self.screen.roots))
        sniper.setShown(True)
        self.assertEqual([item.visible for item in self.screen.roots], [False, True])
        for marker in (arcade, sniper):
            marker.destroy()
            marker.destroy()
        self.assertEqual(self.screen.roots, [])
        self.assertEqual(len(self.crosshair.onGunMarkerStateChanged.handlers), 0)
        self.assertEqual([re.sub('(:).*( open=.).*', r'\1\2', line) for line in self.log if 'marker size' not in line], [
            'Texture marker created: open=1', 'Texture marker created: open=2',
            'Texture marker removed: open=1', 'Texture marker removed: open=0'])

    def test_texture_marker_error_stays_out_of_the_native_aim_code(self):
        arcade, sniper = self.textureMarkers()
        self.screen.error = RuntimeError('engine')
        arcade.setShown(True)
        arcade.setActive(True)
        self.screen.error = None
        sniper.setShown(True)
        sniper.setActive(True)
        self.serverSize(60.0)
        self.screen.size = None
        self.serverSize(70.0)  # The native event raises again whatever a listener raises.
        self.assertEqual(self.screen.roots, [])
        self.assertEqual(len(self.crosshair.onGunMarkerStateChanged.handlers), 0)
        arcade.setActive(True)
        sniper.setActive(True)
        self.assertEqual(self.log.count('Could not draw the texture marker'), 2)

    def test_texture_container_hides_its_markers_with_the_interface(self):
        base = self.flash['CrosshairPanelContainer']
        self.addCleanup(delattr, base, 'setVisible')
        self.addCleanup(delattr, base, 'active')
        base.setVisible = lambda owner, visible: None
        base.active = lambda owner, state: setattr(owner, 'isActive', state)
        container, = self.crosshairs(serverReticleStyle=4)
        container.isActive = False
        shown = {}
        names = ('arcade', 'sniper')
        markers = module(getViewSettings=lambda: [module(name=name, hasView=True) for name in names],
                         getComponentByName=lambda name: module(setShown=lambda value: shown.update({name: value})))
        container._CrosshairPanelContainer__gunMarkers = None
        container.setVisible(True)  # No markers yet.
        container._CrosshairPanelContainer__setGunMarkers = lambda value: self.assertEqual(
            (value, shown), (markers, dict.fromkeys(names, False)))
        container._installMarkers(markers)
        container._CrosshairPanelContainer__gunMarkers = markers
        for change, value, expected in ((container.active, True, True), (container.setVisible, False, False),
                                        (container.setVisible, True, True), (container.active, False, False)):
            change(value)
            self.assertEqual(shown, dict.fromkeys(names, expected))

    def symbols(self):
        """Read the font as the engine does: the opacity of each pixel of each character, in rows."""
        folder = os.path.join(ROOT, 'mod', 'res')
        font = ElementTree.parse(os.path.join(folder, 'system', 'fonts', self.flash['TEXTURE_FONT'])).getroot()
        size = 2 * self.flash['TEXTURE_SIZE']
        first, last = [int(font.findtext('creation/' + name)) for name in ('startChar', 'endChar')]
        names = [chr(code) for code in range(first, last + 1)]
        # A margin would make the character larger than its symbol. Without this line the engine uses 1.
        self.assertEqual(float(font.findtext('creation/effectsMargin')), 0)
        self.assertEqual(int(font.findtext('generated/height')), size)
        self.assertEqual(font.findtext('generated/widths'), '%04x' % size * len(names))
        with open(os.path.join(folder, *font.findtext('generated/map').split('/')), 'rb') as stream:
            data = bytearray(stream.read())
        height, width = struct.unpack_from('<2I', bytes(data), 12)
        self.assertEqual(bytes(data[:4]), b'DDS ')
        self.assertEqual([float(value) for value in font.findtext('generated/mapDimensions').split()], [width, height])
        self.assertEqual(len(data), 128 + width * height * 4)
        # White and grey only: the engine adds the colour.
        self.assertEqual(data[128::4], data[129::4])
        self.assertEqual(data[128::4], data[130::4])
        places = font.findtext('generated/uvs')
        self.assertEqual(len(places), 8 * len(names))
        result = {}
        for index, name in enumerate(names):
            left = int(places[8 * index:8 * index + 4], 16)
            top = int(places[8 * index + 4:8 * index + 8], 16) + 1  # The engine adds this row.
            result[name] = [[data[131 + 4 * (y * width + x)] for x in range(left, left + size)]
                            for y in range(top, top + size)]
        # Nothing else in the map can reach the edge of a character.
        self.assertEqual(sum(sum(map(sum, rows)) for rows in result.values()), sum(data[131::4]))
        return result

    def test_font_has_exactly_the_characters_of_the_styles(self):
        used = set(''.join(symbols for symbols, angle, gap in self.flash['TEXTURE_STYLES'].values()))
        symbols = self.symbols()
        self.assertEqual(set(symbols), used)
        for name, rows in symbols.items():
            edge = rows[0] + rows[-1] + [row[0] for row in rows] + [row[-1] for row in rows]
            self.assertEqual(set(edge), {0}, name)

    def test_each_style_keeps_the_geometry_of_its_artwork(self):
        path = os.path.join(ROOT, 'flash_source', 'reticle', 'src', 'driftkings', 'reticle', 'ReticleStyles.as')
        with open(path, 'rb') as stream:
            source = stream.read().decode('utf-8')
        artwork = json.loads(re.search(r'STYLES:Array = (\[.*?\n    \]);', source, re.S).group(1))
        outline = float(re.search(r'OUTLINE:Number = ([\d.]+)', source).group(1))
        styles, symbols = self.flash['TEXTURE_STYLES'], self.symbols()
        size = 2 * self.flash['TEXTURE_SIZE']
        self.assertEqual(len(artwork), len(styles))

        def points(path):
            """The ends of the lines, and four points of a circle. Lines bend between them in no style but the arc."""
            result, index = [], 0
            while index < len(path):
                command, count = path[index], {'M': 2, 'L': 2, 'Q': 4, 'O': 1}[path[index]]
                values = path[index + 1:index + 1 + count]
                result.extend([(values[0], 0), (-values[0], 0), (0, values[0]), (0, -values[0])] if command == 'O'
                              else [tuple(values[-2:])])
                index += count + 1
            return result
        for style, (first, piece, stroke, _, centre, centreStroke, _) in enumerate(artwork, 1):
            names, angle, gap = styles[style]
            heights = [y for _, y in points(piece)]
            self.assertEqual((angle, gap), (first, -(min(heights) + max(heights)) / 2.0), style)
            for index, name in enumerate(names):
                middle, path, width = (0, centre, centreStroke) if index == 4 else (-gap, piece, stroke)
                # The diamond uses one symbol in the four places.
                turn = 0 if index == 4 or style == 4 else math.radians(angle + 90 * index)
                turned = [(x * math.cos(turn) - (y - middle) * math.sin(turn),
                           x * math.sin(turn) + (y - middle) * math.cos(turn)) for x, y in points(path)]
                rows = symbols[name]
                # Two pixels of the font for each unit, from the middle of the character.
                for x, y in turned:
                    self.assertGreater(rows[int(size / 2 + 2 * y)][int(size / 2 + 2 * x)], 127, (style, name, x, y))
                for axis, lines in enumerate((list(zip(*rows)), rows)):
                    drawn = [place for place, line in enumerate(lines) if any(line)]
                    values = [point[axis] for point in turned]
                    reach = (width + outline) / 2.0
                    self.assertAlmostEqual(drawn[0], size / 2 + 2 * (min(values) - reach), delta=1.01, msg=(style, name))
                    self.assertAlmostEqual(drawn[-1] + 1, size / 2 + 2 * (max(values) + reach), delta=1.01,
                                           msg=(style, name))

    def test_unreadable_colour_uses_the_default(self):
        colour = self.flash['_colour']
        self.assertEqual(colour(DEFAULTS['serverReticleColor']), self.flash['ARTWORK_COLOUR'])
        self.assertEqual(colour('00FF00'), 0x00FF00)
        for value in ('', 'blue', None, 7):
            self.assertEqual(colour(value), self.flash['ARTWORK_COLOUR'])

    def test_two_server_containers_share_one_owner(self):
        self.change(showClientAndServerReticleBeta=True, showServerSpgStrategicReticle=True, serverReticleStyle=1)
        page = module(_external=[])
        for unused in range(2):
            self.initPage(lambda *args: None, page)
        self.assertEqual(len(page._external), 2)
        dispose = self.flashHooks.get('SharedPage', '_dispose')
        dispose(lambda owner: owner._external[:], page)
        self.assertFalse(self.reticle.showClientAndServerReticle)

    def test_invalidation_clears_last_server_views_until_native_source_returns(self):
        self.enableBeta()
        factory = self.flash['_CustomServerControlMarkersFactory']()
        factory._markersInfo = self.info
        factory._vehicleInfo = module(isSPG=lambda: False, isDualGunVehicle=lambda: False,
                                      isTwinGunVehicle=lambda: False)
        factory._createDefaultMarkers = lambda: ('server',)
        container = self.flash['GetCustomServerCrosshair']({}, False)
        container.overrideMarkers = lambda previous, info, vehicle, spg: MarkerSet(factory.create(spg))
        container._CrosshairPanelContainer__gunMarkers = ('server',)
        changes = []
        container._CrosshairPanelContainer__clearGunMarkers = lambda: changes.append('clear')
        container._CrosshairPanelContainer__setGunMarkers = changes.append
        for active in (False, True):
            self.info.isServerMarkerActivated = active
            container.invalidateGunMarkers(self.info, factory._vehicleInfo)
        self.assertEqual(changes, ['clear', (), 'clear', ('server',)])

    def test_native_teardown_error_does_not_leave_beta_active(self):
        self.account['useServerAim'] = True
        self.change(showClientAndServerReticleBeta=True)
        page = module(_external=[])
        self.initPage(lambda *args: None, page)
        def fail(owner):
            raise RuntimeError('native teardown failed')
        dispose = self.flashHooks.get('SharedPage', '_dispose')
        self.assertRaises(RuntimeError, dispose, fail, page)
        self.assertFalse(self.reticle.showClientAndServerReticle)
        self.assertEqual(self.factory._GUN_MARKER_LINKAGES, {'native': 'linkage'})

    def test_failed_secondary_container_keeps_native_page_usable(self):
        self.account['useServerAim'] = True
        self.change(showClientAndServerReticleBeta=True)
        def fail(*args):
            raise RuntimeError('unavailable')
        self.flash['GetCustomServerCrosshair'] = fail
        errors = []
        self.flash['LOG'] = module(exception=errors.append)
        page = module(_external=[])
        self.initPage(lambda owner, *args: owner._external.append('native'), page)
        self.assertEqual(len(errors), 1)
        self.assertEqual(page._external, ['native'])
        self.assertFalse(self.reticle.showClientAndServerReticle)
        self.assertEqual(self.factory._GUN_MARKER_LINKAGES, {'native': 'linkage'})
        self.assertAccount(True)

    def test_marker_size_is_corrected_only_in_the_aiming_modes(self):
        original = MarkerInfo(271.0, 135.5, (1, 2, 3), (0, 0, 1), 7)
        for name in ('updateClientGunMarker', 'updateServerGunMarker', 'updateDualAccGunMarker'):
            received = []
            native = lambda handler, info, support, relax: received.append((info, support, relax))
            update = self.hooks.get('AvatarInputHandler', name)
            for mode in ('arcade', 'strategic', 'arty', 'sniper', 'postmortem'):
                update(native, module(ctrlModeName=mode), original, 'support', 0.1)
                info, support, relax = received[-1]
                expected = 271.0 if mode == 'postmortem' else 200.0
                self.assertAlmostEqual(info.size, expected)
                self.assertAlmostEqual(info.dualAccSize, expected / 2)
                self.assertEqual((info.position, info.direction, info.sizeOffset), (original.position, original.direction, 7))
                self.assertEqual((support, relax), ('support', 0.1))

    def test_spg_cone_matches_corrected_diameter_and_keeps_native_side_effects(self):
        calls, angles = [], []
        controller = module(_gunRotator=module(dispersionAngle=0.1355),
                            _dataProvider=module(setupConicDispersion=angles.append))
        self.api['BattleReplay'] = module(g_replayCtrl=module(isPlaying=False))
        update = self.hooks.get('_SPGGunMarkerController', '_updateDispersionData')
        native = lambda instance: calls.append('native') or 'result'
        self.assertEqual(update(native, controller), 'result')
        self.assertEqual(calls, ['native'])
        self.assertAlmostEqual(angles[-1], 0.1)
        self.reticle.reticleScaleFactor = 1
        update(native, controller)
        self.assertEqual(len(angles), 1)
        self.assertEqual(len(calls), 2)

    def test_spg_cone_uses_replay_angle_and_falls_back_for_missing_recording(self):
        angles = []
        controller = module(_gunRotator=module(dispersionAngle=0.1355),
                            _dataProvider=module(setupConicDispersion=angles.append))
        recorded = [0.271, 0.0]
        self.api['BattleReplay'] = module(g_replayCtrl=module(
            isPlaying=True, isClientReady=True, getSPGGunMarkerParams=lambda: recorded))
        update = self.hooks.get('_SPGGunMarkerController', '_updateDispersionData')
        update(lambda instance: None, controller)
        self.assertAlmostEqual(angles[-1], 0.2)
        recorded[:] = [-1.0, -1.0]
        update(lambda instance: None, controller)
        self.assertAlmostEqual(angles[-1], 0.1)
