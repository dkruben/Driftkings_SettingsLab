"""Phase 4: the stable publication authorization, the change-impact classifier and the single evaluator relaxation.

GitHub is a scripted fake; no request leaves the process. Nothing is signed, dispatched or published.
"""
import itertools
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools import promote_release as promotion  # noqa: E402
from build_tools import release  # noqa: E402
from build_tools import validation_record as record  # noqa: E402

REPOSITORY = 'owner/repo'
VERSION = '1.2.3'
COMMIT = 'a' * 40
PACKAGE = 'b' * 64
NOW = 1796212800                     # 2026-12-02T12:00:00Z
FACTS = dict(version=VERSION, commit=COMMIT, artifactsDigest='d' * 64, recordSha256='e' * 64, decision='APPROVED')


def iso(seconds):
    import time
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


class GateRemote(object):
    """The GitHub reads authorization() makes: environment, gate run listing, jobs, approvals."""
    repository = REPOSITORY

    def __init__(self):
        self.reviewers = ['dkruben']
        self.runs = [self.run()]
        self.jobs = {1: self.jobs_for()}
        self.approvals = {1: [self.approval()]}
        self.fail = None
        self.pages = None

    @staticmethod
    def run(number=1, **changes):
        run = dict(id=number, run_number=number, display_title=release.gate_title(FACTS), path=release.GATE_PATH,
                   head_branch='main', event='workflow_dispatch', status='completed', conclusion='success',
                   repository=dict(full_name=REPOSITORY), html_url='https://example.invalid/run/%d' % number)
        run.update(changes)
        return run

    @staticmethod
    def jobs_for(started=NOW - 3600, validate='success', approval='success'):
        return [dict(name=release.GATE_VALIDATE_JOB, conclusion=validate, started_at=iso(NOW - 7200)),
                dict(name=promotion.GATE_JOB, conclusion=approval, started_at=started and iso(started))]

    @staticmethod
    def approval(user='dkruben', state='approved', environment=promotion.GATE_ENVIRONMENT):
        return dict(state=state, user=dict(login=user), environments=[dict(name=environment)])

    def query(self, path, missing_ok=False):
        if self.fail and self.fail in path:
            raise OSError('simulated read failure')
        if path.endswith('/environments/' + promotion.GATE_ENVIRONMENT):
            return dict(protection_rules=[dict(type='required_reviewers', reviewers=[
                dict(type='User', reviewer=dict(login=name)) for name in self.reviewers])])
        if '/runs?' in path:
            if self.pages is not None:
                return dict(workflow_runs=[self.run(n, display_title='other') for n in range(100)])
            page = int(re.search(r'&page=(\d+)', path).group(1))
            return dict(workflow_runs=self.runs if page == 1 else [])
        run = int(re.search(r'/runs/(\d+)/', path).group(1))
        if path.endswith('/jobs'):
            return dict(jobs=self.jobs.get(run, []))
        if path.endswith('/approvals'):
            return self.approvals.get(run, [])
        raise AssertionError(path)


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.remote = GateRemote()

    def status(self, facts=FACTS):
        return release.authorization(self.remote, dict(facts), now=NOW)

    def test_exact_fresh_approval_by_a_required_reviewer(self):
        result = self.status()
        self.assertEqual(result['status'], 'approved')
        self.assertEqual(result['approvedBy'], ['dkruben'])
        self.assertEqual(result['approvedAt'], iso(NOW - 3600))
        self.assertEqual(release.authorize(self.remote, dict(FACTS), {}, now=NOW)['runId'], 1)

    def test_the_run_name_binds_route_version_commit_inventory_and_record(self):
        title = release.gate_title(FACTS)
        for value in (VERSION, COMMIT, FACTS['artifactsDigest'], FACTS['recordSha256']):
            self.assertIn(value, title)
        self.assertTrue(title.startswith('Promotion direct '))
        for key in ('version', 'commit', 'artifactsDigest', 'recordSha256'):
            changed = dict(FACTS, **{key: ('9.9.9' if key == 'version' else 'f' * len(FACTS[key]))})
            self.assertEqual(self.status(changed)['status'], 'missing', key)

    def test_runs_of_another_repository_workflow_branch_or_event_do_not_count(self):
        for change in (dict(repository=dict(full_name='fork/repo')), dict(path='.github/workflows/other.yml'),
                       dict(head_branch='develop'), dict(event='push')):
            self.remote.runs = [GateRemote.run(**change)]
            self.assertEqual(self.status()['status'], 'missing', change)

    def test_missing_pending_rejected_and_expired(self):
        self.remote.runs = []
        self.assertEqual(self.status()['status'], 'missing')
        self.remote.runs = [GateRemote.run(status='waiting', conclusion=None)]
        self.assertEqual(self.status()['status'], 'pending')
        for conclusion in ('failure', 'cancelled'):
            self.remote.runs = [GateRemote.run(conclusion=conclusion)]
            self.assertEqual(self.status()['status'], 'rejected')
        self.remote.runs = [GateRemote.run()]
        self.remote.jobs[1] = GateRemote.jobs_for(started=NOW - release.APPROVAL_WINDOW - 1)
        self.assertEqual(self.status()['status'], 'expired')
        with self.assertRaisesRegex(release.ReleaseError, 'fresh protected approval .*expired'):
            release.authorize(self.remote, dict(FACTS), {}, now=NOW)

    def test_wrong_or_rejecting_reviewer_and_other_environments(self):
        for approvals in ([GateRemote.approval(user='someone-else')], [GateRemote.approval(state='rejected')],
                          [GateRemote.approval(), GateRemote.approval(user='other', state='rejected')],
                          [GateRemote.approval(environment='other-env')], []):
            self.remote.approvals[1] = approvals
            self.assertEqual(self.status()['status'], 'rejected', approvals)

    def test_both_gate_jobs_must_succeed_exactly_once(self):
        for jobs in (GateRemote.jobs_for(validate='failure'), GateRemote.jobs_for(approval='skipped'),
                     GateRemote.jobs_for()[:1], GateRemote.jobs_for()[1:], GateRemote.jobs_for() * 2):
            self.remote.jobs[1] = jobs
            self.assertEqual(self.status()['status'], 'rejected')

    def test_the_newest_successful_run_is_the_evidence(self):
        self.remote.runs = [GateRemote.run(1), GateRemote.run(2)]
        self.remote.jobs[2] = GateRemote.jobs_for(started=NOW - release.APPROVAL_WINDOW - 10)
        self.remote.approvals[2] = [GateRemote.approval()]
        self.assertEqual(self.status()['status'], 'expired')

    def test_unreadable_or_ambiguous_evidence_fails_closed(self):
        cases = (('missing start time', lambda r: r.jobs.__setitem__(1, GateRemote.jobs_for(started=None)),
                  'no start time'),
                 ('future time', lambda r: r.jobs.__setitem__(1, GateRemote.jobs_for(started=NOW + 3600)),
                  'future'),
                 ('listing read', lambda r: setattr(r, 'fail', '/runs?'), 'cannot be read'),
                 ('jobs read', lambda r: setattr(r, 'fail', '/jobs'), 'cannot be read'),
                 ('approvals read', lambda r: setattr(r, 'fail', '/approvals'), 'cannot be read'),
                 ('environment read', lambda r: setattr(r, 'fail', '/environments/'), 'cannot be read'),
                 ('no reviewer', lambda r: setattr(r, 'reviewers', []), 'no required reviewer'),
                 ('too many pages', lambda r: setattr(r, 'pages', True), 'exceeds'))
        for label, change, reason in cases:
            self.remote = GateRemote()
            change(self.remote)
            with self.assertRaisesRegex(release.ReleaseError, reason, msg=label):
                self.status()

    def test_approval_never_applies_to_an_unapproved_record_or_an_unestablished_candidate(self):
        with self.assertRaisesRegex(release.ReleaseError, 'not APPROVED'):
            release.authorize(self.remote, dict(FACTS, decision='PENDING'), {}, now=NOW)
        self.assertEqual(self.status(dict(FACTS, recordSha256=None))['status'], 'missing')


