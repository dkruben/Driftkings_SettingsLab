"""Publish a stable release, rebuilt from source and signed anew.

Two routes; a beta is optional:

  Direct stable (no beta required)
    python build_tools/promote_release.py prepare --stable <X.Y.Z>
    python build_tools/promote_release.py build --stable <X.Y.Z> --target <target>
    python build_tools/promote_release.py check --stable <X.Y.Z> --record <file> --commit <sha> --digest <full>
    python build_tools/promote_release.py publish --stable <X.Y.Z> --record <file> --target <target>

  Beta-backed stable (optional)
    python build_tools/promote_release.py check --beta <beta> --commit <sha> --digest <digest>
    python build_tools/promote_release.py build --beta <beta> --target <target>
    python build_tools/promote_release.py publish --beta <beta> --confirm v<stable>@<artifacts digest>

`build` produces the signed candidate in the run output, stamps it and promotes it into build/releases.
`publish` without --confirm only previews; nothing is uploaded until the approval and the confirmation match.

Approvals bind complete SHA-256 digests of the inventory and of the validation record. The protected
stable-release environment and its required reviewers are always required; the direct route has no waiver.
Compilation needs the game client and the signing key is offline, so publication stays local. Traceability
is the promotion.json release asset: the updater rejects unknown fields, so it must not enter release.json.
"""
import argparse
import base64
import binascii
import calendar
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools.compiler import artifact_files, override_version, sync_release_version, version_contract
from build_tools.package_tools import sha, write_json
from build_tools.publish_release import (create_release, github_json, prepare, releases_for_tag, require_green_ci,
                                         signature_module)
from build_tools.publication_state import eligible_for_signing
from build_tools.sign_release import INVENTORY_SIGNATURE, LOCAL_REPORT_FIELDS, sign_folder
from build_tools.update_release import tag_commit
from build_tools.validate_build_data import production_realms, read_json, report_target, require, target_spec
from build_tools.validation_record import MAX_RECORD, RECORD_FOLDER, evaluate, stable_target

STABLE_BRANCH = 'main'
GATE_WORKFLOW = 'promotion-gate.yml'
GATE_JOB = 'Environment approval'
GATE_ENVIRONMENT = 'stable-release'
# Beta approvals created before complete digests were required keep their abbreviated titles, and only these
# historical versions may still be matched that way. Every new approval binds the complete SHA-256.
LEGACY_BETA_VERSIONS = frozenset(('0.1.7-beta.2',))
PROVENANCE = 'promotion.json'
BUILD_STAMP = '.promotion-build.json'
RELEASE_DATA = 'build_data/release.json'
VOLATILE_RELEASE_FIELDS = ('version', 'channel', 'changelog')
# Paths a stable may change after its beta: none of them reaches the package. Anything else needs a new beta.
ALLOWED_PREFIXES = ('docs/', 'tests/', '.github/ISSUE_TEMPLATE/')
ALLOWED_FILES = frozenset(('README.md', 'CONTRIBUTING.md', 'SECURITY.md', RELEASE_DATA,
                           '.github/workflows/promotion-gate.yml', 'build_tools/promote_release.py',
                           'build_tools/publish_release.py', 'build_tools/sign_release.py',
                           'build_tools/update_release.py', 'build_tools/validation_record.py',
                           'build_tools/sign_candidate.py', '.gitignore'))


