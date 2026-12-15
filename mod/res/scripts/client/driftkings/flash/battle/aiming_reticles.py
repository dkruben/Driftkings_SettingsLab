# -*- coding: utf-8 -*-
"""Native Flash crosshair containers, AS3 linkages and marker factories."""
from account_helpers.settings_core.settings_constants import GRAPHICS, SPGAim
from gui.Scaleform.daapi.view.battle.shared import SharedPage
from gui.Scaleform.daapi.view.battle.shared.crosshair import CrosshairPanelContainer, gm_factory
from gui.Scaleform.daapi.view.battle.shared.crosshair.gm_components import GunMarkersComponents
from gui.Scaleform.daapi.view.battle.shared.crosshair.gm_factory import _ControlMarkersFactory
from gui.Scaleform.daapi.view.battle.shared.crosshair.plugins import (_SETTINGS_KEY_TO_VIEW_ID, _SETTINGS_KEYS,
                                                                      _SETTINGS_VIEWS)
from gui.Scaleform.genConsts.GUN_MARKER_VIEW_CONSTANTS import GUN_MARKER_VIEW_CONSTANTS
from helpers import dependency
from skeletons.account_helpers.settings_core import ISettingsCore

from driftkings.core.hooks import override
from driftkings.game_constants import GUN_MARKER_TYPE
from driftkings.logger import get_logger

LOG = get_logger('Driftkings.Flash.Reticles')


def set_state(state):
    global reticle
    reticle = state


def get_linkages():
    return gm_factory._GUN_MARKER_LINKAGES


def set_linkages(value):
    gm_factory._GUN_MARKER_LINKAGES = value


def _serverLinkages():
    # Only alias native control views. Dual accuracy belongs to the client panel.
    names = ['ARCADE_GUN_MARKER_NAME', 'SNIPER_GUN_MARKER_NAME', 'SPG_GUN_MARKER_NAME']
    for variant in ('DUAL_GUN', 'TWIN_GUN', 'ACCURACY_GUN', 'CHARGE_GUN', 'LOW_CHARGE_SHOT_GUN',
                    'AUXILIARY_ROCKET_LAUNCHER_GUN'):
        names.extend((variant + '_ARCADE_MARKER_NAME', variant + '_SNIPER_MARKER_NAME'))
    native = get_linkages()
    result = {}
    for key in names:
        name = getattr(GUN_MARKER_VIEW_CONSTANTS, key, None)
        if name and native.get(name):
            result[name + '-SERVER'] = native[name]
    return result


CUSTOM_GUN_MARKER_LINKAGES = _serverLinkages()


class CustomCrosshairContainer(CrosshairPanelContainer):
    def __init__(self, createMarkers, overrideMarkers, customSettings, enableSpgStrategicReticle):
        super(CustomCrosshairContainer, self).__init__()
        self.createMarkers = createMarkers
        self.overrideMarkers = overrideMarkers
        self.customSettings = customSettings
        self.enableSpgStrategicReticle = enableSpgStrategicReticle

    def createGunMarkers(self, markersInfo, vehicleInfo):
        if self._CrosshairPanelContainer__gunMarkers is not None:
            LOG.warning('Set of gun markers is already created.')
            return
        else:
            self._installMarkers(self.createMarkers(markersInfo, vehicleInfo, self.enableSpgStrategicReticle))
            return

    def invalidateGunMarkers(self, markersInfo, vehicleInfo):
        if self._CrosshairPanelContainer__gunMarkers is None:
            LOG.warning('Set of gun markers is not created')
            return
        else:
            newSet = self.overrideMarkers(self._CrosshairPanelContainer__gunMarkers, markersInfo, vehicleInfo,
                                          self.enableSpgStrategicReticle)
            self._CrosshairPanelContainer__clearGunMarkers()
            self._installMarkers(newSet)
            return

    def _installMarkers(self, markers):
        # Flash can reject a linkage even when the Python registry contains it.
        # Keep an empty native set so the next invalidation can retry normally.
        try:
            self._CrosshairPanelContainer__setGunMarkers(markers)
            if all(item.hasView for item in markers.getViewSettings()):
                return
        except (AttributeError, RuntimeError, TypeError):
            LOG.exception('Could not attach the optional server marker views')
        self._CrosshairPanelContainer__clearGunMarkers()
        self._CrosshairPanelContainer__setGunMarkers(GunMarkersComponents(()))

    def setSettings(self, _):
        self.as_setSettingsS(self.getSettingsVo())

    def getSettingsVo(self):
        settingsCore = dependency.instance(ISettingsCore)
        getter = settingsCore.getSetting
        data = {}
        for mode in _SETTINGS_KEYS:
            data[_SETTINGS_KEY_TO_VIEW_ID[mode]] = {
                'centerAlphaValue': 0,
                'centerType': 0,
                'netAlphaValue': 0,
                'netType': 0,
                'reloaderAlphaValue': 0,
                'conditionAlphaValue': 0,
                'cassetteAlphaValue': 0,
                'reloaderTimerAlphaValue': 0,
                'zoomIndicatorAlphaValue': 0,
                'gunTagAlpha': self.customSettings['gunTag'] / 100.0,
                'gunTagType': self.customSettings['gunTagType'],
                'mixingAlpha': self.customSettings['mixing'] / 100.0,
                'mixingType': self.customSettings['mixingType']
            }
        for view in _SETTINGS_VIEWS:
            commonSettings = data.get(view, None)
            if commonSettings is None:
                commonSettings = {}
                data[view] = commonSettings
            commonSettings.update({
                'spgScaleWidgetEnabled': getter(SPGAim.SPG_SCALE_WIDGET),
                'isColorBlind': settingsCore.getSetting(GRAPHICS.COLOR_BLIND)
            })
        return data