# ---------------------------------------------------------------------------------------------------- impact

def impact(*categories, head=COMMIT):
    return record.impact_summary('0' * 40, head, {name: ['x'] for name in categories})


class ClassifierTests(unittest.TestCase):
    def test_path_categories(self):
        for path, category in (
                ('docs/releases/README.md', 'docs'), ('README.md', 'docs'),
                ('.github/workflows/python-package.yml', 'release-security'),
                ('build_tools/promote_release.py', 'signing'), ('build_tools/sign_release.py', 'signing'),
                ('build_tools/publish_release.py', 'signing'), ('build_tools/update_release.py', 'signing'),
                ('build_tools/publication_state.py', 'build-tooling'), ('build_tools/run_retention.py', 'build-tooling'),
                ('licence', 'updater'), ('installer/setup/notes.md', 'updater'), ('build_data/notes.md', 'build-tooling'),
                ('build_tools/release.py', 'release-tooling'), ('tests/build/test_x.py', 'release-tooling'),
                ('build_tools/compiler.py', 'build-tooling'), ('build_data/locales.json', 'build-tooling'),
                ('build_data/build_config.json', 'native'), ('build_data/patches/eu/x.json', 'native'),
                ('installer/setup.iss', 'updater'), ('build_tools/build_installer.py', 'updater'),
                ('mod/res/scripts/client/driftkings/core/updater/signature.py', 'signing'),
                ('mod/res/scripts/client/driftkings/core/updater/apply.py', 'updater'),
                ('mod/res/gui/gameface/views/x.js', 'gameface'), ('mod/res/gui/flash/x.swf', 'ui'),
                ('flash_source/x.as', 'ui'), ('mod/res/scripts/client/driftkings/battle.py', 'runtime'),
                ('mod/res/scripts/client/driftkings/README.md', 'runtime'), ('res/audio/x.bank', 'runtime'),
                ('somewhere/else.bin', 'unknown'), ('build_tools_extra/x.py', 'unknown')):
            self.assertEqual(record.path_category(path), category, path)

    def test_name_status_parsing_counts_both_names_of_a_rename_and_deletions(self):
        listing = 'M\0docs/a.md\0R087\0build_tools/release.py\0mod/res/scripts/client/x.py\0D\0res/y.bin\0'
        changes = record.parse_name_status(listing)
        self.assertEqual(changes, [('M', ('docs/a.md',)),
                                   ('R087', ('build_tools/release.py', 'mod/res/scripts/client/x.py')),
                                   ('D', ('res/y.bin',))])
        files = record.classify_changes(changes)
        self.assertEqual(sorted(files), ['docs', 'release-tooling', 'runtime'])
        self.assertEqual(files['runtime'], ['mod/res/scripts/client/x.py', 'res/y.bin'])
        with self.assertRaises(ValueError):
            record.parse_name_status('R100\0only-one-path\0')

    def test_version_only_changes_are_recognised_and_anything_else_is_not(self):
        before = 'VERSION = "1.2.2"\nOTHER = 1\n'
        reads = {'base': before, 'same': 'VERSION = "1.2.3"\nOTHER = 1\n', 'other': 'VERSION = "1.2.3"\nOTHER = 2\n'}
        for head, expected in (('same', 'version'), ('other', 'runtime')):
            files = record.classify_changes([('M', (record.VERSION_SOURCE,))], lambda path: reads['base'],
                                            lambda path, head=head: reads[head])
            self.assertEqual(list(files), [expected])
        old = '{"version": "1.2.2", "channel": "stable", "repository": "r"}'
        for new, expected in (('{"version": "1.2.3", "channel": "stable", "repository": "r"}', 'version'),
                              ('{"version": "1.2.3", "channel": "stable", "repository": "x"}', 'build-tooling'),
                              ('not json', 'build-tooling')):
            files = record.classify_changes([('M', (record.RELEASE_DATA,))], lambda path: old, lambda path: new)
            self.assertEqual(list(files), [expected])
        # Added or renamed version source: the content is new, so it is a runtime change.
        self.assertEqual(list(record.classify_changes([('A', (record.VERSION_SOURCE,))])), ['runtime'])

    def test_requirements_per_single_category(self):
        rows = set(record.ALL_ROWS)
        docs = impact('docs')
        self.assertEqual((docs['releaseRequired'], docs['runtimeUnaffected'], docs['targetedRows']), (False, True, []))
        self.assertFalse(impact('version')['releaseRequired'])
        tooling = impact('release-tooling')
        self.assertEqual((tooling['productAffected'], tooling['targetedRows'], tooling['negativeTests']),
                         (False, [], False))
        self.assertTrue(impact('release-security')['negativeTests'])
        self.assertTrue(impact('signing')['negativeTests'] and impact('signing')['productAffected'])
        self.assertTrue(impact('release-security')['runtimeUnaffected'])
        gameface = set(impact('gameface')['targetedRows'])
        self.assertIn('ui.gameface', gameface)
        self.assertTrue(gameface and all(row.startswith(('ui.gameface', 'settings.', 'lobby.')) for row in gameface))
        updater = impact('updater')
        self.assertTrue(updater['negativeTests'])
        self.assertTrue({'install.upgrade', 'updater.apply'} <= set(updater['targetedRows']))
        for name in ('runtime', 'native', 'build-tooling', 'unknown'):
            self.assertEqual(set(impact(name)['targetedRows']), rows, name)
        for name in ('native', 'unknown'):
            self.assertIn('EU, NA, ASIA and CN', impact(name)['regional'])
        for name in record.IMPACT_CATEGORIES:
            self.assertTrue(impact(name)['k2Required'], name)
        self.assertFalse(record.impact_summary('0' * 40, COMMIT, {})['runtimeUnaffected'])   # no change: no claim

    def test_mixed_changes_take_every_requirement_and_never_weaken(self):
        names = sorted(record.IMPACT_CATEGORIES)
        for size in (1, 2, 3):
            for combo in itertools.combinations(names, size):
                mixed = impact(*combo)
                for extra in names:
                    more = impact(*(combo + (extra,)))
                    self.assertTrue(set(mixed['targetedRows']) <= set(more['targetedRows']), (combo, extra))
                    self.assertTrue(more['productAffected'] >= mixed['productAffected'])
                    self.assertTrue(more['negativeTests'] >= mixed['negativeTests'])
                self.assertTrue(set(mixed['targetedRows']) <= set(impact('unknown')['targetedRows']))
        self.assertFalse(impact('docs', 'gameface')['runtimeUnaffected'])
        self.assertTrue(impact('docs', 'gameface')['releaseRequired'])
        self.assertFalse(impact('release-tooling', 'unknown')['runtimeUnaffected'])


