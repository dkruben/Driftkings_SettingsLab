# -*- coding: utf-8 -*-
"""Native Flash crosshair containers, AS3 linkages and marker factories."""
from account_helpers.settings_core.settings_constants import GRAPHICS, SPGAim
from gui.Scaleform.daapi.view.battle.shared import SharedPage
from gui.Scaleform.daapi.view.battle.shared.crosshair import CrosshairPanelContainer, gm_factory
from gui.Scaleform.daapi.view.battle.shared.crosshair.gm_components import GunMarkersComponents
from gui.Scaleform.daapi.view.battle.shared.crosshair.gm_factory import _ControlMarkersFactory
from gui.Scaleform.daapi.view.battle.shared.crosshair.plugins import (_SETTINGS_KEY_TO_VIEW_ID, _SETTINGS_KEYS,
                                                                      _SETTINGS_VIEWS)
from gui.Scaleform.daapi.view.battle.shared.crosshair.settings import CROSSHAIR_ITEM_PATH_FORMAT, CROSSHAIR_RADIUS_MC_NAME
from gui.Scaleform.daapi.view.external_components import ExternalFlashSettings
from gui.Scaleform.genConsts.GUN_MARKER_VIEW_CONSTANTS import GUN_MARKER_VIEW_CONSTANTS
from gui.battle_control.battle_constants import CROSSHAIR_VIEW_ID
from helpers import dependency
from skeletons.account_helpers.settings_core import ISettingsCore

from driftkings.core.hooks import override
from driftkings.game_constants import GUN_MARKER_TYPE
from driftkings.logger import get_logger

LOG = get_logger('Driftkings.Flash.Reticles')

# Style 0 is the native reticle. The others are the movie's own styles, counted from 1.
NATIVE_STYLE = 0
ARTWORK_STYLES = 6
ARTWORK_COLOUR = 0x35E0F2
VIEW_NAMES = {CROSSHAIR_VIEW_ID.ARCADE: 'arcade', CROSSHAIR_VIEW_ID.SNIPER: 'sniper',
              CROSSHAIR_VIEW_ID.STRATEGIC: 'strategic'}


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
        created = [item.name for item in markers.getViewSettings() if not item.hasView]
        try:
            self._CrosshairPanelContainer__setGunMarkers(markers)
            self._logMarkers(markers, created)
            if all(item.hasView for item in markers.getViewSettings()):
                return
        except (AttributeError, RuntimeError, TypeError) as error:
            LOG.exception('Could not attach the optional server marker views')
            self._logMarkers(markers, created, error)
        # Flash draws a marker before the view is attached, and the native cleanup skips markers without a view.
        for item in markers.getViewSettings():
            if not item.hasView:
                self.as_destroyGunMarkerS(item.name)
        self._CrosshairPanelContainer__clearGunMarkers()
        self._CrosshairPanelContainer__setGunMarkers(GunMarkersComponents(()))

    def _logMarkers(self, markers, created, error=None):
        # Temporary diagnostic: what Python and the engine find for each new marker. It changes nothing.
        try:
            for item in markers.getViewSettings():
                if item.name not in created:
                    continue
                path = CROSSHAIR_ITEM_PATH_FORMAT.format(item.name)
                if item.hasView:
                    result = 'accepted'
                elif error is not None and path in str(error):
                    result = 'rejected'
                else:
                    # Not called, or it failed with an error that does not name this marker.
                    result = 'no result'
                strategic = item.viewID == CROSSHAIR_VIEW_ID.STRATEGIC
                LOG.info('Marker check: movie=%s style=%s mode=%s path=%s marker=%s %s=%s %s=%s',
                         self.EXTERNAL_FLASH_SETTINGS.url, self.customSettings.get('style'),
                         VIEW_NAMES.get(item.viewID, item.viewID), path, self._findMember(path),
                         CROSSHAIR_RADIUS_MC_NAME, self._findMember(path + '.' + CROSSHAIR_RADIUS_MC_NAME),
                         'WGSPGCrosshairFlash' if strategic else 'WGCrosshairFlash', result)
        except Exception as failure:
            LOG.warning('Marker check failed: %r', failure)

    def _findMember(self, path):
        # Python may not resolve the engine's _level0 prefix, so a missing object is also tried without it.
        if self.getMember(path):
            return 'found'
        if self.getMember(path.replace('_level0.', '', 1)):
            return 'found without _level0'
        return 'missing'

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