class _CustomServerControlMarkersFactory(_ControlMarkersFactory):
    def _getMarkerType(self):
        return GUN_MARKER_TYPE.SERVER

    def create(self, enableSpgStrategicReticle):
        # An empty set lets native invalidation dispose the previous server views.
        try:
            if not reticle.canShowBoth(self._markersInfo):
                return ()
            self._enableSpgStrategicReticle = enableSpgStrategicReticle
            markers = super(_CustomServerControlMarkersFactory, self).create()
        except (AttributeError, KeyError, TypeError, RuntimeError):
            return ()
        if self._components is not None:
            for marker in markers:
                self._components.popComponent(marker.getName())
        return markers

    def _createSPGMarkers(self):
        if (self._enableSpgStrategicReticle and self._markersInfo.serverSPGMarkerDataProvider is not None
                and self._markersInfo.clientSPGMarkerDataProvider is not None):
            return super(_CustomServerControlMarkersFactory, self)._createSPGMarkers()
        return (self._createArcadeMarker(GUN_MARKER_TYPE.SERVER, GUN_MARKER_VIEW_CONSTANTS.ARCADE_GUN_MARKER_NAME),)

    def _findMarker(self, name):
        # Defer transfer until the whole variant succeeds. Failed pairs stay
        # owned by the previous set for normal native disposal.
        if self._components is not None:
            return self._components.getComponentByName(name)

    def _createMarker(self, componentClass, viewId, markerType, dataProvider, name, isActive=False):
        alias = name + '-SERVER'
        native = get_linkages()
        if (markerType != GUN_MARKER_TYPE.SERVER or dataProvider is None or not callable(componentClass)
                or not native.get(name) or CUSTOM_GUN_MARKER_LINKAGES.get(alias) != native[name]
                or native.get(alias) != native[name]):
            raise KeyError(alias)
        return super(_CustomServerControlMarkersFactory, self)._createMarker(
            componentClass, viewId, markerType, dataProvider, alias, isActive)


def _createComponents(markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_CustomServerControlMarkersFactory(markersInfo, vehiclesInfo, None).create(enableSpgStrategicReticle))


def _overrideComponents(components, markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_CustomServerControlMarkersFactory(markersInfo, vehiclesInfo, components).create(enableSpgStrategicReticle))


def GetCustomServerCrosshair(customSettings, enableSpgStrategicReticle):
    return CustomCrosshairContainer(_createComponents, _overrideComponents, customSettings, enableSpgStrategicReticle)


@override(SharedPage, '__init__')
def new_SharedPage_init(func, self, components=None, external=None):
    func(self, components, external)
    if any(isinstance(item, CustomCrosshairContainer) for item in self._external):
        return
    try:
        if reticle.prepareServerReticle():
            self._external.append(GetCustomServerCrosshair(reticle.customServerReticleSettings,
                                                           reticle.enableSpgStrategicReticle))
    except Exception:
        reticle.releaseServerReticle()
        LOG.exception('Could not initialize the server reticle')


@override(SharedPage, '_dispose')
def new_SharedPage_dispose(func, self):
    ownsReticle = any(isinstance(item, CustomCrosshairContainer) for item in self._external)
    try:
        return func(self)
    finally:
        if ownsReticle:
            # The gun rotator stops with the arena and restores itself.
            reticle.releaseServerReticle(restoreAim=False)