class ProductClosureTests(unittest.TestCase):
    # The tools that produce distributed bytes (package, defaults, resources, installer, signatures). Everything they
    # import can change what users receive. The publication tools are classified `signing` themselves (tested
    # above); what only they import (validation_record: decisions and promotion.json provenance) changes no
    # distributed runtime, defaults, resources, installer or updater behaviour.
    PRODUCT_BUILDERS = ('compiler', 'build_installer', 'generate_defaults', 'validate_installer_assets', 'modpack',
                        'sign_release')

    @staticmethod
    def imports(name):
        import ast
        tree = ast.parse((ROOT / 'build_tools' / (name + '.py')).read_text(encoding='utf-8'))
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('build_tools'):
                parts = node.module.split('.')
                found |= {parts[1]} if len(parts) > 1 else {alias.name for alias in node.names}
            elif isinstance(node, ast.Import):
                found |= {alias.name.split('.')[1] for alias in node.names if alias.name.startswith('build_tools.')}
        return {item for item in found if (ROOT / 'build_tools' / (item + '.py')).is_file()}

    def test_no_module_a_product_builder_uses_is_classified_runtime_unaffected(self):
        seen, pending = set(), list(self.PRODUCT_BUILDERS)
        while pending:
            name = pending.pop()
            if name not in seen:
                seen.add(name)
                pending.extend(self.imports(name))
        self.assertIn('publication_state', seen)                        # the closure really is followed
        for name in sorted(seen):
            category = record.path_category('build_tools/%s.py' % name)
            self.assertTrue(record.IMPACT_CATEGORIES[category][0], '%s is %s' % (name, category))

    def test_every_listed_tool_exists(self):
        for path in record.RELEASE_TOOLING | record.PUBLICATION_TOOLS:
            self.assertTrue((ROOT / path).is_file(), path)


