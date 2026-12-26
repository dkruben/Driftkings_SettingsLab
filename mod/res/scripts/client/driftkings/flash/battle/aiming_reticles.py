# -*- coding: utf-8 -*-
"""Native Flash crosshair containers, AS3 linkages and marker factories."""
import math

from account_helpers.settings_core.settings_constants import GRAPHICS, SPGAim
import aih_constants
from AvatarInputHandler import aih_global_binding
from constants import SERVER_TICK_LENGTH
import GUI
from gui import DEPTH_OF_GunMarker
from gui.battle_control.battle_constants import CROSSHAIR_VIEW_ID
from gui.Scaleform.daapi.view.battle.shared import SharedPage
from gui.Scaleform.daapi.view.battle.shared.crosshair import CrosshairPanelContainer, gm_factory
from gui.Scaleform.daapi.view.battle.shared.crosshair.gm_components import GunMarkerComponent, GunMarkersComponents
from gui.Scaleform.daapi.view.battle.shared.crosshair.gm_factory import _ControlMarkersFactory
from gui.Scaleform.daapi.view.battle.shared.crosshair.plugins import (_SETTINGS_KEY_TO_VIEW_ID, _SETTINGS_KEYS,
                                                                      _SETTINGS_VIEWS)
from gui.Scaleform.daapi.view.battle.shared.crosshair.settings import (CROSSHAIR_ITEM_PATH_FORMAT,
                                                                       CROSSHAIR_RADIUS_MC_NAME)
from gui.Scaleform.daapi.view.external_components import ExternalFlashSettings
from gui.Scaleform.genConsts.GUN_MARKER_VIEW_CONSTANTS import GUN_MARKER_VIEW_CONSTANTS
from helpers import dependency
import Math
from skeletons.account_helpers.settings_core import ISettingsCore
from skeletons.gui.battle_session import IBattleSessionProvider

from driftkings.core.hooks import override
from driftkings.game_constants import GUN_MARKER_TYPE
from driftkings.logger import get_logger

LOG = get_logger('Driftkings.Flash.Reticles')

ARTWORK_COLOUR = 0x35E0F2
VIEW_NAMES = {CROSSHAIR_VIEW_ID.ARCADE: 'arcade', CROSSHAIR_VIEW_ID.SNIPER: 'sniper',
              CROSSHAIR_VIEW_ID.STRATEGIC: 'strategic'}

# The Driftkings styles are drawn by the engine, because the engine rejects the markers of our movie.
# The engine applies colour and opacity to text and not to plain textures, so the pieces are characters of our own font.
# In the font file, the engine starts each character one row below the 'uvs' value, and adds a margin of one pixel
# unless 'effectsMargin' is 0.
TEXTURE_FONT = 'driftkings_reticle.font'
# Pixels of a character on the screen at 100 %, with the empty space around its piece. One pixel is one unit of the
# artwork in ReticleStyles.as. The font has twice as many, to stay sharp up to 200 %.
TEXTURE_SIZE = 24
# Measured in game, not taken from the client's code: the radius of the native circle for each pixel of native size.
# The size comes from a diameter (VehicleGunRotator), and the engine's own conversion to a circle is compiled code.
# EU #1011, T-34, sniper x16, stopped, aim closed, 2560x1440: size 87.5 px, native server circle 75.5 px (0.863).
TEXTURE_RADIUS = 0.86
# Name, direction from the aim, and the opacity option. As in the native reticle, 'mixing' is the circle and 'gunTag' is
# the marker in its middle. These styles have no circle line, so the four pieces around it stand for the circle.
TEXTURE_PIECES = (('top', 0, 1, 'mixing'), ('right', 1, 0, 'mixing'), ('bottom', 0, -1, 'mixing'),
                  ('left', -1, 0, 'mixing'), ('centre', 0, 0, 'gunTag'))
# For each style: one character for each piece, in the same order, the degrees that turn all the pieces clockwise around
# the aim, and the pixels from the edge of the circle to the middle of a piece. Any other style is the native reticle.
TEXTURE_STYLES = {
    1: ('ABCDE', 0, 6.0),  # Chevron
    2: ('FGHIJ', 0, 6.0),  # Arc
    3: ('KLMNO', 0, 7.5),  # Needle
    4: ('PPPPQ', 0, 7.5),  # Diamond
    5: ('RSTUV', 45, 4.5),  # Corners
    6: ('WXWXY', 0, 4.0),  # Dash
}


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


def _textOpacity(percent):
    """Give the value, from 0 to 255, that makes engine text cover this percentage of the ground.

    The engine has shown 50 % as about 75 %. Screenshots (EU #1011) match text that is drawn twice. This is a model:
    the cause in the engine is not known. Two layers of the returned value give the percentage. 0 and 100 do not change.
    """
    # The panel stays from 0 to 100, but a settings file edited by hand can hold any number.
    return 255.0 * (1.0 - math.sqrt(1.0 - min(max(percent, 0), 100) / 100.0))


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


