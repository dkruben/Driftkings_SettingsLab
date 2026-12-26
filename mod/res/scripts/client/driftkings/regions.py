# -*- coding: utf-8 -*-
"""Side-effect-free client policy. Package constants are generated from the selected build."""
import re

try:
    _TEXT = (basestring,)
except NameError:
    _TEXT = (str,)


def canonical_realm(value):
    code = value.strip().upper() if isinstance(value, _TEXT) else ''
    return 'ASIA' if code == 'SEA' else code


def accepts(package, realm, version, updates=False):
    """Check identity before importing Core or creating a network transport."""
    code = canonical_realm(realm)
    if not code or code not in getattr(package, 'RUNTIME_REALMS', ()):
        return False
    development = getattr(package, 'DEVELOPMENT_ONLY', False)
    if (updates and development) or (code == 'CT' and (updates or not development)):
        return False
    if not isinstance(version, _TEXT):
        return False
    match = re.match(r'\A\s*v\.([0-9]+(?:\.[0-9]+){3})( Common Test)? #[0-9]+\s*\Z', version)
    return bool(match and match.group(1) == getattr(package, 'GAME_VERSION', None)
                and bool(match.group(2)) == (code == 'CT'))