class ChangeImpactTests(unittest.TestCase):
    def git(self, tags='v1.2.2\nv1.2.3-beta.1\nv1.3.0\nvnext\n', listing='M\0docs/x.md\0'):
        calls = []

        def run(*args):
            calls.append(args)
            if args[:2] == ('tag', '--list'):
                return tags
            if args[0] == 'rev-list':
                return {'v1.2.2': 'b' * 40}[args[-1]] + '\n'
            if 'diff' in args:
                self.assertEqual(args[-2:], ('b' * 40, COMMIT))
                self.assertIn('-M', args)
                return listing
            raise AssertionError(args)
        return run, calls

    def test_the_previous_published_stable_tag_below_the_candidate_is_the_base(self):
        run, _ = self.git()
        result = record.change_impact(VERSION, COMMIT, run, lambda tag: tag == 'v1.2.2')
        self.assertEqual((result['base'], result['head'], result['categories']), ('b' * 40, COMMIT, ['docs']))

    def test_an_unpublished_or_unverifiable_tag_is_never_the_base(self):
        run, _ = self.git(tags='v1.2.1\nv1.2.2\n')
        asked = []
        result = record.change_impact(VERSION, COMMIT, run, lambda tag: asked.append(tag) or tag == 'v1.2.2')
        self.assertEqual(asked, ['v1.2.2'])                               # newest first
        self.assertEqual(result['base'], 'b' * 40)
        self.assertIsNone(record.change_impact(VERSION, COMMIT, run, lambda tag: False))
        self.assertIsNone(record.change_impact(VERSION, COMMIT, run))    # publication cannot be checked

        def unreadable(tag):
            raise OSError('GitHub unavailable')
        self.assertIsNone(record.change_impact(VERSION, COMMIT, run, unreadable))

    def test_published_stable_accepts_only_a_published_non_prerelease_release(self):
        releases = {'v1': dict(tag_name='v1', draft=False, prerelease=False),
                    'v2': dict(tag_name='v2', draft=True, prerelease=False),
                    'v3': dict(tag_name='v3', draft=False, prerelease=True), 'v4': None}
        published = promotion.published_stable(lambda path, missing_ok=False: releases[path.rsplit('/', 1)[1]],
                                               REPOSITORY)
        self.assertEqual([tag for tag in sorted(releases) if published(tag)], ['v1'])

    def test_unknown_history_gives_no_impact(self):
        def yes(tag):
            return True
        run, _ = self.git(tags='v1.3.0\n')
        self.assertIsNone(record.change_impact(VERSION, COMMIT, run, yes))

        def broken(*args):
            raise OSError('git failed')
        self.assertIsNone(record.change_impact(VERSION, COMMIT, broken, yes))
        run, _ = self.git(listing='R100\0half\0')
        self.assertIsNone(record.change_impact(VERSION, COMMIT, run, yes))
        self.assertIsNone(record.change_impact(VERSION, None, self.git()[0], yes))

    def test_the_gate_recomputes_the_impact_and_never_reads_it_from_the_record(self):
        seen = []
        original = promotion.evaluate
        try:
            promotion.evaluate = lambda text, *args, **kwargs: seen.append(kwargs['impact']) or dict(
                validatedRegions=[], notValidatedRegions=[])
            promotion.check_direct_record('runtimeUnaffected: true', dict(stable=VERSION, commit=COMMIT),
                                          self.git()[0], lambda tag: tag == 'v1.2.2')
            promotion.check_direct_record('x', dict(stable=VERSION, commit=COMMIT))
        finally:
            promotion.evaluate = original
        self.assertEqual(seen[0]['categories'], ['docs'])
        self.assertIsNone(seen[1])