class Context(object):
    """The repository and GitHub as seen by the checks; tests replace these calls."""
    root = ROOT

    def __init__(self):
        self.release = read_json(ROOT / RELEASE_DATA)
        self.repository = self.release['repository']
        self.version_source = self.release['version_source']

    def git(self, *args):
        return subprocess.check_output(['git'] + list(args), cwd=ROOT).decode('utf-8').strip()

    def read(self, commit, path):
        """A file exactly as committed, never as it is in the working tree."""
        return subprocess.check_output(['git', 'show', '%s:%s' % (commit, path)], cwd=ROOT).decode('utf-8')

    def is_ancestor(self, ancestor, commit):
        return subprocess.run(['git', 'merge-base', '--is-ancestor', ancestor, commit], cwd=ROOT).returncode == 0

    def query(self, path, missing_ok=False):
        return github_json(path, missing_ok)

    def tag_commit(self, tag):
        refs = self.git('ls-remote', 'origin', 'refs/tags/' + tag, 'refs/tags/%s^{}' % tag)
        return tag_commit(refs, tag) if refs else None

    def download(self, asset, target):
        with Path(target).open('wb') as stream:
            result = subprocess.run(['gh', 'api', '-H', 'Accept: application/octet-stream',
                                     'repos/%s/releases/assets/%s' % (self.repository, asset['id'])],
                                    cwd=ROOT, stdout=stream, stderr=subprocess.PIPE)
        require(result.returncode == 0, 'Could not download release asset ' + asset['name'])

    def compile_candidate(self, version, target, channel='stable'):
        """Compile the WOTMOD and attach the installer. Reads no signing material."""
        built = subprocess.run([sys.executable, '-B', str(ROOT / 'build_tools/compiler.py'), '--mode', 'release',
                                '--target', target, '--version', version, '--channel', channel],
                               cwd=ROOT, check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout
        match = re.search(r'(?m)^  output:\s+(.+)$', built)
        require(match is not None, 'The compiler did not report its run output')
        folder = Path(match.group(1).strip())
        subprocess.run([sys.executable, '-B', str(ROOT / 'build_tools/build_installer.py'), '--artifacts', str(folder),
                        '--compile', '--attach-to-release'], cwd=ROOT, check=True)
        return folder

    def run_artifact_suite(self, folder):
        subprocess.run([sys.executable, '-B', str(ROOT / 'tests/run_python.py'), '--suite', 'artifacts',
                        '--wotmod', str(folder / 'driftkings.wotmod')], cwd=ROOT, check=True)

    def compile_unsigned(self, version, target, channel='stable'):
        """Unsigned route: compile, attach the installer and run the artifact suite. Stops before any signature."""
        folder = self.compile_candidate(version, target, channel)
        self.run_artifact_suite(folder)
        return folder

    def compile(self, stable, key, target):
        """Legacy combined route: it needs the private seed on this host. Prefer compile_unsigned and finalize."""
        require(key.is_file(), 'Local release signing key is missing')
        require(subprocess.run(['git', 'ls-files', '--error-unmatch', str(key)], cwd=ROOT,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0,
                'The signing key is tracked by git; stop and rotate it')
        folder = self.compile_candidate(stable, target)
        sign_folder(folder, key)
        self.run_artifact_suite(folder)
        return folder

    def promote(self, folder, version):
        """Copy the frozen run output into build/releases; the compiler refuses unless it is stamped and signed."""
        subprocess.run([sys.executable, '-B', str(ROOT / 'build_tools/compiler.py'), '--promote-run',
                        str(folder.parent)], cwd=ROOT, check=True)
        return release_folder(version)

    def create_draft(self, command, files, manifest):
        create_release(command + ['--draft'], files, manifest)

    def publish_draft(self, release):
        subprocess.run(['gh', 'api', '-X', 'PATCH', 'repos/%s/releases/%s' % (self.repository, release['id']),
                        '-F', 'draft=false', '-F', 'prerelease=false', '-f', 'make_latest=true'],
                       cwd=ROOT, check=True, stdout=subprocess.DEVNULL)

    def viewer(self):
        return self.query('user')['login']

    def stable_authorization(self, version, commit, inventory_digest, record_sha256):
        """The protected approval of this exact stable candidate (see stable_authorization)."""
        return stable_authorization(self, version, commit, inventory_digest, record_sha256)


def stable_folder(stable):
    config = read_json(ROOT / 'build_data/build_config.json')
    return ROOT / config['package']['release_root'] / 'stable' / stable


def release_folder(version):
    """Canonical promoted folder of a candidate, under its own channel: beta or stable."""
    channel = 'beta' if version_contract().Version(version).prerelease else 'stable'
    config = read_json(ROOT / 'build_data/build_config.json')
    return ROOT / config['package']['release_root'] / channel / version


def record_location(beta):
    return '%s/%s-validation.md' % (RECORD_FOLDER, beta)


def artifacts_digest(folder):
    """Short identity of a build: SHA256SUMS.txt covers the report, the manifest and every artifact."""
    return sha(folder / 'SHA256SUMS.txt')[:16]


def publication_token(tag, inventory_sha256):
    """What `publish --confirm` must equal: the stable tag and the first 16 hex digits of the inventory digest.
    The release manager and this tool both use it, so the printed preview and the accepted token never differ."""
    return '%s@%s' % (tag, inventory_sha256[:16])


def gate_title(beta, commit, digest):
    """Beta route. Must match run-name in .github/workflows/promotion-gate.yml."""
    return 'Promotion %s @ %s # %s' % (beta, commit, digest)


# The workflow_dispatch payload is limited by GitHub; a record above this size cannot be dispatched as an input.
MAX_GATE_RECORD = 60000


def record_digest(text):
    """Complete SHA-256 identity of a validation record. Trailing newlines are not part of the identity:
    shells and the gate may add or strip one. The approval title carries this full digest."""
    return hashlib.sha256((text.rstrip('\n') + '\n').encode('utf-8')).hexdigest()


def artifacts_digest_full(folder):
    """Complete SHA-256 of the candidate inventory (SHA256SUMS.txt, which covers every artifact and the report)."""
    return sha(folder / 'SHA256SUMS.txt')


def direct_gate_title(stable, commit, digest, record):
    """Direct route: the approval is bound to the version, the artifact commit, the complete candidate inventory digest
    and the complete record digest. Must match the run-name of .github/workflows/promotion-gate.yml for route direct."""
    return 'Promotion direct %s @ %s # %s %s' % (stable, commit, digest, record)


def write_build_stamp(folder, commit):
    """Local proof that `build` finished here, artifact suite included; never uploaded."""
    write_json(folder / BUILD_STAMP, dict(commit=commit, digest=artifacts_digest(folder),
                                          manifestSha256=sha(folder / 'release.json'), artifactSuite='passed'))


ATTESTATION = '.official-build-attestation.json'
OFFICIAL_SOURCE = 'official-stable-build'
# Files the official build reported whose bytes signing rewrites (scrubbed build report and its checksum list).
SIGNING_REWRITTEN = frozenset(('build-report.json', 'SHA256SUMS.txt'))


# Unsigned route evidence. It is written beside the run's build report in build/runs/<run>/evidence, never in the
# candidate, so the owner-signed folder carries only the release files and their signatures.
UNSIGNED_EVIDENCE = 'unsigned-candidate.json'
UNSIGNED_INVENTORY = 'unsigned-SHA256SUMS.txt'
UNSIGNED_SIGNATURES = ('release.json.sig', INVENTORY_SIGNATURE)


def write_unsigned_evidence(folder, version, target, commit, channel='stable'):
    """Record the unsigned candidate after its artifact suite passed; the compilation and suite results come from the run."""
    report = read_json(folder / 'build-report.json')
    require(report.get('status') == 'success' and report.get('mode') == 'release' and report.get('version') == version
            and report.get('channel') == channel and report.get('git', {}).get('commit') == commit
            and report['git'].get('dirty') is False, 'The unsigned build report does not match the stable commit')
    evidence = folder.parent / 'evidence'
    write_json(evidence / UNSIGNED_EVIDENCE, dict(
        schema=1, stage='unsigned', version=version, channel=channel, target=target, commit=commit,
        artifactSuite='passed', wotmodSha256=sha(folder / 'driftkings.wotmod'),
        inventorySha256=sha(folder / 'SHA256SUMS.txt')))
    shutil.copy2(folder / 'SHA256SUMS.txt', evidence / UNSIGNED_INVENTORY)


def parse_inventory(text):
    entries = {}
    for line in text.splitlines():
        digest, name = line.split('  ', 1)
        require(name not in entries, 'Duplicate inventory entry: ' + name)
        entries[name] = digest
    return entries


def finalize_candidate(context, folder, identity, target, signature=None):
    """Verify an owner-signed run output against its unsigned build evidence, then stamp it and promote it.

    Nothing is compiled or signed here. Every file must be accounted for, every immutable artifact must match the
    unsigned inventory, the report may differ only by the scrubbing signing performs and the installer entries, and both
    signatures must verify against the trusted production keys. The stamp is written only after all of that passes.
    """
    signature = signature or signature_module()
    version, channel, commit = identity['version'], identity['channel'], identity['commit']
    folder = Path(folder).resolve()
    run = folder.parent
    require(folder.name == 'output' and run.parent == (Path(context.root) / 'build/runs').resolve(),
            'Finalization takes the run output folder under build/runs')
    evidence = run / 'evidence'
    for name in (UNSIGNED_EVIDENCE, UNSIGNED_INVENTORY, 'build-report.json'):
        require((evidence / name).is_file(), 'Incomplete build evidence: missing ' + name)
    meta = read_json(evidence / UNSIGNED_EVIDENCE)
    require(meta.get('stage') == 'unsigned' and meta.get('artifactSuite') == 'passed',
            'The unsigned build did not pass its artifact suite')
    require(meta.get('version') == version and meta.get('channel') == channel and meta.get('target') == target,
            'The candidate is not %s/%s for target %s' % (version, channel, target))
    require(meta.get('commit') == commit, 'The candidate was built from another commit than %s' % commit[:12])
    require(sha(evidence / UNSIGNED_INVENTORY) == meta.get('inventorySha256'), 'Unsigned inventory evidence was modified')
    evidence_report = read_json(evidence / 'build-report.json')
    require(evidence_report.get('status') == 'success' and evidence_report.get('mode') == 'release',
            'The build evidence is not a successful release build')
    require(not (folder / BUILD_STAMP).exists() and not (folder / ATTESTATION).exists(),
            'The candidate is already stamped; it cannot be finalized twice')
    unsigned = parse_inventory((evidence / UNSIGNED_INVENTORY).read_text(encoding='utf-8'))
    # Every file is accounted for: the unsigned inventory, the two signatures and the rewritten inventory.
    expected = set(unsigned) | set(UNSIGNED_SIGNATURES) | {'SHA256SUMS.txt'}
    present = {path.relative_to(folder).as_posix() for path in artifact_files(folder)}
    require(not expected - present, 'Missing artifacts: ' + ', '.join(sorted(expected - present)))
    require(not present - expected, 'Unexpected files in the candidate: ' + ', '.join(sorted(present - expected)))
    # Immutable artifacts keep the bytes they had when the unsigned build passed its suite.
    for name, digest in sorted(unsigned.items()):
        if name not in SIGNING_REWRITTEN:
            require(sha(folder / name) == digest, 'Artifact differs from the unsigned build: ' + name)
    require(sha(folder / 'driftkings.wotmod') == meta['wotmodSha256'], 'The WOTMOD differs from the suite-tested build')
    # The report may differ from the build evidence only by the scrubbing signing performs and the installer entries.
    report = read_json(folder / 'build-report.json')
    require(not any(field in report for field in LOCAL_REPORT_FIELDS),
            'The signed report still carries local build fields')
    compared = set(evidence_report) - set(LOCAL_REPORT_FIELDS) - {'artifacts', 'setupArchive'}
    require(set(report) - set(LOCAL_REPORT_FIELDS) - {'artifacts', 'setupArchive'} == compared,
            'Signed report has keys the build evidence does not hold')
    for key in compared:
        require(report.get(key) == evidence_report[key], 'Signed report differs from the build evidence: ' + key)
    require(set(report['artifacts']) == set(unsigned) - set(SIGNING_REWRITTEN),
            'Report artifact list differs from the unsigned inventory')
    for name, record in report['artifacts'].items():
        require(record['sha256'] == unsigned[name] and record['size'] == (folder / name).stat().st_size,
                'Report entry differs from the unsigned build: ' + name)
    require(eligible_for_signing(report), 'Only a successful production release build can be finalized')
    inventory = (folder / 'SHA256SUMS.txt').read_text(encoding='utf-8')
    require(inventory == ''.join('%s  %s\n' % (sha(folder / name), name)
                                 for name in sorted(set(report['artifacts']) | {'build-report.json'})),
            'The signed checksum inventory does not match the candidate files')
    # Release metadata and both signatures, against the trusted production keys only.
    release = read_json(folder / 'release.json')
    require(release.get('version') == version and release.get('channel') == channel
            and release.get('gameVersion') == report.get('gameVersion'),
            'Release metadata is not %s/%s' % (version, channel))
    require(signature.TRUSTED_KEYS, 'TRUSTED_KEYS is empty; no signed candidate can be accepted')
    try:
        signature.verify_manifest((folder / 'release.json').read_bytes(),
                                  (folder / signature.SIGNATURE_ASSET).read_bytes(), signature.TRUSTED_KEYS)
        signature.verify_manifest(inventory.encode('utf-8'), (folder / INVENTORY_SIGNATURE).read_bytes(),
                                  signature.TRUSTED_KEYS)
    except ValueError as error:
        raise ValueError('Signature is not valid for a trusted production key: %s' % error)
    write_build_stamp(folder, commit)
    return context.promote(folder, version)


def require_build_stamp(folder, commit):
    path = folder / BUILD_STAMP
    if not path.is_file() and (folder / ATTESTATION).is_file():
        return require_official_attestation(folder, commit)
    require(path.is_file(), 'This folder did not come from `promote_release.py build` or the official stable build; run it first')
    expected = dict(commit=commit, digest=artifacts_digest(folder), manifestSha256=sha(folder / 'release.json'),
                    artifactSuite='passed')
    require(read_json(path) == expected, 'The build changed after `promote_release.py build`; run it again')


def official_build_facts(summary, folder, commit):
    """Verify the official stable build report against the signed folder; raise ValueError on any mismatch."""
    require(summary.get('build_rc') == 0 and summary.get('installer_rc') == 0 and summary.get('artifacts_suite_rc') == 0,
            'The official build did not finish with exit code 0 at every step')
    require(summary.get('git', {}).get('commit') == commit and summary['git'].get('dirty') is False,
            'The official build report is not from the original clean artifact commit %s' % commit[:12])
    artifacts = summary.get('artifacts') or {}
    compared = []
    for name, record in sorted(artifacts.items()):
        if name in SIGNING_REWRITTEN:
            continue
        path = folder / name
        require(path.is_file() and path.stat().st_size == record['size'] and sha(path) == record['sha256'],
                'Signed artifact differs from the official build: ' + name)
        compared.append(name)
    require('driftkings.wotmod' in compared and 'release.json' in compared, 'Official build report lacks the core artifacts')
    return compared


def require_official_attestation(folder, commit):
    """Accept only an attestation that binds the official build, the artifact commit, the digest and the manifest."""
    attestation = read_json(folder / ATTESTATION)
    release = read_json(folder / 'release.json')
    expected = dict(schema=1, source=OFFICIAL_SOURCE, version=release['version'], channel=release['channel'],
                    commit=commit, digest=artifacts_digest(folder), manifestSha256=sha(folder / 'release.json'),
                    artifactSuite='passed')
    for key, value in expected.items():
        require(attestation.get(key) == value, 'Official build attestation does not match the folder: ' + key)
    require(attestation.get('summarySha256') and attestation.get('artifacts'),
            'Official build attestation is incomplete')
    for name, digest in sorted(attestation['artifacts'].items()):
        require((folder / name).is_file() and sha(folder / name) == digest,
                'Signed artifact differs from the official build attestation: ' + name)
    return attestation


def attest_official(folder, summary_path, beta, commit):
    """Write the attestation of an existing official stable build. Nothing is rebuilt or re-signed."""
    stable = stable_target(beta)
    release = read_json(folder / 'release.json')
    require(release['version'] == stable and release['channel'] == 'stable',
            'The folder is not the stable %s release' % stable)
    require(re.match(r'\A[0-9a-f]{40}\Z', commit), 'The artifact commit must be a full SHA-1')
    summary = read_json(summary_path)
    compared = official_build_facts(summary, folder, commit)
    log = summary_path.parent / 'installer-and-artifacts.log'
    require(log.is_file() and re.search(r'(?m)^OK \(', log.read_text(encoding='utf-8', errors='replace')),
            'The artifacts-suite log of the official build does not record OK')
    data = dict(schema=1, source=OFFICIAL_SOURCE, version=stable, channel='stable', commit=commit,
                digest=artifacts_digest(folder), manifestSha256=sha(folder / 'release.json'),
                artifactSuite='passed', summarySha256=sha(summary_path), logSha256=sha(log),
                artifacts={name: sha(folder / name) for name in compared}, signingRewritten=sorted(SIGNING_REWRITTEN),
                note='Evidence from the official stable build; promote_release.py build was not run.')
    write_json(folder / ATTESTATION, data)
    return data


def check_identity(context, beta, commit):
    """The stable commit must already carry the stable version and channel."""
    stable = stable_target(beta)
    require(re.match(r'\A[0-9a-f]{40}\Z', commit), 'The stable commit must be a full SHA-1')
    release = json.loads(context.read(commit, RELEASE_DATA))
    require(release['version'] == stable and release['channel'] == 'stable',
            'release.json at %s is %s/%s, not %s/stable' % (commit[:12], release['version'], release['channel'], stable))
    source = context.read(commit, context.version_source)
    require(override_version(source, stable) == source, 'Runtime VERSION differs from ' + stable)
    return dict(beta=beta, stable=stable, version=stable, channel='stable', tag='v' + stable, commit=commit)


# Owner-approved for the 0.1.7 release cycle only: the approved record and the CI run are read from an authorized
# descendant of the stable artifact commit on main. The stable artifact commit itself is never changed.
EVIDENCE_CYCLE = '0.1.7'
EVIDENCE_EXTRA_FILES = frozenset(('.github/workflows/python-package.yml',))


def authorized_evidence_commit(context, identity):
    """origin/main, once it descends from the stable artifact commit through allowlisted changes only."""
    cycle = getattr(context, 'evidence_cycle', EVIDENCE_CYCLE)
    require(identity['stable'] == cycle,
            'The evidence exception applies only to the %s release cycle' % cycle)
    tip = context.git('rev-parse', 'origin/' + STABLE_BRANCH)
    require(context.is_ancestor(identity['commit'], tip),
            'The stable artifact commit %s is not an ancestor of origin/%s' % (identity['commit'][:12], STABLE_BRANCH))
    paths = [path for path in context.git('diff', '--name-only', '--no-renames', identity['commit'], tip).splitlines()
             if path]
    blocked = sorted(path for path in paths if path not in EVIDENCE_EXTRA_FILES and forbidden_changes([path]))
    require(not blocked, 'Changes after the stable artifact commit are outside the evidence allowlist: '
            + ', '.join(blocked[:10]))
    return tip


def check_record(context, identity):
    evidence = authorized_evidence_commit(context, identity)
    text = context.read(evidence, record_location(identity['beta']))
    summary = evaluate(text, identity['beta'], identity['stable'])
    summary['path'] = record_location(identity['beta'])
    summary['sha256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
    summary['evidenceCommit'] = evidence
    return summary


def check_history(context, identity, record):
    require(context.is_ancestor(record['commit'], identity['commit']),
            'The approved commit %s is not an ancestor of the stable commit' % record['commit'][:12])
    require(context.is_ancestor(identity['commit'], 'origin/' + STABLE_BRANCH),
            'The stable commit is not on origin/%s; push it first' % STABLE_BRANCH)
    return True


def forbidden_changes(paths):
    return sorted(path for path in paths if path not in ALLOWED_FILES and not path.startswith(ALLOWED_PREFIXES))


def check_changes(context, identity, record):
    """Between the approved beta and the stable, nothing that reaches the package may change but its version."""
    approved, commit = record['commit'], identity['commit']
    paths = [path for path in context.git('diff', '--name-only', '--no-renames', approved, commit).splitlines() if path]
    code = [path for path in paths if path != context.version_source]
    blocked = forbidden_changes(code)
    require(not blocked, 'Changes after the approved beta need a new beta: ' + ', '.join(blocked[:10]))
    if context.version_source in paths:
        require(override_version(context.read(approved, context.version_source), identity['stable']) ==
                context.read(commit, context.version_source),
                'The runtime version source changes more than VERSION')
    before, after = (json.loads(context.read(item, RELEASE_DATA)) for item in (approved, commit))
    changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
    require(changed.issubset(VOLATILE_RELEASE_FIELDS), 'release.json changes more than version data: %s' % sorted(changed))
    return paths


def assets_by_name(release):
    names = [asset['name'] for asset in release['assets']]
    require(len(names) == len(set(names)), 'Release has duplicate asset names')
    return {asset['name']: asset for asset in release['assets']}


def summed(text):
    return {line.split('  ', 1)[1]: line.split('  ', 1)[0] for line in text.splitlines() if line}


def check_beta_release(context, identity, record):
    """Authenticate the published beta the record speaks about, from its public assets."""
    tag = 'v' + identity['beta']
    release = context.query('repos/%s/releases/tags/%s' % (context.repository, tag), True)
    require(release and not release['draft'] and release['prerelease'], '%s is not a published prerelease' % tag)
    require(context.tag_commit(tag) == record['commit'], 'Tag %s does not point to the recorded commit' % tag)
    assets = assets_by_name(release)
    names = ('release.json', 'release.json.sig', 'build-report.json', 'SHA256SUMS.txt')
    require(set(names).issubset(assets), 'Beta release is missing signed metadata')
    with tempfile.TemporaryDirectory(prefix='dk-promotion-') as temporary:
        folder = Path(temporary)
        for name in names:
            context.download(assets[name], folder / name)
        raw = (folder / 'release.json').read_bytes()
        signature = signature_module()
        require(signature.TRUSTED_KEYS, 'TRUSTED_KEYS is empty')
        signature.verify_manifest(raw, (folder / 'release.json.sig').read_bytes(), signature.TRUSTED_KEYS)
        sums = summed((folder / 'SHA256SUMS.txt').read_text(encoding='utf-8'))
        for name in ('release.json', 'build-report.json'):
            require(sums.get(name) == sha(folder / name), 'Beta checksum mismatch: ' + name)
        manifest, report = json.loads(raw.decode('utf-8')), read_json(folder / 'build-report.json')
    require(manifest['version'] == identity['beta'] and manifest['channel'] == 'beta', 'Beta manifest identity mismatch')
    require(report['git']['commit'] == record['commit'] and not report['git']['dirty'],
            'Beta build report does not come from the recorded commit')
    require(manifest['sha256'] == record['packageSha256'] == report['artifacts']['driftkings.wotmod']['sha256'],
            'The validated package is not the published beta package')
    require(manifest['gameVersion'] == record['gameVersion'], 'Record and beta target different game versions')
    return dict(manifestSha256=hashlib.sha256(raw).hexdigest(), packageSha256=manifest['sha256'],
                gameVersion=manifest['gameVersion'], inputs=report['inputs'])


def check_ci(context, identity, record):
    """The successful CI run is on the authorized evidence commit; it is recorded as the tested commit."""
    query = lambda path: context.query(path)
    tested = record['evidenceCommit']
    return dict(tested=tested, runs=require_green_ci(context.repository, tested, query))


def check_slot(context, identity, resume=False):
    """A stable is never replaced: its tag must be unused and it must be newer than every published stable."""
    tag, query = identity['tag'], lambda path: context.query(path)
    found = releases_for_tag(context.repository, tag, query)
    require(not any(not item['draft'] for item in found),
            '%s is already published; it is never overwritten. If an earlier run ended with an error, '
            'compare the public release with promotion.json by hand' % tag)
    require(not found or (resume and len(found) == 1), '%s already has %d draft(s)' % (tag, len(found)))
    require(context.tag_commit(tag) is None, 'Tag %s already exists on origin' % tag)
    contract = version_contract()
    current = contract.Version(identity['stable'])
    newest = [contract.Version(item['tag_name'][1:]) for item in query('repos/%s/releases?per_page=100' % context.repository)
              if not item['draft'] and not item['prerelease']]
    require(all(version < current for version in newest), 'A newer or equal stable is already published')
    return found[0] if found else True


def run_checks(state, checks):
    """Run every check; each result is PASS, FAIL or NOT RUN when something it needs failed first."""
    results = []
    for name, needs, action in checks:
        if not all(item in state for item in needs):
            results.append((name, 'NOT RUN', 'requires ' + ', '.join(needs)))
            continue
        try:
            state[name] = action()
            results.append((name, 'PASS', ''))
        except (ValueError, KeyError, TypeError, OSError, AttributeError, subprocess.SubprocessError) as error:
            results.append((name, 'FAIL', str(error)))
    return results


def preflight(context, beta, commit, resume=False):
    """Beta route: every check that needs the approved beta; see preflight_direct for the stable-only route."""
    state = {}
    checks = (
        ('identity', (), lambda: check_identity(context, beta, commit)),
        ('record', ('identity',), lambda: check_record(context, state['identity'])),
        ('history', ('identity', 'record'), lambda: check_history(context, state['identity'], state['record'])),
        ('changes', ('identity', 'record'), lambda: check_changes(context, state['identity'], state['record'])),
        ('beta', ('identity', 'record'), lambda: check_beta_release(context, state['identity'], state['record'])),
        ('ci', ('identity', 'record'), lambda: check_ci(context, state['identity'], state['record'])),
        ('slot', ('identity',), lambda: check_slot(context, state['identity'], resume)),
    )
    return state, run_checks(state, checks)


# Direct stable route: no beta exists, so nothing here asks GitHub for one. The record is an explicit file bound
# to the artifact commit and to the candidate package digest, and CI must be green on the artifact commit itself.
def direct_identity(context, stable, commit):
    require(re.match(r'\A[0-9a-f]{40}\Z', commit), 'The stable commit must be a full SHA-1')
    parsed = version_contract().Version(stable)
    require(not parsed.prerelease and not parsed.metadata and '%d.%d.%d' % parsed.release == stable,
            'The direct route promotes a stable version such as 1.2.3, not ' + stable)
    release = json.loads(context.read(commit, RELEASE_DATA))
    require(release['version'] == stable and release['channel'] == 'stable',
            'release.json at %s is %s/%s, not %s/stable' % (commit[:12], release['version'], release['channel'], stable))
    source = context.read(commit, context.version_source)
    require(override_version(source, stable) == source, 'Runtime VERSION differs from ' + stable)
    return dict(beta=None, stable=stable, version=stable, channel='stable', tag='v' + stable, commit=commit,
                route='direct')


def unsigned_beta_identity(context, beta, commit):
    """Unsigned beta candidate: the committed release data must already describe this beta on the beta channel."""
    require(re.match(r'\A[0-9a-f]{40}\Z', commit), 'The beta commit must be a full SHA-1')
    parsed = version_contract().Version(beta)
    require(parsed.prerelease and parsed.prerelease[0] == 'beta' and not parsed.metadata and parsed.text == beta,
            'The unsigned beta route builds a beta version such as 1.2.3-beta.4, not ' + beta)
    release = json.loads(context.read(commit, RELEASE_DATA))
    require(release['version'] == beta and release['channel'] == 'beta',
            'release.json at %s is %s/%s, not %s/beta' % (commit[:12], release['version'], release['channel'], beta))
    source = context.read(commit, context.version_source)
    require(override_version(source, beta) == source, 'Runtime VERSION differs from ' + beta)
    return dict(beta=beta, stable=None, version=beta, channel='beta', tag='v' + beta, commit=commit,
                route='unsigned-beta')


def read_record_file(path):
    require(path is not None and Path(path).is_file(), 'The direct route needs --record <validation record file>')
    text = Path(path).read_text(encoding='utf-8')
    require(len(text.encode('utf-8')) <= MAX_GATE_RECORD,
            'The validation record is larger than the %d-byte gate input limit' % MAX_GATE_RECORD)
    return text


def published_stable(query, repository):
    """published(tag) for change_impact: True only for a published, non-prerelease GitHub release of the tag."""
    def published(tag):
        found = query('repos/%s/releases/tags/%s' % (repository, tag), True)
        return bool(found) and found.get('tag_name') == tag and not found.get('draft') and not found.get('prerelease')
    return published


def check_direct_record(text, identity, run_git=None, published=None):
    """The record against the evaluator. The change impact is recomputed here from git history and the published
    releases, never read from the record, so the single runtime-unaffected relaxation cannot be claimed by editing
    the record."""
    from build_tools.validation_record import change_impact
    impact = change_impact(identity['stable'], identity['commit'], run_git, published) if run_git else None
    summary = evaluate(text, identity['stable'], identity['stable'], commit=identity['commit'], impact=impact)
    summary['path'] = 'explicit record'
    summary['sha256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
    summary['evidenceCommit'] = identity['commit']
    return summary


def preflight_direct(context, stable, commit, text=None, resume=False):
    """Direct route checks. The record is checked only when given: the initial unsigned build needs none, because
    the record binds the candidate digest, which exists only after the build."""
    state = {}
    checks = [
        ('identity', (), lambda: direct_identity(context, stable, commit)),
        ('ci', ('identity',), lambda: dict(tested=commit, runs=require_green_ci(
            context.repository, commit, lambda path: context.query(path)))),
        ('slot', ('identity',), lambda: check_slot(context, state['identity'], resume)),
    ]
    if text is not None:
        checks.insert(1, ('record', ('identity',), lambda: check_direct_record(
            text, state['identity'], context.git, published_stable(context.query, context.repository))))
    return state, run_checks(state, checks)


def print_results(results):
    for name, result, detail in results:
        print('%-10s %-8s %s' % (name, result, detail))


def require_preflight(context, beta, commit, resume=False):
    state, results = preflight(context, beta, commit, resume)
    print_results(results)
    require(all(result == 'PASS' for _, result, _ in results), 'Promotion blocked')
    return state


def require_clean_checkout(context, commit):
    require(context.git('rev-parse', 'HEAD') == commit, 'Check out the stable commit first')
    require(not context.git('status', '--porcelain'), 'The checkout has uncommitted changes')


def compare_inputs(before, after, version_source):
    """The authoritative comparison: hashes the two builds recorded for every source they compiled."""
    changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
    blocked = forbidden_changes(changed - {version_source})
    require(not blocked, 'Stable build inputs differ from the approved beta: ' + ', '.join(blocked[:10]))


def verify_stable_folder(context, folder, state):
    """Integrity, signature and identity of a local stable build, using the publisher's own checks."""
    identity = state['identity']
    command, files, report, manifest = prepare(folder)
    require(report['version'] == identity['stable'] and report['channel'] == 'stable' and
            manifest['channel'] == 'stable', 'The build is not the expected stable')
    require('--prerelease' not in command, 'A stable cannot be published as a prerelease')
    require(report['git']['commit'] == identity['commit'] and not report['git']['dirty'],
            'The build does not come from the stable commit')
    require(not any('beta' in path.name.lower() for path in files), 'A stable asset carries a beta name')
    if identity.get('route') == 'direct':
        record = state.get('record')  # the binding is checked at publication, when the record exists
        if record is not None:
            require(manifest['sha256'] == record['packageSha256'],
                    'The candidate package is not the package the validation record approved')
            require(report['gameVersion'] == record['gameVersion'], 'Record and build target different game versions')
    else:
        beta = state['beta']
        require(report['gameVersion'] == beta['gameVersion'], 'Stable and beta target different game versions')
        require(manifest['sha256'] != beta['packageSha256'], 'The stable package is the beta package; it must be rebuilt')
        compare_inputs(beta['inputs'], report['inputs'], context.version_source)
    return command, files, report, manifest


def environment_protected(context):
    """True when GitHub enforces reviewers on the approval environment."""
    environment = context.query('repos/%s/environments/%s' % (context.repository, GATE_ENVIRONMENT), True)
    return any(rule['type'] == 'required_reviewers' for rule in (environment or {}).get('protection_rules', []))


def find_gate(context, beta, commit, digest, waive, title=None, direct=False):
    """The green gate run of this exact build and who approved it in the GitHub environment.

    The run title names the route, version, artifact commit and digests, so an approval of anything else never matches.
    The direct route has no waiver: it needs an approved environment run.
    """
    data = context.query('repos/%s/actions/workflows/%s/runs?event=workflow_dispatch&status=success&per_page=100'
                         % (context.repository, GATE_WORKFLOW), True)
    titles = {title or gate_title(beta, commit, digest)}
    if not direct and beta in LEGACY_BETA_VERSIONS:
        titles.add(gate_title(beta, commit, digest))
    runs = [run for run in (data or {}).get('workflow_runs', [])
            if run['display_title'] in titles and run['head_branch'] == STABLE_BRANCH]
    reviewers = []
    if runs:
        run = max(runs, key=lambda item: item['run_number'])
        jobs = context.query('repos/%s/actions/runs/%s/jobs' % (context.repository, run['id']))['jobs']
        if any(job['name'] == GATE_JOB and job['conclusion'] == 'success' for job in jobs):
            approvals = context.query('repos/%s/actions/runs/%s/approvals' % (context.repository, run['id']))
            reviewers = sorted({item['user']['login'] for item in approvals if item['state'] == 'approved'})
            if reviewers:
                return dict(run=run['html_url'], approvedBy=reviewers, status='approved')
    missing = 'No approved %s run for this commit and artifacts digest %s; dispatch it with request_approval'
    require(not direct or not waive, 'The direct stable route needs an approved environment run; it has no waiver')
    require(waive, missing % (GATE_WORKFLOW, digest))
    require(not environment_protected(context),
            '%s has required reviewers, so it cannot be waived. ' % GATE_ENVIRONMENT + missing % (GATE_WORKFLOW, digest))
    return dict(run=None, approvedBy=[], status='waived')


# ------------------------------------------------------------------------ stable publication authorization
# The one policy for every stable publication, used by promote_release.py publish and by build_tools/release.py.
GATE_PATH = '.github/workflows/' + GATE_WORKFLOW
GATE_VALIDATE_JOB = 'Validate promotion'
APPROVAL_WINDOW = 7 * 24 * 3600      # an approval authorizes publication for seven days after it was granted
CLOCK_SKEW = 300
GATE_MAX_PAGES = 5


class AuthorizationUnreadable(ValueError):
    """The approval evidence cannot be read or is ambiguous: publication refuses (fail closed)."""


def _utc(text):
    return calendar.timegm(time.strptime(text, '%Y-%m-%dT%H:%M:%SZ'))


def gate_runs(context, title):
    """Every dispatched promotion-gate run of this repository and workflow file on main whose run-name is title."""
    found = []
    for page in range(1, GATE_MAX_PAGES + 1):
        data = context.query('repos/%s/actions/workflows/%s/runs?event=workflow_dispatch&per_page=100&page=%d'
                             % (context.repository, GATE_WORKFLOW, page))
        items = (data or {}).get('workflow_runs')
        if not isinstance(items, list):
            raise AuthorizationUnreadable('The promotion gate run listing is unreadable; publication refuses')
        found.extend(items)
        if len(items) < 100:
            break
    else:
        raise AuthorizationUnreadable('The promotion gate run listing exceeds %d pages; the approval cannot be '
                                      'established' % GATE_MAX_PAGES)
    return [run for run in found if run.get('display_title') == title and run.get('path') == GATE_PATH
            and run.get('head_branch') == STABLE_BRANCH and run.get('event') == 'workflow_dispatch'
            and (run.get('repository') or {}).get('full_name') == context.repository]


def required_reviewers(context):
    environment = context.query('repos/%s/environments/%s' % (context.repository, GATE_ENVIRONMENT), True)
    reviewers = set()
    for rule in (environment or {}).get('protection_rules', []):
        if rule.get('type') == 'required_reviewers':
            reviewers |= {item['reviewer']['login'] for item in rule.get('reviewers', [])
                          if item.get('type') == 'User' and (item.get('reviewer') or {}).get('login')}
    if not reviewers:
        raise AuthorizationUnreadable('%s has no required reviewer; a protected approval cannot exist, publication '
                                      'refuses' % GATE_ENVIRONMENT)
    return reviewers


def stable_authorization(context, version, commit, inventory_digest, record_sha256, now=None):
    """The protected approval of this exact stable candidate, re-derived from GitHub every time. Never cached.

    Binding: the run-name (route direct, version, artifact commit, full SHA256SUMS.txt digest, full record digest),
    this repository, the promotion-gate.yml file, the main branch and a workflow_dispatch event. Both gate jobs
    must have succeeded exactly once, and a required reviewer of stable-release must have approved it.

    Freshness (seven days) is measured from the start of the "Environment approval" job. This is a documented proxy:
    GitHub starts that job only after the environment approval is granted, and the approvals API carries no time.

    Returns {status: approved | pending | expired | rejected | missing, ...}. Raises AuthorizationUnreadable when
    the evidence is unreadable or ambiguous.
    """
    if not (commit and inventory_digest and record_sha256):
        return dict(status='missing', reason='candidate or validation record not established')
    now = time.time() if now is None else now
    title = direct_gate_title(version, commit, inventory_digest, record_sha256)
    try:
        reviewers = required_reviewers(context)
        runs = gate_runs(context, title)
        waiting = [run for run in runs if run.get('status') != 'completed']
        if waiting:
            run = max(waiting, key=lambda item: item['run_number'])
            return dict(status='pending', run=run.get('html_url'), title=title,
                        reason='a matching gate run is %s; approve it in %s' % (run.get('status'), GATE_ENVIRONMENT))
        succeeded = [run for run in runs if run.get('conclusion') == 'success']
        if not succeeded:
            return dict(status='rejected' if runs else 'missing', title=title,
                        reason=('the matching gate run did not succeed (rejected, failed or cancelled)' if runs
                                else 'no gate run for this exact candidate and record'))
        run = max(succeeded, key=lambda item: item['run_number'])
        jobs = context.query('repos/%s/actions/runs/%s/jobs' % (context.repository, run['id'])).get('jobs') or []
        named = {}
        for job in jobs:
            named.setdefault(job.get('name'), []).append(job)
        for name in (GATE_VALIDATE_JOB, GATE_JOB):
            if len(named.get(name, [])) != 1 or named[name][0].get('conclusion') != 'success':
                return dict(status='rejected', run=run['html_url'], title=title,
                            reason='gate job "%s" did not succeed exactly once' % name)
        started = named[GATE_JOB][0].get('started_at')
        if not started:
            raise AuthorizationUnreadable('The approval job has no start time; freshness cannot be established')
        approvals = context.query('repos/%s/actions/runs/%s/approvals' % (context.repository, run['id']))
        if not isinstance(approvals, list):
            raise AuthorizationUnreadable('The approval history of %s is unreadable' % run['html_url'])
    except AuthorizationUnreadable:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as error:
        raise AuthorizationUnreadable('The protected approval cannot be read (%s); publication refuses' % error)
    relevant = [item for item in approvals
                if any(env.get('name') == GATE_ENVIRONMENT for env in item.get('environments') or ())]
    if any(item.get('state') != 'approved' for item in relevant):
        return dict(status='rejected', run=run['html_url'], title=title, reason='the environment review was rejected')
    approvers = sorted({(item.get('user') or {}).get('login') for item in relevant} & reviewers)
    if not approvers:
        return dict(status='rejected', run=run['html_url'], title=title,
                    reason='no required reviewer of %s approved this run' % GATE_ENVIRONMENT)
    try:
        approved_at = _utc(started)
    except ValueError:
        raise AuthorizationUnreadable('The approval job start time is unreadable: %s' % started)
    if approved_at - now > CLOCK_SKEW:
        raise AuthorizationUnreadable('The approval time lies in the future; publication refuses')
    result = dict(run=run['html_url'], runId=run['id'], approvedBy=approvers, approvedAt=started, title=title,
                  freshness='approval job start time (proxy; the approvals API has no time)')
    if now - approved_at > APPROVAL_WINDOW:
        return dict(result, status='expired', reason='approved at %s, more than seven days ago' % started)
    return dict(result, status='approved')


def require_authorized(result, version):
    """The approved result, or ValueError naming why publication refuses."""
    if not result or result.get('status') != 'approved':
        raise ValueError('No approved, fresh protected approval of this exact candidate %s (%s: %s); publication '
                         'refuses. Request one with the promotion gate (release.py publish %s).'
                         % (version, (result or {}).get('status', 'missing'), (result or {}).get('reason', '-'),
                            version))
    return result


def provenance(context, state, gate, folder, promoter):
    identity, record, beta = state['identity'], state['record'], state.get('beta')
    signature = signature_module()
    raw, encoded = (folder / 'release.json').read_bytes(), (folder / signature.SIGNATURE_ASSET).read_bytes()
    decoded = base64.b64decode(encoded.strip())
    manifest = read_json(folder / 'release.json')
    return dict(
        schema=1,
        repository=context.repository,
        stable=dict(version=identity['stable'], tag=identity['tag'], commit=identity['commit'],
                    manifestSha256=sha(folder / 'release.json'), packageSha256=manifest['sha256'],
                    checksumsSha256=sha(folder / 'SHA256SUMS.txt'), signatureSha256=sha(folder / signature.SIGNATURE_ASSET),
                    signingKey=next(key for key in signature.TRUSTED_KEYS
                                    if signature.verify(binascii.unhexlify(key), raw, decoded))),
        beta=None if identity.get('route') == 'direct' else dict(
            version=identity['beta'], tag='v' + identity['beta'], commit=record['commit'],
            manifestSha256=beta['manifestSha256'], packageSha256=beta['packageSha256']),
        changedAfterBeta=state.get('changes'),
        validation=dict(path=record['path'], sha256=record['sha256'], approvedBy=record['approvedBy'],
                        approvedOn=record['approvedOn'], validatedRegions=record['validatedRegions'],
                        **({'sourceVerifiedRegions': record['sourceVerifiedRegions']}
                           if 'sourceVerifiedRegions' in record else {}),
                        notValidatedRegions=record['notValidatedRegions'], knownIssues=record['knownIssues']),
        ci=state['ci'],
        gate=gate,
        promotedBy=promoter)


def verify_remote_assets(context, release, files):
    """Compare what GitHub holds, byte for byte, with the verified local files; nothing extra or missing."""
    assets = assets_by_name(release)
    expected = {path.name: path for path in files}
    require(set(assets) == set(expected),
            'Draft assets differ, so it stays unpublished: %s. Review and delete the draft, then run this again'
            % sorted(set(assets) ^ set(expected)))
    with tempfile.TemporaryDirectory(prefix='dk-promotion-') as temporary:
        for name, path in expected.items():
            target = Path(temporary) / name
            require(assets[name]['size'] == path.stat().st_size, 'Draft asset size differs: ' + name)
            context.download(assets[name], target)
            require(sha(target) == sha(path), 'Draft asset digest differs: ' + name)


def find_draft(context, tag):
    found = releases_for_tag(context.repository, tag, lambda path: context.query(path))
    require(len(found) == 1 and found[0]['draft'], 'Expected exactly one draft of ' + tag)
    return found[0]


def require_published(context, release, identity, files):
    current = context.query('repos/%s/releases/%s' % (context.repository, release['id']))
    require(not current['draft'] and not current['prerelease'], '%s was not published as stable' % identity['tag'])
    require(context.tag_commit(identity['tag']) == identity['commit'], 'The published tag is not the stable commit')
    metadata = [path for path in files if path.name in ('release.json', 'release.json.sig', PROVENANCE)]
    assets = assets_by_name(current)
    with tempfile.TemporaryDirectory(prefix='dk-promotion-') as temporary:
        for path in metadata:
            target = Path(temporary) / path.name
            context.download(assets[path.name], target)
            require(sha(target) == sha(path), 'Published asset differs: ' + path.name)


def route_label(args):
    """The name the gate and the messages use: the beta for the beta route, the stable for the direct route."""
    return args.stable if getattr(args, 'stable', None) else args.beta


def require_route_preflight(context, args, commit, resume=False, record=True):
    if getattr(args, 'stable', None):
        text = read_record_file(args.record) if record else None
        state, results = preflight_direct(context, args.stable, commit, text, resume)
        print_results(results)
        require(all(result == 'PASS' for _, result, _ in results), 'Promotion blocked')
        return state
    return require_preflight(context, args.beta, commit, resume)


def run_prepare(context, args):
    stable = args.stable or stable_target(args.beta)
    require(not context.git('status', '--porcelain'), 'Commit or set aside local changes first')
    sync_release_version(ROOT, read_json(ROOT / RELEASE_DATA), stable, 'stable')
    print('release.json and VERSION now say %s/stable; nothing was committed.' % stable)
    print('Review the changelog, update README and SECURITY, commit on %s and push.' % STABLE_BRANCH)


def run_check(context, args):
    direct = bool(getattr(args, 'stable', None))
    # Abbreviated digests are for lookup and display only; the direct route compares complete digests.
    width = 64 if direct else 16
    if not direct and args.beta not in LEGACY_BETA_VERSIONS:
        width = 64
    require(args.digest is None or re.match(r'\A[0-9a-f]{%d}\Z' % width, args.digest),
            'Invalid artifacts digest: expected %d lowercase hex digits' % width)
    commit = context.git('rev-parse', '--verify', args.commit + '^{commit}')
    if getattr(args, 'record_digest', None):
        require(re.match(r'\A[0-9a-f]{64}\Z', args.record_digest), 'The record digest must be a complete SHA-256')
        require(record_digest(read_record_file(args.record)) == args.record_digest,
                'The validation record does not match the dispatched record digest')
    require_route_preflight(context, args, commit)
    print('Promotion of %s from %s is allowed; nothing was changed.' % (route_label(args), commit[:12]))


def run_build(context, args):
    commit = context.git('rev-parse', 'HEAD')
    require_clean_checkout(context, commit)
    if getattr(args, 'unsigned', False):
        require(args.key is None,
                '--unsigned takes no signing key; sign the folder offline with sign_candidate.py or sign_release.py')
        if getattr(args, 'beta', None):
            identity = unsigned_beta_identity(context, args.beta, commit)
            folder = context.compile_unsigned(identity['version'], args.target, channel='beta')
            write_unsigned_evidence(folder, identity['version'], args.target, commit, channel='beta')
            require_clean_checkout(context, commit)
            print('Unsigned beta candidate %s ready in %s; its artifact suite passed. Nothing was signed or promoted.'
                  % (identity['version'], folder))
            return folder
        require(getattr(args, 'stable', None), '--unsigned takes the direct stable route or the beta route')
        state = require_route_preflight(context, args, commit, record=False)
        folder = context.compile_unsigned(state['identity']['stable'], args.target)
        write_unsigned_evidence(folder, state['identity']['stable'], args.target, commit)
        require_clean_checkout(context, commit)
        print('Unsigned candidate ready in %s; its artifact suite passed. Nothing was signed or promoted.' % folder)
        print('Owner: sign the folder offline with build_tools/sign_candidate.py, then finalize.')
        return folder
    state = require_route_preflight(context, args, commit, record=False)
    key = args.key or ROOT / 'release-signing.key'
    folder = context.compile(state['identity']['stable'], key, args.target)
    require_clean_checkout(context, commit)
    verify_stable_folder(context, folder, state)
    write_build_stamp(folder, commit)
    promoted = context.promote(folder, state['identity']['stable'])
    print('Built, signed and verified in the run %s; promoted to %s. Nothing was uploaded.' % (folder.parent, promoted))
    print('Commit %s, artifacts digest %s; request the approval with these exact values.'
          % (commit, artifacts_digest(folder)))
    if getattr(args, 'stable', None):
        print('Dispatch route=direct version=%s stable_commit=%s artifacts_digest=%s record_digest=<complete sha256 of the record>'
              % (args.stable, commit, artifacts_digest_full(folder)))


def artifact_identity(context, identify, artifact, head):
    """Identity of a candidate built at `artifact`, finalized from the checkout at `head`.

    Equal commits give the ordinary identity. A later checkout is accepted only when the artifact commit is its
    ancestor and every path that differs between them is outside the package (signing tooling, documentation, tests).
    Anything else, including build inputs, compiler and installer changes, refuses the finalization.
    """
    require(re.match(r'\A[0-9a-f]{40}\Z', artifact), 'The artifact commit must be a full SHA-1')
    if artifact == head:
        return identify(context, artifact)
    require(context.is_ancestor(artifact, head),
            'The artifact commit %s is not an ancestor of the checkout %s' % (artifact[:12], head[:12]))
    paths = [path for path in context.git('diff', '--name-only', '--no-renames', artifact, head).splitlines() if path]
    blocked = forbidden_changes(paths)
    require(not blocked, 'Changes after the artifact commit reach the package: ' + ', '.join(blocked[:10]))
    return identify(context, artifact)


def run_finalize(context, args):
    head = context.git('rev-parse', 'HEAD')
    require_clean_checkout(context, head)
    artifact = args.commit or head
    if getattr(args, 'beta', None):
        identity = artifact_identity(context, lambda ctx, commit: unsigned_beta_identity(ctx, args.beta, commit),
                                     artifact, head)
    else:
        identity = artifact_identity(context, lambda ctx, commit: direct_identity(ctx, args.stable, commit),
                                     artifact, head)
    promoted = finalize_candidate(context, args.folder, identity, args.target)
    print('Finalized %s/%s from %s and promoted it to %s. Nothing was signed, compiled or uploaded.'
          % (identity['version'], identity['channel'], artifact[:12], promoted))
    print('Next: promote_release.py check, then publish (preview first) with the approved validation record.')


def run_attest_official(context, args):
    data = attest_official(args.folder, args.summary, args.beta, args.commit)
    print('Attested the official %s build of %s in %s (promote_release.py build was not run).'
          % (data['version'], data['commit'][:12], args.folder))


def run_publish(context, args):
    commit = args.commit or context.git('rev-parse', 'HEAD')
    require(not context.git('status', '--porcelain'), 'The checkout has uncommitted changes')
    state = require_route_preflight(context, args, commit, resume=True)
    identity = state['identity']
    folder = stable_folder(identity['stable'])
    command, files, report, manifest = verify_stable_folder(context, folder, state)
    if args.target:
        require_target_identity(report, args.target)
    require_build_stamp(folder, commit)
    digest = artifacts_digest(folder)
    direct = bool(getattr(args, 'stable', None))
    if direct:
        # The single stable policy: exact binding, eligible reviewer, seven-day freshness. A preview reports the
        # state and needs no approval; any execution requires it, before the draft and again before it is public.
        require(not args.waive_environment_review, 'The direct stable route needs an approved environment run; it '
                                                   'has no waiver')
        binding = (identity['stable'], commit, artifacts_digest_full(folder), record_digest(read_record_file(args.record)))
        if args.confirm is None:
            try:
                gate = context.stable_authorization(*binding)
            except ValueError as error:
                gate = dict(status='unreadable', reason=str(error))
        else:
            gate = require_authorized(context.stable_authorization(*binding), identity['stable'])
    else:
        title = gate_title(args.beta, commit, artifacts_digest_full(folder))
        gate = find_gate(context, route_label(args), commit, digest, args.waive_environment_review, title=title)
    write_json(folder / PROVENANCE, provenance(context, state, gate, folder, context.viewer()))
    files = files + [folder / PROVENANCE]
    token = publication_token(identity['tag'], sha(folder / 'SHA256SUMS.txt'))
    if args.confirm is None:
        print(json.dumps(dict(command=command + ['--draft'], assets={path.name: sha(path) for path in files}, gate=gate,
                              publication='preview only'), indent=2))
        print('Pass --confirm %s to create the draft, verify it and publish it.' % token)
        return
    require(args.confirm == token, '--confirm must be exactly ' + token)
    if state['slot'] is True:
        context.create_draft(command, files, manifest)
    release = find_draft(context, identity['tag'])
    require(release['target_commitish'] == commit, 'The draft targets another commit; remove it first')
    verify_remote_assets(context, release, files)
    if direct:
        require_authorized(context.stable_authorization(*binding), identity['stable'])   # recheck before public
    context.publish_draft(release)
    require_published(context, release, identity, files)
    print('Published %s from %s; route %s.' % (identity['tag'], commit[:12], route_label(args)))


def require_target_identity(report, target):
    """A build report must describe the configured target; historical reports without a target field still pass."""
    config = read_json(ROOT / 'build_data/build_config.json')
    expected = target_spec(config, target)
    require(not expected['development_only'] and not report.get('development_only', False),
            'Development-only target cannot be promoted: ' + target)
    if expected['profile_key'] == target:
        require('source_client' in report, 'Independent target requires source identity')
    require(report.get('target', target) == target, 'Build report identifies a different target')
    if 'source_client' in report:
        require(all(report['source_client'].get(k) == expected[k] for k in ('realm', 'build', 'revision')),
                'The build was made for another client than ' + target)
        if expected['profile_key'] == target or 'evidence_realms' in report:
            production_realms(ROOT, config, report, expected['game_version'])
        else:
            report_target(config, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name, action in (('prepare', run_prepare), ('check', run_check), ('build', run_build), ('publish', run_publish),
                         ('attest-official', run_attest_official), ('finalize', run_finalize)):
        command = commands.add_parser(name)
        command.set_defaults(action=action)
        if name == 'finalize':
            route = command.add_mutually_exclusive_group(required=True)
            route.add_argument('--stable', help='Direct stable route, for example 0.1.8')
            route.add_argument('--beta', help='Unsigned beta route, for example 0.1.8-beta.25')
            command.add_argument('--commit', help='Artifact source commit (default: the checkout). The checkout may be a '
                                                  'descendant that changes only signing tooling, documentation and tests')
            command.add_argument('--target', required=True, help='Configured build target, for example na1010')
            command.add_argument('--folder', required=True, type=Path,
                                 help='Owner-signed run output: build/runs/<run>/output')
            continue
        if name == 'attest-official':
            command.add_argument('--commit', required=True, help='Original stable artifact commit')
            command.add_argument('--folder', required=True, type=Path, help='Signed stable folder')
            command.add_argument('--summary', required=True, type=Path, help='summary.json of the official stable build')
            command.add_argument('--beta', required=True, help='Published beta being promoted, for example 1.2.3-beta.4')
            continue
        route = command.add_mutually_exclusive_group(required=True)
        route.add_argument('--beta', help='Beta route: the published beta being promoted, for example 1.2.3-beta.4')
        route.add_argument('--stable', help='Direct route: the committed stable version, for example 1.2.3')
        command.add_argument('--record', type=Path,
                             help='Direct route: validation record file for the stable version and artifact commit')
        if name == 'check':
            command.add_argument('--commit', default='HEAD', help='Stable commit (default: HEAD)')
            command.add_argument('--digest', help='Artifacts digest printed by build, checked for format only')
            command.add_argument('--record-digest', help='Direct route: complete SHA-256 of the record dispatched with it')
        if name == 'build':
            command.add_argument('--key', type=Path, default=None,
                                 help='Legacy combined route only; default release-signing.key. Refused with --unsigned')
            command.add_argument('--unsigned', action='store_true',
                                 help='Compile, attach the installer and run the artifact suite; no signing material')
            command.add_argument('--target', required=True, help='Configured build target, for example na1010')
        if name == 'publish':
            command.add_argument('--commit', help='Original stable artifact commit (the tool itself is always the current checkout)')
            command.add_argument('--target', help='Configured build target the candidate must describe')
            command.add_argument('--confirm', help='<stable tag>@<artifacts digest>; without it nothing is uploaded')
            command.add_argument('--waive-environment-review', action='store_true',
                                 help='Accept the record alone; refused when the environment has required reviewers. '
                                      'Recorded in %s' % PROVENANCE)
    args = parser.parse_args()
    try:
        args.action(Context(), args)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, 'Promotion stopped: %s\n' % error)


if __name__ == '__main__':
    main()
