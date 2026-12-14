# -*- coding: utf-8 -*-
import aih_constants
from aih_constants import GUN_MARKER_FLAG
import AvatarInputHandler
from AvatarInputHandler.control_modes import _GunControlMode
from AvatarInputHandler.gun_marker_ctrl import _SPGGunMarkerController
import BattleReplay
from gui.battle_control.controllers.crosshair_proxy import GunMarkersSetInfo
from gui.Scaleform.daapi.view.battle.shared.crosshair import gm_factory
from helpers import dependency
from skeletons.account_helpers.settings_core import ISettingsCache, ISettingsCore

from driftkings._constants import AIMING_RETICLES, GLOBAL
from driftkings.core.hooks import override
from driftkings.game_constants import CTRL_MODE_NAME, GUN_MARKER_TYPE
from driftkings.logger import get_logger
from driftkings.settings.definitions.battle.aiming_reticles import AimingReticlesSettings
from driftkings.settings.service import affects, settings_service

LOG = get_logger('driftkings.battle.aiming_reticles')

class ReticleState(object):
    def __init__(self, config):
        self.config = config
        self.active = False
        self.reticleScaleFactor = 1
        self.showClientAndServerReticle = False
        self.customServerReticleSettings = {}
        self.enableSpgStrategicReticle = False

    def start(self):
        if self.active:
            return
        self._originalMinSize = aih_constants.GUN_MARKER_MIN_SIZE
        self._originalLinkages = get_linkages()
        self._customLinkages = dict(CUSTOM_GUN_MARKER_LINKAGES)
        self._customLinkages.update(self._originalLinkages)
        self.active = True
        try:
            self.applySettings()
            settings_service.onModSettingsChanged.connect(self.onModSettingsChanged, AIMING_RETICLES)
        except Exception:
            self.stop()
            raise

    def stop(self):
        if not self.active:
            return
        self.active = False
        settings_service.onModSettingsChanged.disconnect(self.onModSettingsChanged)
        aih_constants.GUN_MARKER_MIN_SIZE = self._originalMinSize
        set_linkages(self._originalLinkages)
        self.reticleScaleFactor = 1
        self.showClientAndServerReticle = False
        self.enableSpgStrategicReticle = False

    def onModSettingsChanged(self, component, changes):
        self.applySettings(changes)

    def applySettings(self, changes=None):
        if not self.active:
            return
        data = settings_service.getComponentDict(self.config)
        enabled = data[GLOBAL.ENABLED]
        full = changes is None or affects(changes, GLOBAL.ENABLED)
        if full or affects(changes, AIMING_RETICLES.GUN_MARKER_MINIMUM_SIZE):
            aih_constants.GUN_MARKER_MIN_SIZE = (data[AIMING_RETICLES.GUN_MARKER_MINIMUM_SIZE] if enabled
                                                 else self._originalMinSize)
        if full or affects(changes, AIMING_RETICLES.PERCENT_CORRECTION):
            correction = data[AIMING_RETICLES.PERCENT_CORRECTION] / 100.0 if enabled else 0
            self.reticleScaleFactor = 1.71 * correction + (1 - correction)
        if full or affects(changes, AIMING_RETICLES.SHOW_CLIENT_AND_SERVER_RETICLE_BETA):
            if not enabled or not data[AIMING_RETICLES.SHOW_CLIENT_AND_SERVER_RETICLE_BETA]:
                self.releaseServerReticle()
        for field, key in (('gunTag', AIMING_RETICLES.SERVER_RETICLE_GUN_MARKER_OPACITY),
                           ('gunTagType', AIMING_RETICLES.SERVER_RETICLE_GUN_MARKER_SHAPE),
                           ('mixing', AIMING_RETICLES.SERVER_RETICLE_AIMING_CIRCLE_OPACITY),
                           ('mixingType', AIMING_RETICLES.SERVER_RETICLE_AIMING_CIRCLE_SHAPE)):
            if full or affects(changes, key):
                self.customServerReticleSettings[field] = data[key]
        if full or affects(changes, AIMING_RETICLES.SHOW_SERVER_SPG_STRATEGIC_RETICLE):
            self.enableSpgStrategicReticle = bool(enabled and data[AIMING_RETICLES.SHOW_SERVER_SPG_STRATEGIC_RETICLE])

    def releaseServerReticle(self):
        if self.showClientAndServerReticle:
            self.showClientAndServerReticle = False
            set_linkages(self._originalLinkages)

    def canShowBoth(self, info):
        return (self.showClientAndServerReticle and not BattleReplay.isPlaying()
                and info.isServerMarkerActivated and info.isClientMarkerActivated
                and info.serverMarkerDataProvider is not None and info.clientMarkerDataProvider is not None)

    def prepareServerReticle(self):
        # Decide once per page. Late sync cannot safely add a missing container.
        if not self.active:
            return False
        data = settings_service.getComponentDict(self.config)
        requested = data[GLOBAL.ENABLED] and data[AIMING_RETICLES.SHOW_CLIENT_AND_SERVER_RETICLE_BETA]
        enabled = bool(requested and (BattleReplay.isPlaying() or _serverAimEnabled()))
        if enabled != self.showClientAndServerReticle:
            self.showClientAndServerReticle = enabled
            set_linkages(self._customLinkages if enabled else self._originalLinkages)
        return enabled