class TextureGunMarker(GunMarkerComponent):
    """A server marker made of engine text around the dispersion circle.

    The engine moves the window with the native server provider. Python only sets the size when the server
    aim changes, and the engine animates it. The window exists from the first use of the view until destroy().
    """
    sessionProvider = dependency.descriptor(IBattleSessionProvider)
    serverState = aih_global_binding.bindRO(aih_global_binding.BINDING_ID.SERVER_GUN_MARKER_STATE)
    openWindows = 0

    def __init__(self, *args, **kwargs):
        super(TextureGunMarker, self).__init__(*args, **kwargs)
        self._window = self._mover = None
        self._pieces = []
        self._pieceSize = TEXTURE_SIZE
        self._gap = 0.0
        self._crosshair = None
        self._isShown = False
        self._isBroken = False
        self._isSampled = False

    def getViewSettings(self):
        # The native container then leaves this marker out of the movie.
        return super(TextureGunMarker, self).getViewSettings()._replace(hasView=True)

    def setActive(self, active):
        self._isActive = active
        self._guard(self._update)

    def setShown(self, shown):
        self._isShown = shown
        self._guard(self._update)

    def setScale(self, scale):
        super(TextureGunMarker, self).setScale(scale)
        self._guard(self._update)

    def setDataProvider(self, markerType, dataProvider):
        super(TextureGunMarker, self).setDataProvider(markerType, dataProvider)
        self._guard(self._update)

    def destroy(self):
        self._guard(self._close)
        super(TextureGunMarker, self).destroy()

    def _guard(self, action, *args):
        # An error must not reach the native aim code, and a broken marker is not tried again.
        if self._isBroken:
            return
        try:
            action(*args)
        except Exception:
            self._isBroken = True
            LOG.exception('Could not draw the texture marker')
            try:
                self._close()
            except Exception:
                LOG.exception('Could not remove the texture marker')

    def _update(self):
        if not (self._isActive and self._isShown and self._dataProvider is not None):
            self._hide()
            return
        if self._window is None:
            self._open()
        self._window.size = GUI.screenResolution()[:2]
        for item, _, _, _ in self._pieces:
            item.size = (self._pieceSize * self._scale, self._pieceSize * self._scale)
        position = GUI.WorldToClipMP()
        position.target = self._dataProvider.positionMatrixProvider
        position.onlyFront = True
        self._mover.target = position
        if self._crosshair is None:
            self._crosshair = self.sessionProvider.shared.crosshair
            self._crosshair.onGunMarkerStateChanged += self._onStateChanged
        self._resize(self.serverState[0].size, 0.0)

    def _hide(self):
        if self._crosshair is not None:
            self._crosshair.onGunMarkerStateChanged -= self._onStateChanged
            self._crosshair = None
        if self._window is not None:
            self._window.visible = False
            self._mover.target = None

    def _open(self):
        window = GUI.Window('')
        window.materialFX = GUI.Simple.eMaterialFX.SOLID
        window.visible = False
        self._mover = self._prepare(window)
        self._pieces = []
        settings = reticle.customServerReticleSettings
        colour = _colour(settings['colour'])
        # Only the pieces change size. Their middle stays at the same distance from the circle.
        self._pieceSize = TEXTURE_SIZE * settings['size'] / 100.0
        symbols, angle, self._gap = TEXTURE_STYLES[settings['style']]
        sine, cosine = math.sin(math.radians(angle)), math.cos(math.radians(angle))
        for symbol, (name, x, y, option) in zip(symbols, TEXTURE_PIECES):
            opacity = _textOpacity(settings[option])
            # A piece without opacity is not created, so no later change of view can show it.
            if not opacity:
                continue
            item = GUI.Text(symbol)
            default = item.font
            item.font = TEXTURE_FONT
            if item.font == default:
                # The engine goes back to its own font, which would draw letters.
                raise ValueError('The engine did not load ' + TEXTURE_FONT)
            item.explicitSize = True
            item.materialFX = GUI.Simple.eMaterialFX.BLEND
            item.filterType = GUI.Simple.eFilterType.LINEAR
            # From 0 to 255. White takes the colour, and the black outline stays black.
            item.colour = (float(colour >> 16), float(colour >> 8 & 255), float(colour & 255),
                           opacity)
            self._pieces.append((item, self._prepare(item), x * cosine + y * sine, y * cosine - x * sine))
            window.addChild(item, name)
        window.position[2] = DEPTH_OF_GunMarker
        GUI.addRoot(window)
        self._window = window
        TextureGunMarker.openWindows += 1
        LOG.info('Texture marker created: mode=%s open=%d style=%d colour=#%06X size=%s%% circle=%s%% marker=%s%%',
                 self._mode(), TextureGunMarker.openWindows, settings['style'], colour, settings['size'],
                 settings['mixing'], settings['gunTag'])

    @staticmethod
    def _prepare(item):
        item.heightMode = item.widthMode = GUI.Simple.eSizeMode.PIXEL
        item.verticalPositionMode = item.horizontalPositionMode = GUI.Simple.ePositionMode.CLIP
        mover = GUI.MatrixShader()
        mover.blend = True
        mover.eta = 0.0
        item.addShader(mover, 'mover')
        return mover

    def _close(self):
        window, self._window = self._window, None
        if window is not None:
            # First of all, so that no later error can leave the marker on the screen.
            GUI.delRoot(window)
            TextureGunMarker.openWindows -= 1
            LOG.info('Texture marker removed: mode=%s open=%d', self._mode(), TextureGunMarker.openWindows)
            self._mover.target = None
            self._pieces = []
        self._hide()

    def _onStateChanged(self, markerType, state, *_):
        if markerType == GUN_MARKER_TYPE.SERVER:
            self._guard(self._onServerSize, state.size)

    def _onServerSize(self, size):
        radius = self._resize(size, SERVER_TICK_LENGTH)
        if radius is not None and not self._isSampled:
            self._isSampled = True
            width, height = GUI.screenResolution()[:2]
            # The correction is already part of the size. It is shown only to read the sample.
            LOG.info('Texture marker size: mode=%s size=%.1f radius=%.1f screen=%dx%d scale=%.1f correction=%.3f',
                     self._mode(), size, radius, width, height, self._scale, reticle.reticleScaleFactor)

    def _resize(self, size, duration):
        """Place the pieces around the circle that the game draws for this native size in pixels."""
        if size <= 0:
            return None
        width, height = GUI.screenResolution()[:2]
        # The native provider applies the same limits to its own circle.
        size = min(max(size, aih_constants.GUN_MARKER_MIN_SIZE * self._scale), min(width, height))
        radius = TEXTURE_RADIUS * size
        distance = 2.0 * (radius + self._gap * self._scale)
        for _, mover, x, y in self._pieces:
            # The screen goes from -1 to 1 in both directions.
            place = Math.Matrix()
            place.setTranslate(Math.Vector3(x * distance / width, y * distance / height, 0.0))
            mover.target = place
            mover.eta = duration
        self._window.visible = True
        return radius

    def _mode(self):
        return VIEW_NAMES.get(self._viewID, self._viewID)