# -------------------------------------------------------------------------------------------- relaxation

def production_record(decisions=('SOURCE VERIFIED',) * 4, automated='PASS', k2='FIXED'):
    lines = []
    for line in record.render(VERSION, VERSION, COMMIT, '2.4.2.0', PACKAGE).splitlines():
        cells = [cell.strip() for cell in line.strip('|').split('|')]
        if cells[0] in record.PRODUCTION_REGIONS and cells[1] == 'PENDING' and len(cells) == 6:
            decision = decisions[record.PRODUCTION_REGIONS.index(cells[0])]
            line = ('| %s | %s | 2.4.2.%d | 2026-11-30 | Owner | evidence=docs/releases/src-%s.md %s |'
                    % (cells[0], decision, 1, cells[0].lower(), PACKAGE))
        elif cells[0].startswith('auto.'):
            line = line.replace('NOT TESTED | -', '%s | run 1' % automated)
        elif line.startswith('| --- | --- | --- | --- | --- |') and lines and lines[-1].startswith('| ID | Gravidade'):
            line = line + '\n| K2 | BLOCKER | %s | updater.check, updater.apply | Production-signed update test |' % k2
        elif cells[0] == 'Decisão':
            line = '| Decisão | APPROVED |'
        elif cells[0] == 'Aprovado por':
            line = '| Aprovado por | Owner |'
        elif cells[0] == 'Data':
            line = '| Data | 2026-12-01 |'
        elif cells[0] == 'Commit aprovado':
            line = '| Commit aprovado | %s |' % COMMIT
        elif cells[0] == 'Versão aprovada':
            line = '| Versão aprovada | %s |' % VERSION
        lines.append(line)
    return '\n'.join(lines) + '\n'