def _serverAimEnabled():
    try:
        cache = dependency.instance(ISettingsCache)
        if cache is None or not cache.isSynced():
            return False
        core = dependency.instance(ISettingsCore)
        return core is not None and core.getSetting('useServerAim')
    except dependency.DependencyError:
        return False


from driftkings.flash.battle.aiming_reticles import CUSTOM_GUN_MARKER_LINKAGES, get_linkages, set_linkages, set_state

aiming_reticles_settings = AimingReticlesSettings()
reticle = ReticleState(aiming_reticles_settings)
set_state(reticle)


def init():
    reticle.start()


def fini():
    reticle.stop()


def _scaleGunMarkerInfo(gunMarkerInfo):
    if gunMarkerInfo is None or reticle.reticleScaleFactor == 1:
        return gunMarkerInfo
    return gunMarkerInfo._replace(
        size=gunMarkerInfo.size / reticle.reticleScaleFactor,
        dualAccSize=gunMarkerInfo.dualAccSize / reticle.reticleScaleFactor)


@override(_SPGGunMarkerController, '_updateDispersionData')
def new_SPGGunMarkerController_updateDispersionData(original, self):
    # Let the client retain its replay recording and playback side effects.
    result = original(self)
    if reticle.reticleScaleFactor != 1:
        dispersionAngle = self._gunRotator.dispersionAngle
        replay = BattleReplay.g_replayCtrl
        if replay.isPlaying and replay.isClientReady:
            recordedAngle, recordedSize = replay.getSPGGunMarkerParams()
            if recordedAngle != -1.0 and recordedSize != -1.0:
                dispersionAngle = recordedAngle
        # SPG contours are projected from a ballistic cone, not only from the
        # marker diameter. Both must use the same correction on sloped terrain.
        self._dataProvider.setupConicDispersion(dispersionAngle / reticle.reticleScaleFactor)
    return result


@override(AvatarInputHandler.AvatarInputHandler, 'updateClientGunMarker')
def new_AvatarInputHandler_updateClientGunMarker(func, self, gunMarkerInfo, supportMarkersInfo, relaxTime):
    if self.ctrlModeName in (CTRL_MODE_NAME.ARCADE, CTRL_MODE_NAME.STRATEGIC, CTRL_MODE_NAME.ARTY,
                             CTRL_MODE_NAME.SNIPER):
        gunMarkerInfo = _scaleGunMarkerInfo(gunMarkerInfo)
    return func(self, gunMarkerInfo, supportMarkersInfo, relaxTime)


@override(AvatarInputHandler.AvatarInputHandler, 'updateServerGunMarker')
def new_AvatarInputHandler_updateServerGunMarker(func, self, gunMarkerInfo, supportMarkersInfo, relaxTime):
    if self.ctrlModeName in (CTRL_MODE_NAME.ARCADE, CTRL_MODE_NAME.STRATEGIC, CTRL_MODE_NAME.ARTY,
                             CTRL_MODE_NAME.SNIPER):
        gunMarkerInfo = _scaleGunMarkerInfo(gunMarkerInfo)
    return func(self, gunMarkerInfo, supportMarkersInfo, relaxTime)


@override(AvatarInputHandler.AvatarInputHandler, 'updateDualAccGunMarker')
def new_AvatarInputHandler_updateDualAccGunMarker(func, self, gunMarkerInfo, supportMarkersInfo, relaxTime):
    if self.ctrlModeName in (CTRL_MODE_NAME.ARCADE, CTRL_MODE_NAME.STRATEGIC, CTRL_MODE_NAME.ARTY,
                             CTRL_MODE_NAME.SNIPER):
        gunMarkerInfo = _scaleGunMarkerInfo(gunMarkerInfo)
    func(self, gunMarkerInfo, supportMarkersInfo, relaxTime)


@override(_GunControlMode, 'setGunMarkerFlag')
def new_GunControlMode_setGunMarkerFlag(func, self, positive, bit):
    # Keep the client view alongside a server marker already enabled by the game.
    # Never request server data or change the native control/replay flags.
    if (reticle.showClientAndServerReticle and bit == GUN_MARKER_FLAG.CLIENT_MODE_ENABLED
            and not positive and not BattleReplay.isPlaying() and GunMarkersSetInfo().isServerMarkerActivated):
        positive = True
    return func(self, positive, bit)


@override(gm_factory._ControlMarkersFactory, '_getMarkerType')
def new_ControlMarkersFactory_getMarkerType(func, self):
    if reticle.showClientAndServerReticle and reticle.canShowBoth(self._markersInfo):
        return GUN_MARKER_TYPE.CLIENT
    return func(self)