def _colour(value):
    try:
        return int(value.lstrip('#'), 16) & 0xFFFFFF
    except (AttributeError, ValueError):
        return ARTWORK_COLOUR


class ArtworkCrosshairContainer(CustomCrosshairContainer):
    """Server markers with Driftkings artwork. The movie draws markers and no other crosshair part."""
    EXTERNAL_FLASH_SETTINGS = ExternalFlashSettings('driftkingsServerReticle', 'driftkingsreticle.swf', 'root.main', None)
    # They place, hide and feed the markers. Every other plugin needs the native movie.
    PLUGINS = ('core', 'events', 'gunMarkersInvalidate')

    def _getPlugins(self):
        native = super(ArtworkCrosshairContainer, self)._getPlugins()
        return dict((name, native[name]) for name in self.PLUGINS)

    def createComponent(self, *args, **kwargs):
        super(ArtworkCrosshairContainer, self).createComponent(*args, **kwargs)
        # Without an init callback the plugins start at once, and they need the pixel size modes set here.
        self._CrosshairPanelContainer__configure()

    def _populate(self):
        settings = self.customSettings
        self.flashObject.as_setStyle(settings['style'] - 1, _colour(settings['colour']), settings['size'] / 100.0,
                                     settings['mixing'] / 100.0, settings['gunTag'] / 100.0)
        super(ArtworkCrosshairContainer, self)._populate()

    def _setSharedLayout(self):
        pass

    def as_setViewS(self, viewId, settingId):
        pass

    def as_setSizeS(self, width, height):
        pass

    def as_recreateDeviceS(self, offsetX, offsetY):
        pass

    def as_setZoomS(self, zoomStr, zoomFactor):
        pass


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


class _StrategicServerMarkersFactory(_CustomServerControlMarkersFactory):
    """Only the SPG strategic view, which the artwork does not cover."""
    def _createArcadeMarker(self, markerType, name):
        return None

    def create(self, enableSpgStrategicReticle):
        if not self._vehicleInfo.isSPG():
            return ()
        return super(_StrategicServerMarkersFactory, self).create(enableSpgStrategicReticle)

    def _createSPGMarkers(self):
        return tuple(marker for marker in super(_StrategicServerMarkersFactory, self)._createSPGMarkers()
                     if marker is not None)


def _createComponents(markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_CustomServerControlMarkersFactory(markersInfo, vehiclesInfo, None).create(enableSpgStrategicReticle))


def _overrideComponents(components, markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_CustomServerControlMarkersFactory(markersInfo, vehiclesInfo, components).create(enableSpgStrategicReticle))


def _createStrategicComponents(markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_StrategicServerMarkersFactory(markersInfo, vehiclesInfo, None).create(enableSpgStrategicReticle))


def _overrideStrategicComponents(components, markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_StrategicServerMarkersFactory(markersInfo, vehiclesInfo, components).create(enableSpgStrategicReticle))


def GetCustomServerCrosshair(customSettings, enableSpgStrategicReticle):
    return CustomCrosshairContainer(_createComponents, _overrideComponents, customSettings, enableSpgStrategicReticle)


def getServerCrosshairs(customSettings, enableSpgStrategicReticle):
    """The containers that show the server reticle in the player's chosen style."""
    if not NATIVE_STYLE < customSettings['style'] <= ARTWORK_STYLES:
        return [GetCustomServerCrosshair(customSettings, enableSpgStrategicReticle)]
    containers = [ArtworkCrosshairContainer(_createComponents, _overrideComponents, customSettings, False)]
    if enableSpgStrategicReticle:
        containers.append(CustomCrosshairContainer(_createStrategicComponents, _overrideStrategicComponents,
                                                   customSettings, True))
    return containers


@override(SharedPage, '__init__')
def new_SharedPage_init(func, self, components=None, external=None):
    func(self, components, external)
    if any(isinstance(item, CustomCrosshairContainer) for item in self._external):
        return
    try:
        if reticle.prepareServerReticle():
            self._external.extend(getServerCrosshairs(reticle.customServerReticleSettings,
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
