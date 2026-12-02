# -*- coding: utf-8 -*-
"""K2 schedule worker (Python 2.7, run by build_tools/k2_validation.py). Not an operator command.

Parameterized port of the v0.1.9 isolated harness step "run_schedule.py": the real client updater modules stage the
candidate distribution in a disposable game tree and arm the helper through Installer.schedule, exactly as the
previous stable client would. The helper resources come from the previous stable package (what an installed client
launches). The launcher only records its arguments: nothing is started here, no network is used, no game runs.

Usage: python2.7 -B k2_schedule_worker.py <request.json>; prints one JSON object.
Request: client (res/scripts/client path), game (disposable game root), candidate (promoted candidate folder),
previousWotmod (verified previous package), installed (previous version), channel, gameVersion.
"""
import hashlib
import json
import os
import shutil
import sys
import zipfile


def sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def main(path):
    with open(path, 'rb') as stream:
        request = json.loads(stream.read().decode('utf-8'))
    sys.path.insert(0, request['client'])
    from driftkings.core.updater import installer as inst
    from driftkings.core.updater import manifest as mf
    from driftkings.core.updater import windows_files as wf

    game, candidate = request['game'], request['candidate']
    with open(os.path.join(candidate, 'release.json'), 'rb') as stream:
        manifest = mf.Manifest(json.loads(stream.read().decode('utf-8')))
    distribution = manifest.download.rsplit('/', 1)[-1]
    source = os.path.join(candidate, distribution)
    if not os.path.isfile(source):
        raise ValueError('Candidate folder has no updater payload %s' % distribution)
    archive = zipfile.ZipFile(request['previousWotmod'])
    resources = dict((name, archive.read('res/' + name)) for name in (
        inst.HELPER_RESOURCE, inst.INFO_RESOURCE,
        'gui/driftkings/windows-files/Driftkings.WindowsFiles.exe', 'gui/driftkings/windows-files/helper.json'))
    archive.close()
    captured = []

    def capture(args, **options):
        captured.append([str(item) for item in args])
        return None

    wf.initialize(lambda name: resources[name], game)   # the previous client's own Windows validator
    try:
        installer = inst.Installer(game, resource_reader=lambda name: resources[name], launcher=capture)
        stage = os.path.join(installer.cache, 'download-' + manifest.version.text)
        if not os.path.isdir(stage):
            os.makedirs(stage)
        ready = os.path.join(stage, inst.READY)
        shutil.copy(source, ready)
        shutil.copy(os.path.join(candidate, 'release.json'), os.path.join(stage, 'release.json'))
        scheduled = installer.schedule(ready, request['gameVersion'], request['channel'], lambda: True,
                                       installed=request['installed'])
    finally:
        wf.close()
    ticket_path = os.path.join(stage, 'install.json')
    ticket = None
    if os.path.isfile(ticket_path):
        with open(ticket_path, 'rb') as stream:
            ticket = json.loads(stream.read().decode('utf-8'))
    helper = os.path.join(stage, 'Driftkings.UpdateInstaller.exe')
    return dict(scheduled=scheduled is True, launchArgs=captured[0] if captured else None, stage=stage,
                distribution=dict(name=distribution, sha256=sha(ready), size=os.path.getsize(ready)),
                ticketSchema=(ticket or {}).get('schema'), version=manifest.version.text,
                helperStagedSha256=sha(helper) if os.path.isfile(helper) else None)


if __name__ == '__main__':
    try:
        sys.stdout.write(json.dumps(main(sys.argv[1]), sort_keys=True))
    except Exception as error:   # reported to the executor, which records the phase as failed
        sys.stdout.write(json.dumps(dict(error='%s: %s' % (type(error).__name__, error))))
        sys.exit(1)
