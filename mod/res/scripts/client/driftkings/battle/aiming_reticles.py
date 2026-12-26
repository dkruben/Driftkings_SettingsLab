# -*- coding: utf-8 -*-
import aih_constants
from aih_constants import GUN_MARKER_FLAG
import AvatarInputHandler
from AvatarInputHandler import gun_marker_ctrl
from AvatarInputHandler.control_modes import _GunControlMode
from AvatarInputHandler.gun_marker_ctrl import _DefaultGunMarkerController, _SPGGunMarkerController
import BattleReplay
import BigWorld
from gui.battle_control.controllers.crosshair_proxy import GunMarkersSetInfo
from gui.Scaleform.daapi.view.battle.shared.crosshair import gm_factory
from helpers import dependency
from skeletons.account_helpers.settings_core import ISettingsCache, ISettingsCore
import VehicleGunRotator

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
                           ('mixingType', AIMING_RETICLES.SERVER_RETICLE_AIMING_CIRCLE_SHAPE),
                           ('style', AIMING_RETICLES.SERVER_RETICLE_STYLE),
                           ('colour', AIMING_RETICLES.SERVER_RETICLE_COLOR),
                           ('size', AIMING_RETICLES.SERVER_RETICLE_SIZE)):
            if full or affects(changes, key):
                self.customServerReticleSettings[field] = data[key]
        if full or affects(changes, AIMING_RETICLES.SHOW_SERVER_SPG_STRATEGIC_RETICLE):
            self.enableSpgStrategicReticle = bool(enabled and data[AIMING_RETICLES.SHOW_SERVER_SPG_STRATEGIC_RETICLE])

    def releaseServerReticle(self, restoreAim=True):
        if self.showClientAndServerReticle:
            self.showClientAndServerReticle = False
            set_linkages(self._originalLinkages)
            if restoreAim:
                _setServerAim(_nativeServerAim())

    def usesServerAim(self):
        # Replays carry their own aiming data and never request more.
        return self.showClientAndServerReticle and not BattleReplay.isPlaying()

    def canShowBoth(self, info):
        return (self.showClientAndServerReticle and not BattleReplay.isPlaying()
                and info.isServerMarkerActivated and info.isClientMarkerActivated
                and info.serverMarkerDataProvider is not None and info.clientMarkerDataProvider is not None)

    def prepareServerReticle(self):
        # Decide once per page. A container cannot be added safely later.
        if not self.active:
            return False
        data = settings_service.getComponentDict(self.config)
        enabled = bool(data[GLOBAL.ENABLED] and data[AIMING_RETICLES.SHOW_CLIENT_AND_SERVER_RETICLE_BETA])
        if enabled != self.showClientAndServerReticle:
            self.showClientAndServerReticle = enabled
            set_linkages(self._customLinkages if enabled else self._originalLinkages)
        _setServerAim(True if enabled else _nativeServerAim())
        return enabled


def _nativeServerAim():
    """The player's stored option, or None while it cannot be read. It is never written."""
    try:
        cache = dependency.instance(ISettingsCache)
        if cache is None or not cache.isSynced():
            return None
        core = dependency.instance(ISettingsCore)
        return None if core is None else bool(core.getSetting('useServerAim'))
    except dependency.DependencyError:
        return None


def _setServerAim(enabled, rotator=None):
    """Switch the server aim data of a running gun rotator, exactly as the native option does."""
    if enabled is None or BattleReplay.isPlaying():
        return
    if rotator is None:
        rotator = getattr(BigWorld.player(), 'gunRotator', None)
    # Before its start, the rotator has no arena to ask. new_VehicleGunRotator_start covers that case.
    if rotator is not None and getattr(rotator, '_VehicleGunRotator__isStarted', False):
        rotator.showServerMarker = enabled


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


@override(gun_marker_ctrl, 'useServerGunMarker')
def new_useServerGunMarker(func):
    # Server aim for this battle only; the player's stored option is neither read as a condition nor written.
    return reticle.usesServerAim() or func()


@override(VehicleGunRotator.VehicleGunRotator, 'start')
def new_VehicleGunRotator_start(func, self):
    # The native start takes the stored option directly, so ask again after it.
    result = func(self)
    if reticle.usesServerAim():
        _setServerAim(True, self)
    return result


@override(VehicleGunRotator.VehicleGunRotator, 'applySettings')
def new_VehicleGunRotator_applySettings(func, self, diff):
    # A changed option applies once the server reticle is released.
    if 'useServerAim' in diff and reticle.usesServerAim():
        diff = dict((key, value) for key, value in diff.items() if key != 'useServerAim')
    return func(self, diff)


def _ignoreReplaySize(size):
    pass


@override(_DefaultGunMarkerController, '_replayWriter')
def new_DefaultGunMarkerController_replayWriter(func, self, replayCtrl):
    # Both markers share one recorded size. With server aim only the server's belongs in the replay.
    if (reticle.usesServerAim() and replayCtrl.isServerAim
            and self._gunMarkerType != GUN_MARKER_TYPE.SERVER):
        return _ignoreReplaySize
    return func(self, replayCtrl)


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


@override(gm_factory._ControlMarkersFactory, '_hasDualAccuracyMarkers')
def new_ControlMarkersFactory_hasDualAccuracyMarkers(func, self):
    # The game drops the second accuracy circle with server aim. Here the client reticle stays on screen.
    if reticle.usesServerAim() and self._getMarkerType() == GUN_MARKER_TYPE.CLIENT:
        return self._vehicleInfo.isPlayerVehicle() and self._vehicleInfo.hasDualAccuracy()
    return func(self)