class TextureCrosshairContainer(ArtworkCrosshairContainer):
    """Texture markers live outside the movie, so this container passes its own visibility on to them."""
    def __init__(self, *args, **kwargs):
        super(TextureCrosshairContainer, self).__init__(*args, **kwargs)
        self._isShown = True

    def setVisible(self, visible):
        super(TextureCrosshairContainer, self).setVisible(visible)
        self._isShown = visible
        self._showMarkers(self._CrosshairPanelContainer__gunMarkers)

    def active(self, state):
        super(TextureCrosshairContainer, self).active(state)
        self._showMarkers(self._CrosshairPanelContainer__gunMarkers)

    def _installMarkers(self, markers):
        self._showMarkers(markers)
        super(TextureCrosshairContainer, self)._installMarkers(markers)

    def _showMarkers(self, markers):
        if markers is not None:
            for item in markers.getViewSettings():
                markers.getComponentByName(item.name).setShown(self._isShown and self.isActive)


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


class _TextureServerMarkersFactory(_CustomServerControlMarkersFactory):
    """The same server markers, providers and names, drawn with textures."""
    def _createMarker(self, componentClass, viewId, markerType, dataProvider, name, isActive=False):
        return super(_TextureServerMarkersFactory, self)._createMarker(
            TextureGunMarker, viewId, markerType, dataProvider, name, isActive)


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


def _createTextureComponents(markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_TextureServerMarkersFactory(markersInfo, vehiclesInfo, None).create(enableSpgStrategicReticle))


def _overrideTextureComponents(components, markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_TextureServerMarkersFactory(markersInfo, vehiclesInfo, components).create(enableSpgStrategicReticle))


def _createStrategicComponents(markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_StrategicServerMarkersFactory(markersInfo, vehiclesInfo, None).create(enableSpgStrategicReticle))


def _overrideStrategicComponents(components, markersInfo, vehiclesInfo, enableSpgStrategicReticle):
    return GunMarkersComponents(_StrategicServerMarkersFactory(markersInfo, vehiclesInfo, components).create(enableSpgStrategicReticle))


def GetCustomServerCrosshair(customSettings, enableSpgStrategicReticle):
    return CustomCrosshairContainer(_createComponents, _overrideComponents, customSettings, enableSpgStrategicReticle)


def getServerCrosshairs(customSettings, enableSpgStrategicReticle):
    """The containers that show the server reticle in the player's chosen style."""
    if customSettings['style'] not in TEXTURE_STYLES:
        return [GetCustomServerCrosshair(customSettings, enableSpgStrategicReticle)]
    containers = [TextureCrosshairContainer(_createTextureComponents, _overrideTextureComponents, customSettings, False)]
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
