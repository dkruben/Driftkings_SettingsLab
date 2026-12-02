"""Advisory release state for build_tools/release.py.

The state records what was observed and which operation ran. It never authorizes anything: every decision is
re-derived from the actual files, signatures, GitHub resources and approvals. It contains no key material,
credentials or tokens.

Layout: build/release_state/<version>.json (state) and build/release_state/<version>.lock (operation lock).
Both are under build/, which is git-ignored, and never inside a promoted or signed artifact directory.
"""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
STATE_SCHEMA = 1
STATE_DIRECTORY = ROOT / 'build' / 'release_state'
VERSION_PATTERN = re.compile(r'\A(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-(beta|rc)\.[1-9][0-9]*)?\Z')
# Fields whose mismatch with the observed release makes a stored state stale.
IDENTITY_FIELDS = ('version', 'channel', 'commit', 'target', 'inventorySha256', 'recordSha256')
REQUIRED_FIELDS = ('schema', 'version', 'channel', 'stages', 'draft', 'updatedAt') + IDENTITY_FIELDS


class StateError(ValueError):
    """Raised for a request the state layer cannot honour: a bad version, or a second concurrent operation."""


def valid_version(version):
    if not isinstance(version, str) or VERSION_PATTERN.match(version) is None:
        raise StateError('Invalid release version: %r' % (version,))
    return version


def state_path(version, directory=None):
    return Path(directory or STATE_DIRECTORY) / (valid_version(version) + '.json')


def read_state(version, directory=None):
    """Return (status, data): status is 'missing', 'corrupt' or 'ok'. Never writes."""
    path = state_path(version, directory)
    if not path.exists():
        return 'missing', None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError):
        return 'corrupt', None
    if not isinstance(data, dict) or any(key not in data for key in REQUIRED_FIELDS):
        return 'corrupt', None
    if data['schema'] != STATE_SCHEMA or data['version'] != version or not isinstance(data['stages'], dict):
        return 'corrupt', None
    return 'ok', data


def write_state(version, data, directory=None):
    """Atomic replace: write a unique temporary file in the same folder, fsync it, then os.replace.

    A crash or an error before os.replace leaves the previous state untouched; the temporary file is removed.
    """
    path = state_path(version, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.%s.%s.tmp' % (path.name, uuid.uuid4().hex))
    try:
        with temporary.open('wb') as stream:
            stream.write((json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    except BaseException:
        if temporary.exists():
            temporary.unlink()
        raise
    return path


def quarantine(version, directory=None):
    """Move a corrupt state aside, keeping its bytes for inspection. Nothing is deleted."""
    path = state_path(version, directory)
    if not path.exists():
        return None
    target = path.with_name('%s.corrupt-%s' % (path.name, time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())))
    os.replace(str(path), str(target))
    return target


def new_state(version, channel, commit, target, inventory_sha256, record_sha256):
    return dict(schema=STATE_SCHEMA, version=version, channel=channel, commit=commit, target=target,
                inventorySha256=inventory_sha256, recordSha256=record_sha256, stages={}, draft=None,
                next=None, updatedAt=_now())


def stale_fields(state, observed):
    """Identity fields whose stored value differs from the observed one (None means not yet observed)."""
    return sorted(field for field in IDENTITY_FIELDS
                  if observed.get(field) is not None and state.get(field) is not None
                  and state[field] != observed[field])


def record_stage(state, name, evidence):
    """Store the observed evidence of one completed stage. Evidence holds references and digests only."""
    state['stages'][name] = dict(evidence=evidence, observedAt=_now())
    state['updatedAt'] = _now()
    return state


REPOSITORY_LOCK = 'repository'   # shared by every version: one checkout, one build/runs, one signing root


def lock_path(name, directory=None):
    name = name if name == REPOSITORY_LOCK else valid_version(name)
    return Path(directory or STATE_DIRECTORY) / (name + '.lock')


def pid_alive(pid):
    """Diagnostic only: True, False, or None when unknown. Never used to remove a lock."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == 'nt':
        listing = subprocess.run(['tasklist', '/FI', 'PID eq %d' % pid, '/FO', 'CSV', '/NH'], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, universal_newlines=True).stdout
        return ('"%d"' % pid) in listing
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class OperationLock(object):
    """Exclusive lock by name: a release version, or REPOSITORY_LOCK for the shared checkout and signing root.

    O_EXCL creation is atomic on local filesystems. A lock left by an interrupted run is reported with its owner,
    host, start time and whether that process still runs; it is never removed automatically, because removing it
    could let a second operation run beside a live one. The operator deletes it by hand once the owner is gone.
    """
    def __init__(self, name, directory=None):
        self.path = lock_path(name, directory)
        self.token = uuid.uuid4().hex
        self.held = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise StateError('Another release operation holds %s (%s). Wait for it to finish. If it was interrupted '
                             'and the owner process is gone, delete %s by hand and run again; nothing removes it '
                             'automatically.' % (self.path.name, self.describe(), self.path))
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps(dict(pid=os.getpid(), host=socket.gethostname(), started=_now(),
                                         token=self.token)))
            stream.flush()
            os.fsync(stream.fileno())
        self.held = True
        return self

    def __exit__(self, kind, value, trace):
        if self.held and self.owned():
            self.path.unlink()
        self.held = False
        return False

    def owned(self):
        try:
            return json.loads(self.path.read_text(encoding='utf-8')).get('token') == self.token
        except (OSError, ValueError):
            return False

    def describe(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return 'owner unreadable'
        host = data.get('host')
        if host == socket.gethostname():
            running = {True: 'process running', False: 'no such process', None: 'process unknown'}[
                pid_alive(data.get('pid'))]
        else:
            running = 'owner on host %s, cannot be checked here' % host
        return 'pid %s, started %s, %s' % (data.get('pid'), data.get('started'), running)


def _now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