class RelaxationTests(unittest.TestCase):
    RUNTIME = 'At least one runtime-verified production realm is required'

    def test_fixture_has_the_k2_row(self):
        self.assertIn('| K2 | BLOCKER | FIXED |', production_record())

    def test_runtime_unaffected_change_with_every_realm_source_verified_passes(self):
        text = production_record()
        for categories in (('release-tooling',), ('docs', 'release-security'), ('version', 'release-tooling')):
            summary = record.evaluate(text, VERSION, VERSION, COMMIT, impact=impact(*categories))
            self.assertIn('runtime unaffected since', summary['impactRelaxation'])
            self.assertEqual(summary['validatedRegions'], [])
            self.assertEqual(summary['sourceVerifiedRegions'], list(record.PRODUCTION_REGIONS))   # all four realms
        # The in-game rows were not needed, and they were not claimed: every one is still NOT TESTED.
        rows = record.parse(text)['Testes em jogo']
        self.assertTrue(rows)
        self.assertTrue(all(set(row[3:-1]) == {'NOT TESTED'} for row in rows))
        self.assertNotIn('| PASS |', text.split('## Testes em jogo')[1])

    def test_an_out_of_scope_realm_never_takes_the_relaxation(self):
        decisions = ('SOURCE VERIFIED', 'SOURCE VERIFIED', 'SOURCE VERIFIED', 'OUT OF SCOPE')
        with self.assertRaisesRegex(ValueError, self.RUNTIME):
            record.evaluate(production_record(decisions), VERSION, VERSION, COMMIT, impact=impact('release-tooling'))

    def test_without_impact_nothing_is_relaxed(self):
        with self.assertRaisesRegex(ValueError, self.RUNTIME):
            record.evaluate(production_record(), VERSION, VERSION, COMMIT)

    def test_product_or_unknown_changes_are_never_relaxed(self):
        for name in ('gameface', 'ui', 'runtime', 'updater', 'signing', 'native', 'build-tooling', 'unknown'):
            with self.assertRaisesRegex(ValueError, self.RUNTIME, msg=name):
                record.evaluate(production_record(), VERSION, VERSION, COMMIT, impact=impact('release-tooling', name))

    def test_impact_of_another_commit_or_without_a_bound_commit_is_ignored(self):
        with self.assertRaisesRegex(ValueError, self.RUNTIME):
            record.evaluate(production_record(), VERSION, VERSION, COMMIT, impact=impact('docs', head='f' * 40))
        with self.assertRaisesRegex(ValueError, self.RUNTIME):
            record.evaluate(production_record(), VERSION, VERSION, None, impact=impact('docs'))

    def test_every_realm_must_be_source_verified(self):
        for decisions in (('SOURCE VERIFIED', 'SOURCE VERIFIED', 'SOURCE VERIFIED', 'PENDING'),
                          ('SOURCE VERIFIED', 'SOURCE VERIFIED', 'EXPECTED COMPATIBLE', 'SOURCE VERIFIED')):
            with self.assertRaisesRegex(ValueError, self.RUNTIME):
                record.evaluate(production_record(decisions), VERSION, VERSION, COMMIT, impact=impact('docs'))

    def test_every_other_requirement_stays(self):
        with self.assertRaisesRegex(ValueError, 'Automatic check was not run'):
            record.evaluate(production_record(automated='NOT TESTED'), VERSION, VERSION, COMMIT, impact=impact('docs'))
        with self.assertRaisesRegex(ValueError, 'Blocking issue is not fixed: K2'):
            record.evaluate(production_record(k2='OPEN'), VERSION, VERSION, COMMIT, impact=impact('docs'))
        text = production_record().replace('| Decisão | APPROVED |', '| Decisão | PENDING |')
        with self.assertRaisesRegex(ValueError, 'decision is PENDING'):
            record.evaluate(text, VERSION, VERSION, COMMIT, impact=impact('docs'))
        text = production_record().replace(' %s |' % PACKAGE, ' |', 1)
        with self.assertRaisesRegex(ValueError, 'candidate SHA-256'):
            record.evaluate(text, VERSION, VERSION, COMMIT, impact=impact('docs'))

    def test_a_failed_in_game_row_still_blocks_when_relaxed(self):
        text = re.sub(r'^(\| battle\.markers \| YES \|[^|]*\| )NOT TESTED', r'\1FAIL', production_record(),
                      flags=re.MULTILINE)
        with self.assertRaisesRegex(ValueError, 'Blocking check failed: battle.markers'):
            record.evaluate(text, VERSION, VERSION, COMMIT, impact=impact('docs'))


if __name__ == '__main__':
    unittest.main()
