# -*- coding: utf-8 -*-
"""Side-effect-free client policy. Package constants are generated from the selected build."""
import re

try:
    _TEXT = (basestring,)
except NameError:
    _TEXT = (str,)


def canonical_realm(value):
    if not isinstance(value, _TEXT):
        return ''
    code = value.strip()
    # Unicode uppercasing can turn a non-ASCII lookalike into a valid realm.
    if any(ord(char) > 127 for char in code):
        return ''
    code = code.upper()
    return 'ASIA' if code == 'SEA' else code


def accepts(package, realm, version, updates=False):
    """Check identity before importing Core or creating a network transport."""
    code = canonical_realm(realm)
    realms = getattr(package, 'RUNTIME_REALMS', ())
    development = getattr(package, 'DEVELOPMENT_ONLY', False)
    if not isinstance(realms, tuple) or not isinstance(development, bool):
        return False
    if updates and development:
        return False
    allowed = ('CT',) if development and code == 'CT' else ('EU', 'NA', 'ASIA', 'CN')
    if code not in realms or any(item not in allowed for item in realms):
        return False
    if not isinstance(version, _TEXT):
        return False
    match = re.match(r'\A\s*v\.([0-9]+(?:\.[0-9]+){3})( Common Test)? #[0-9]+\s*\Z', version)
    return bool(match and match.group(1) == getattr(package, 'GAME_VERSION', None)
                and bool(match.group(2)) == (code == 'CT'))
