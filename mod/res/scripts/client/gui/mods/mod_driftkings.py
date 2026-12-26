# -*- coding: utf-8 -*-
"""The game calls init/fini; importing this entry point creates no services."""
import logging

_core = None


def init():
    global _core
    if _core is not None:
        return
    import driftkings
    from driftkings.regions import accepts
    try:
        from helpers import getClientVersion
        from realm import CURRENT_REALM
        if not accepts(driftkings, CURRENT_REALM, getClientVersion()):
            logging.getLogger('Driftkings.Loader').warning('Unsupported client identity. Driftkings disabled')
            return
    except Exception:
        logging.getLogger('Driftkings.Loader').warning('Client identity unavailable. Driftkings disabled')
        return
    from driftkings.core import Core
    core = Core()
    _core = core
    try:
        core.start()
    except Exception:
        logger = logging.getLogger('Driftkings.Loader')
        logger.exception('Driftkings startup failed')
        try:
            core.stop()
        except Exception:
            logger.exception('Driftkings cleanup after failed startup failed')
        finally:
            _core = None


def fini():
    global _core
    core, _core = _core, None
    if core is not None:
        core.stop()
