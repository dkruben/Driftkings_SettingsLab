"""Functional validation records: docs/releases/<beta-version>-validation.md.

A record states what a person checked on a published beta. It is plain data: it is parsed with fixed
rules, never executed, and this tool never fills a result in. Which checks exist and which of them
block a promotion is decided here, so removing or relabelling a row in a record cannot weaken the gate.

  python build_tools/validation_record.py new <beta-version> --commit <sha> --package-sha256 <sha256>
  python build_tools/validation_record.py check <beta-version>
"""
import argparse
from datetime import date
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_tools.compiler import override_version, version_contract
from build_tools.validate_build_data import read_json, require, target_spec

RECORD_FOLDER = 'docs/releases'
MARKER = '<!-- dk-validation-record: 1 -->'
PRODUCTION_MARKER = '<!-- dk-validation-record: 2 -->'
MAX_RECORD = 256 * 1024
REGIONS = ('EU', 'NA', 'ASIA')
PRODUCTION_REGIONS = REGIONS + ('CN',)
PASS, FAIL, NOT_TESTED, NOT_APPLICABLE = 'PASS', 'FAIL', 'NOT TESTED', 'NOT APPLICABLE'
RESULTS = (PASS, FAIL, NOT_TESTED, NOT_APPLICABLE)
VALIDATED, NOT_VALIDATED = 'VALIDATED', 'NOT VALIDATED'
RUNTIME_VERIFIED, SOURCE_VERIFIED = 'RUNTIME VERIFIED', 'SOURCE VERIFIED'
# Owner waiver of a runtime test for one exact candidate and release cycle. It is never RUNTIME VERIFIED.
OWNER_WAIVER = 'OWNER WAIVER'
# Scope is candidate-specific and evidence-based, never a permanent regional priority: any production realm may be
# marked OUT OF SCOPE by one release record, with owner approval, for that release only. Every region must still be
# accounted for (validated, source-verified or out of scope), so coverage of each claimed realm is preserved.
# OUT OF SCOPE is never verified compatibility, and it never counts as validation.
OUT_OF_SCOPE = 'OUT OF SCOPE'
OUT_OF_SCOPE_REGIONS = frozenset(PRODUCTION_REGIONS)
APPROVED, PENDING, REJECTED = 'APPROVED', 'PENDING', 'REJECTED'
SEVERITIES = ('BLOCKER', 'MAJOR', 'MINOR')
ISSUE_STATES = ('OPEN', 'ACCEPTED', 'FIXED')

SECTIONS = {
    'Identificação': ('Campo', 'Valor'),
    'Regiões': ('Região', 'Decisão', 'Build do cliente', 'Data', 'Validador', 'Ambiente'),
    'Testes automáticos': ('ID', 'Verificação', 'Resultado', 'Evidência'),
    'Testes em jogo': ('ID', 'Bloqueante', 'Verificação') + REGIONS + ('Notas',),
    'Problemas conhecidos': ('ID', 'Gravidade', 'Estado', 'Verificação', 'Descrição'),
    'Aprovação final': ('Campo', 'Valor'),
}
IDENTITY_FIELDS = ('Versão', 'Estável alvo', 'Commit', 'Tag', 'Versão do WoT', 'SHA-256 do pacote')
APPROVAL_FIELDS = ('Decisão', 'Aprovado por', 'Data', 'Commit aprovado', 'Versão aprovada')

AUTOMATED = (
    ('auto.ci', 'GitHub Actions verde no commit da beta (python-package.yml)'),
    ('auto.runtime', 'python -B tests/run_python.py --suite runtime'),
    ('auto.build', 'python -B tests/run_python.py --suite build'),
    ('auto.frontend', 'npm --prefix build_tools/javascript test'),
    ('auto.artifacts', 'python -B tests/run_python.py --suite artifacts --wotmod <pacote da beta>'),
    ('auto.signature', 'release.json.sig e SHA256SUMS.txt públicos verificados'),
)
# (id, blocks a promotion, description). Rows added to a record never replace these.
IN_GAME = (
    ('install.clean', True, 'Instalação limpa com o instalador, sem mods anteriores'),
    ('install.manual', False, 'Instalação manual com o ZIP e Driftkings-defaults.zip'),
    ('install.upgrade', True, 'Instalação sobre a stable anterior preserva perfis e configurações'),
    ('updater.check', True, 'O atualizador encontra a versão no canal escolhido'),
    ('updater.apply', True, 'O atualizador descarrega, verifica e aplica a versão após reiniciar'),
    ('startup.client', True, 'Arranque até ao hangar sem exceções Driftkings no game.log'),
    ('startup.components', True, 'Todos os componentes ativos carregam; nenhum fica desativado por erro'),
    ('settings.panel', True, 'Painel de configurações abre, aplica e guarda alterações'),
    ('settings.profiles', True, 'Perfis: criar, mudar, importar e manter as configurações'),
    ('ui.gameface', True, 'Vistas Gameface em batalha e no hangar sem erros de layout'),
    ('ui.flash', True, 'Vistas Flash/Scaleform em batalha carregam e atualizam'),
    ('battle.players_panel', True, 'Painéis de jogadores: painel lateral e TAB'),
    ('battle.statistics', True, 'Estatísticas de jogadores aparecem e aplicam-se sem paragens'),
    ('battle.minimap', True, 'Minimapa: círculos, nomes e tamanho do mapa'),
    ('battle.markers', True, 'Marcadores de veículos'),
    ('battle.sixth_sense', False, 'Alerta do Sexto Sentido'),
    ('battle.high_caliber', False, 'Progresso do High Caliber'),
    ('battle.performance', False, 'Battle Performance e textos de eficiência'),
    ('battle.overlays', False, 'Informação do alvo, limites de canhão, contagem de mira e penetração'),
    ('battle.camera', False, 'Câmara de sniper, zoom em terceira pessoa e sons'),
    ('lobby.carousel', False, 'Carrossel de veículos'),
    ('lobby.hangar', False, 'Preferências do hangar, marcas, tripulação e reparações'),
    ('lobby.account_manager', False, 'Gestor de contas'),
    ('flow.consecutive', True, 'Várias batalhas seguidas sem erros nem estado residual'),
    ('flow.replays', True, 'Replays abrem e terminam sem erros'),
    ('mode.random', True, 'Modo: batalhas aleatórias'),
    ('mode.frontline', False, 'Modo: Linha da Frente'),
    ('mode.ranked', False, 'Modo: batalhas classificadas'),
    ('mode.other', False, 'Outros modos disponíveis no cliente'),
    ('performance.battle', False, 'Desempenho em batalha comparado com a stable anterior'),
    ('uninstall.reinstall', True, 'Desinstalação e reinstalação preservam as configurações do utilizador'),
)


# ------------------------------------------------------------------------------------------------ change impact
# Deterministic classification of the change between the previous stable release commit and the candidate commit.
# It never sets a result: it only names the categories, the catalogue rows the change targets, and whether the
# distributed runtime is provably unaffected. Mixed changes take every category; renamed files count under both
# names; deleted files count; anything not matched is `unknown`, which targets the full catalogue.
ALL_ROWS = tuple(name for name, _, _ in IN_GAME)
IMPACT_CATEGORIES = {   # category: (affects the distributed product, targeted catalogue row prefixes)
    'docs': (False, ()),
    'version': (False, ()),               # only the VERSION literal, or only version/channel in release.json
    'release-tooling': (False, ()),       # release manager, validation, K2 executor, tests: never in the product
    'release-security': (False, ()),      # CI and promotion-gate workflows: negative tests, no runtime
    'build-tooling': (True, ('',)),       # compiler and packaging: the product is rebuilt by it
    'gameface': (True, ('ui.gameface', 'settings.', 'lobby.')),
    'ui': (True, ('ui.flash', 'battle.')),
    'runtime': (True, ('',)),
    'updater': (True, ('install.', 'updater.', 'uninstall.', 'startup.')),
    'signing': (True, ('updater.', 'install.upgrade')),
    'native': (True, ('',)),
    'unknown': (True, ('',)),
}
NEGATIVE_TEST_CATEGORIES = ('updater', 'signing', 'release-security')
# Only modules that no product builder imports (test_release_authorization checks the import closure). Anything
# the compiler, the installer builder, the signer or the publisher uses (publication_state, run_retention, ...) is
# build tooling or signing, because it can change what is distributed.
RELEASE_TOOLING = frozenset('build_tools/%s.py' % name for name in (
    'release', 'release_state', 'validation_record', 'k2_validation', 'k2_schedule_worker'))
# They sign, finalize, select and upload the distributed files: signing impact (updater rows, negative tests).
PUBLICATION_TOOLS = frozenset('build_tools/%s.py' % name for name in (
    'sign_release', 'sign_candidate', 'publish_release', 'promote_release', 'update_release'))
VERSION_SOURCE = 'mod/res/scripts/client/driftkings/__init__.py'
RELEASE_DATA = 'build_data/release.json'


def path_category(path):
    """The category of one repository path. Order matters: the most specific rule comes first."""
    if path == 'licence':
        return 'updater'                  # shown by the installer (LicenseFile)
    if path.startswith('docs/') or (path.endswith('.md') and not path.startswith(('mod/', 'res/', 'installer/',
                                                                                    'build_data/', 'build_tools/'))):
        return 'docs'
    if path.startswith('.github/'):
        return 'release-security'
    if path in PUBLICATION_TOOLS:
        return 'signing'
    if path in RELEASE_TOOLING or path.startswith('tests/'):
        return 'release-tooling'
    if path in ('build_tools/build_installer.py', 'build_tools/validate_installer_assets.py') or \
            path.startswith('installer/'):
        return 'updater'
    if path == 'build_data/build_config.json' or path.startswith('build_data/patches/'):
        return 'native'
    if path == 'mod/res/scripts/client/driftkings/core/updater/signature.py':
        return 'signing'
    if path.startswith(('mod/res/scripts/client/driftkings/core/updater/', 'mod/res/gui/driftkings/updater/',
                        'mod/res/gui/driftkings/windows-files/')):
        return 'updater'
    if path.startswith('mod/res/gui/gameface/'):
        return 'gameface'
    if path.startswith(('mod/res/gui/', 'flash_source/')):
        return 'ui'
    if path.startswith(('mod/', 'res/')):
        return 'runtime'
    if path.startswith(('build_tools/', 'build_data/')) or path in ('eslint.config.cjs', 'release.cmd', 'debug.cmd',
                                                                     '.gitattributes'):
        return 'build-tooling'
    return 'unknown'


def parse_name_status(output):
    """(status, paths) from `git diff --name-status -M -z`; a rename or copy lists both paths."""
    fields = [item for item in output.split('\0')]
    changes, index = [], 0
    while index < len(fields) and fields[index]:
        status = fields[index]
        count = 2 if status[:1] in ('R', 'C') else 1
        paths = fields[index + 1:index + 1 + count]
        if len(paths) != count or not all(paths):
            raise ValueError('Unreadable change listing near %r' % status)
        changes.append((status, tuple(paths)))
        index += 1 + count
    return changes


def _version_only(path, read_base, read_head):
    """True when a modified version file differs only by the version (and, for release.json, the channel)."""
    try:
        before, after = read_base(path), read_head(path)
        if path == VERSION_SOURCE:
            return override_version(before, '0.0.0') == override_version(after, '0.0.0')
        import json
        old, new = json.loads(before), json.loads(after)
        for document in (old, new):
            document.pop('version', None)
            document.pop('channel', None)
        return old == new
    except (ValueError, KeyError, TypeError, OSError):
        return False


def classify_changes(changes, read_base=None, read_head=None):
    """{category: sorted paths} for a list of (status, paths)."""
    found = {}
    for status, paths in changes:
        for path in paths:
            category = path_category(path)
            if path in (VERSION_SOURCE, RELEASE_DATA) and status == 'M' and read_base and read_head:
                category = 'version' if _version_only(path, read_base, read_head) else (
                    'runtime' if path == VERSION_SOURCE else 'build-tooling')
            elif path == VERSION_SOURCE:
                category = 'runtime'
            found.setdefault(category, set()).add(path)
    return {category: sorted(paths) for category, paths in found.items()}


def impact_summary(base, head, files):
    """The requirements a classified change implies. Unperformed checks stay NOT TESTED whatever this says."""
    categories = sorted(files)
    product = any(IMPACT_CATEGORIES[name][0] for name in categories)
    prefixes = {prefix for name in categories for prefix in IMPACT_CATEGORIES[name][1]}
    rows = sorted(row for row in ALL_ROWS if any(row.startswith(prefix) for prefix in prefixes))
    native = any(name in ('native', 'unknown') for name in categories)
    release = product   # documentation, version or release-tooling only: the distributed product is unchanged
    text = ('%s..%s: %s; %s' % (base[:12], head[:12], ', '.join(categories) or 'no change',
                                'distributed product affected' if product else 'distributed runtime unaffected'))
    return dict(base=base, head=head, categories=categories, files=files, productAffected=product,
                runtimeUnaffected=not product and bool(categories), targetedRows=rows, releaseRequired=release,
                negativeTests=any(name in NEGATIVE_TEST_CATEGORIES for name in categories),
                regional=('current compatibility evidence for EU, NA, ASIA and CN' if native
                          else 'existing regional policy'), k2Required=True, summary=text)


def previous_release_commit(version, run_git, published):
    """Commit of the newest stable tag below version that is a published stable GitHub release, or None.

    run_git(*args) returns stdout or raises. published(tag) is True only for a published (not draft, not prerelease)
    release of that tag; a local or unpublished tag is skipped, so the comparison base is a genuine release.
    """
    contract = version_contract()
    candidate = contract.Version(version)
    tags = []
    for tag in run_git('tag', '--list', 'v*').split():
        try:
            parsed = contract.Version(tag[1:])
        except ValueError:
            continue
        if not parsed.prerelease and parsed < candidate:
            tags.append((parsed, tag))
    for parsed, tag in sorted(tags, key=lambda item: item[0], reverse=True):
        if published(tag) is True:
            return run_git('rev-list', '-n', '1', tag).strip()
    return None


def change_impact(version, head, run_git, published=None):
    """Impact of the candidate commit against the previous published stable release, or None when it cannot be
    established (no published release, no way to check publication, unreadable history): the full policy applies."""
    if published is None:
        return None
    try:
        base = previous_release_commit(version, run_git, published)
        if not base or not head:
            return None
        listing = run_git('-c', 'core.quotepath=false', 'diff', '--name-status', '-M', '-z', base, head)
        files = classify_changes(parse_name_status(listing), lambda path: run_git('show', '%s:%s' % (base, path)),
                                 lambda path: run_git('show', '%s:%s' % (head, path)))
    except Exception:   # any unreadable history: unknown impact, so the full policy applies and nothing is relaxed
        return None
    return impact_summary(base, head, files)


def record_path(version, root=ROOT):
    return root / RECORD_FOLDER / (version + '-validation.md')


def table(header, rows):
    lines = ['| ' + ' | '.join(header) + ' |', '|' + ' --- |' * len(header)]
    return lines + ['| ' + ' | '.join(row) + ' |' for row in rows]


def record_regions(game):
    return PRODUCTION_REGIONS if game == '<versão-do-wot>' or re.fullmatch(r'\d+(?:\.\d+){3}', game) and (
        tuple(int(part) for part in game.split('.')) >= (2, 4, 2, 0)) else REGIONS


def in_game_header(regions):
    return ('ID', 'Bloqueante', 'Verificação') + regions + ('Notas',)


def render(version='<versão-beta>', target='<versão-stable>', commit='<commit-completo>', game='<versão-do-wot>',
           package='<sha256-do-driftkings.wotmod>', automated=None, region_builds=None, region_evidence=None,
           issues=(), notes=None):
    """A blank record: every result starts NOT TESTED and the decision starts PENDING.

    automated: {check id: (result, evidence)} for the automatic rows that were actually run.
    region_builds: {region: client build text} for the regional table; decisions always stay as the default.
    region_evidence: {region: environment and evidence text}; it never changes a decision.
    notes: {in-game row id: note}; results stay NOT TESTED.
    issues: known-issue rows (id, severity, state, verification, description); an empty list keeps the table empty.
    """
    automated, region_builds, region_evidence = automated or {}, region_builds or {}, region_evidence or {}
    notes = notes or {}
    identity = (('Versão', version), ('Estável alvo', target), ('Commit', commit), ('Tag', 'v' + version),
                ('Versão do WoT', game), ('SHA-256 do pacote', package))
    decision = (('Decisão', PENDING), ('Aprovado por', '<nome>'), ('Data', '<AAAA-MM-DD>'),
                ('Commit aprovado', '<commit-completo>'), ('Versão aprovada', '<versão-beta>'))
    regions = record_regions(game)
    marker = PRODUCTION_MARKER if regions == PRODUCTION_REGIONS else MARKER
    lines = ['# Registo de validação de ' + version, '', marker, '',
             'Preenchido à mão por quem testou. Valores: `PASS`, `FAIL`, `NOT TESTED`, `NOT APPLICABLE`. '
             'Uma região nunca vale como prova de outra. Regras em [docs/releases/README.md](README.md).', '']
    lines += ['## Identificação', ''] + table(SECTIONS['Identificação'], identity)
    lines += ['', '## Regiões', '']
    lines += table(SECTIONS['Regiões'], [(region, PENDING if regions == PRODUCTION_REGIONS else NOT_VALIDATED,
                                          region_builds.get(region, '-'), '-', '-', region_evidence.get(region, '-'))
                                         for region in regions])
    lines += ['', '## Testes automáticos', '']
    lines += table(SECTIONS['Testes automáticos'], [(name, text) + tuple(automated.get(name, (NOT_TESTED, '-')))
                                                    for name, text in AUTOMATED])
    lines += ['', '## Testes em jogo', '']
    lines += table(in_game_header(regions), [(name, 'YES' if blocking else 'NO', text) +
                                                (NOT_TESTED,) * len(regions) + (notes.get(name, '-'),)
                                                for name, blocking, text in IN_GAME])
    lines += ['', '## Problemas conhecidos', ''] + table(SECTIONS['Problemas conhecidos'], tuple(issues))
    lines += ['', '## Aprovação final', ''] + table(SECTIONS['Aprovação final'], decision)
    return '\n'.join(lines) + '\n'


def split_row(line):
    return [cell.strip() for cell in re.split(r'(?<!\\)\|', line.strip()[1:-1])]


def parse(text):
    """Tables of a record by section; layout errors raise ValueError instead of being guessed around."""
    require(isinstance(text, str) and len(text.encode('utf-8')) <= MAX_RECORD, 'Validation record is too large')
    require((MARKER in text) != (PRODUCTION_MARKER in text), 'Not a validation record (missing or conflicting format marker)')
    regions = PRODUCTION_REGIONS if PRODUCTION_MARKER in text else REGIONS
    text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
    found, current = {}, None
    for line in text.splitlines():
        heading = re.match(r'##\s+(.+?)\s*$', line)
        if heading:
            current = heading.group(1)
            require(current not in found, 'Duplicate record section: ' + current)
            found[current] = []
        elif current is not None and line.strip().startswith('|'):
            found[current].append(split_row(line))
    tables = {}
    for name, header in SECTIONS.items():
        if name == 'Testes em jogo':
            header = in_game_header(regions)
        require(name in found, 'Missing record section: ' + name)
        rows = found[name]
        require(len(rows) >= 2 and tuple(rows[0]) == header, 'Unexpected table header in section: ' + name)
        require(all(len(row) == len(header) for row in rows), 'Malformed table row in section: ' + name)
        tables[name] = rows[2:]
    return tables


def fields(rows, expected, section):
    values = {}
    for name, value in rows:
        require(name not in values, 'Duplicate field in %s: %s' % (section, name))
        values[name] = value
    require(set(values) == set(expected), 'Unexpected fields in section: ' + section)
    return values


def valid_date(value):
    try:
        return date.fromisoformat(value) if re.match(r'\A\d{4}-\d{2}-\d{2}\Z', value) else None
    except ValueError:
        return None


def is_placeholder(value):
    return not value or value == '-' or '<' in value or '>' in value


# Beta-only exception: a prerelease may be published before K2 (production-signed update test) because the
# updater can only test a published release. It needs an OPEN K2 row carrying a documented owner authorization.
PRERELEASE_K2_MARKER = 'Exceção de prerelease K2 autorizada pelo proprietário'


def k2_prerelease_exception_documented(description):
    """True only when the K2 row names the exception, its reason and the owner authorization."""
    return PRERELEASE_K2_MARKER in description and 'Motivo:' in description and 'Data da autorização:' in description


def evaluate(text, version, target=None, commit=None, prerelease_k2=False, impact=None):
    """Return the approved summary of a record, or raise ValueError listing every reason it does not pass.

    prerelease_k2=True accepts an OPEN K2 row only with the documented prerelease exception (beta publication).
    Stable promotion never passes it.

    impact: a change_impact() result. The single relaxation it can grant: when it is bound to this record's commit
    and proves the distributed runtime unaffected (only documentation, version, release-tooling or release-security
    paths changed since the previous stable release), a production record needs no runtime-verified realm, provided
    every one of EU, NA, ASIA and CN is SOURCE VERIFIED with the candidate digest. In-game rows then need no result;
    they stay as recorded. Every other requirement (automatic checks, K2, issues, approval) is unchanged.
    """
    tables = parse(text)
    problems = []
    identity = fields(tables['Identificação'], IDENTITY_FIELDS, 'Identificação')
    approval = fields(tables['Aprovação final'], APPROVAL_FIELDS, 'Aprovação final')
    recorded = identity['Commit']
    if identity['Versão'] != version or identity['Tag'] != 'v' + version:
        problems.append('Record identifies %s, not %s' % (identity['Versão'], version))
    if target is not None and identity['Estável alvo'] != target:
        problems.append('Record targets stable %s, not %s' % (identity['Estável alvo'], target))
    if not re.match(r'\A[0-9a-f]{40}\Z', recorded):
        problems.append('Record commit must be a full lowercase SHA-1')
    elif commit is not None and recorded != commit:
        problems.append('Record commit %s differs from %s' % (recorded[:12], commit[:12]))
    if not re.match(r'\A[0-9a-f]{64}\Z', identity['SHA-256 do pacote']):
        problems.append('Record package digest must be a lowercase SHA-256')
    if is_placeholder(identity['Versão do WoT']):
        problems.append('Record has no World of Tanks version')

    expected_regions = record_regions(identity['Versão do WoT'])
    require((PRODUCTION_MARKER in text) == (expected_regions == PRODUCTION_REGIONS),
            'Validation record format does not match the game version')
    if version == '0.1.7-beta.2':
        require(expected_regions == PRODUCTION_REGIONS, 'This candidate requires the production validation format')
    regions = {}
    for row in tables['Regiões']:
        require(row[0] not in regions and row[0] in expected_regions, 'Unknown or duplicate region: ' + row[0])
        regions[row[0]] = row
    require(set(regions) == set(expected_regions), 'Every region must be listed, even when not validated')
    production = expected_regions == PRODUCTION_REGIONS
    decisions = (RUNTIME_VERIFIED, SOURCE_VERIFIED, OWNER_WAIVER, 'EXPECTED COMPATIBLE', PENDING,
                 'INCOMPATIBLE', 'OUT OF SCOPE') if production else (VALIDATED, NOT_VALIDATED)
    for row in regions.values():
        require(row[1] in decisions, 'Invalid region decision: ' + row[1])
    runtime = RUNTIME_VERIFIED if production else VALIDATED
    validated = [name for name in expected_regions if regions[name][1] in (runtime, OWNER_WAIVER)]
    source_verified = [name for name in expected_regions if regions[name][1] == SOURCE_VERIFIED]
    relaxed = (production and impact is not None and impact.get('runtimeUnaffected') is True and commit is not None
               and impact.get('head') == commit == recorded and not validated
               and set(source_verified) == set(expected_regions))
    if not validated and not relaxed:
        problems.append('At least one runtime-verified production realm is required' if production
                        else 'No region is marked VALIDATED')
    accounted = set(validated + source_verified) | {
        name for name in expected_regions if regions[name][1] == OUT_OF_SCOPE and name in OUT_OF_SCOPE_REGIONS}
    if production and accounted != set(expected_regions):
        problems.append('Each global distribution realm requires runtime or source evidence')
    for name in validated + source_verified:
        if production:
            evidence = regions[name][5]
            digest = identity['SHA-256 do pacote']
            if not re.fullmatch(r'[0-9a-f]{64}', digest) or digest not in evidence.split():
                problems.append('Region %s evidence must include the candidate SHA-256 as a separate token' % name)
            if not any(token.startswith('evidence=') and len(token) > 9 for token in evidence.split()):
                problems.append('Region %s needs an evidence reference (evidence=<path-or-URL>)' % name)
        if not valid_date(regions[name][3]):
            problems.append('Region %s has no valid test date' % name)
        if any(is_placeholder(regions[name][index]) for index in (2, 4, 5)):
            problems.append('Region %s needs client build, validator and environment' % name)

    automated = {}
    for name, _, result, evidence in tables['Testes automáticos']:
        require(name not in automated, 'Duplicate automatic check: ' + name)
        require(result in RESULTS, 'Invalid result for %s: %s' % (name, result))
        automated[name] = result
        if result == FAIL:
            problems.append('Automatic check failed: ' + name)
        elif result == PASS and is_placeholder(evidence):
            problems.append('Automatic check %s has no evidence' % name)
    for name, _ in AUTOMATED:
        if name not in automated:
            problems.append('Missing automatic check: ' + name)
        elif automated[name] in (NOT_TESTED, NOT_APPLICABLE):
            problems.append('Automatic check was not run: ' + name)

    catalogue = {name: blocking for name, blocking, _ in IN_GAME}
    seen, failed = {}, []
    for row in tables['Testes em jogo']:
        name, blocking, notes = row[0], row[1], row[-1]
        require(name not in seen, 'Duplicate in-game check: ' + name)
        seen[name] = row
        require(blocking in ('YES', 'NO'), 'Invalid blocking flag for ' + name)
        if name in catalogue and (blocking == 'YES') != catalogue[name]:
            problems.append('Blocking flag of %s differs from the catalogue' % name)
        results = dict(zip(expected_regions, row[3:3 + len(expected_regions)]))
        for region, result in results.items():
            require(result in RESULTS, 'Invalid result for %s/%s: %s' % (name, region, result))
            if result == FAIL:
                failed.append(name)
                if blocking == 'YES':
                    problems.append('Blocking check failed: %s (%s)' % (name, region))
        if blocking == 'YES' or catalogue.get(name):
            # An owner-waived region is not re-tested: its in-game rows are waived with the runtime test.
            for region in validated:
                if regions[region][1] == OWNER_WAIVER:
                    continue
                if results[region] == NOT_TESTED:
                    problems.append('Blocking check not tested in validated region %s: %s' % (region, name))
                elif results[region] == NOT_APPLICABLE and is_placeholder(notes):
                    problems.append('Blocking check %s is NOT APPLICABLE in %s without a reason' % (name, region))
    for name in catalogue:
        if name not in seen:
            problems.append('Missing in-game check: ' + name)

    issues = {}
    for name, severity, state, check, description in tables['Problemas conhecidos']:
        require(name not in issues, 'Duplicate known issue: ' + name)
        require(severity in SEVERITIES, 'Invalid issue severity: ' + severity)
        require(state in ISSUE_STATES, 'Invalid issue state: ' + state)
        issues[name] = (severity, state, check)
        if is_placeholder(description):
            problems.append('Known issue %s has no description' % name)
        if severity == 'BLOCKER' and state != 'FIXED':
            excepted = prerelease_k2 and name == 'K2' and state == 'OPEN' and k2_prerelease_exception_documented(description)
            if not excepted:
                problems.append('Blocking issue is not fixed: ' + name)
    listed = {check for _, _, check in issues.values()}
    for name in failed:
        if name not in listed:
            problems.append('Failed check has no known issue: ' + name)

    decision = approval['Decisão']
    if decision not in (APPROVED, PENDING, REJECTED):
        problems.append('Invalid decision: ' + decision)
    elif decision != APPROVED:
        problems.append('Record decision is ' + decision)
    if is_placeholder(approval['Aprovado por']):
        problems.append('Record has no approver')
    approved_on = valid_date(approval['Data'])
    if approved_on is None:
        problems.append('Record has no valid approval date')
    else:
        for name in validated:
            tested = valid_date(regions[name][3])
            if tested is not None and tested > approved_on:
                problems.append('Approval predates the tests in ' + name)
    if approval['Commit aprovado'] != recorded:
        problems.append('Approved commit differs from the recorded commit')
    if approval['Versão aprovada'] != identity['Versão']:
        problems.append('Approved version differs from the recorded version')
    if problems:
        raise ValueError('; '.join(problems))
    return dict(version=version, target=identity['Estável alvo'], commit=recorded, gameVersion=identity['Versão do WoT'],
                packageSha256=identity['SHA-256 do pacote'], approvedBy=approval['Aprovado por'],
                approvedOn=approval['Data'], validatedRegions=validated,
                notValidatedRegions=[name for name in expected_regions if name not in validated + source_verified],
                **({'sourceVerifiedRegions': source_verified} if production else {}),
                knownIssues=sorted(name for name, issue in issues.items() if issue[1] != 'FIXED'),
                **({'impactRelaxation': 'runtime unaffected since %s; all realms source verified' % impact['base']}
                   if relaxed else {}))


def stable_target(version):
    """The stable version a beta or release candidate promotes to."""
    parsed = version_contract().Version(version)
    require(parsed.prerelease and parsed.prerelease[0] in ('beta', 'rc') and not parsed.metadata,
            'Only beta or rc versions can be promoted: ' + version)
    return '%d.%d.%d' % parsed.release


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('new', help='Write a blank record; never overwrites one')
    create.add_argument('version')
    create.add_argument('--target', help='Build target for this record (default: legacy production version)')
    create.add_argument('--commit', required=True, help='Full commit of the published beta')
    create.add_argument('--package-sha256', required=True, help='SHA-256 of its driftkings.wotmod')
    check = commands.add_parser('check', help='Evaluate a record offline')
    check.add_argument('version')
    args = parser.parse_args()
    try:
        path = record_path(args.version)
        target = stable_target(args.version)
        if args.command == 'check':
            for key, value in evaluate(path.read_bytes().decode('utf-8'), args.version, target).items():
                print('%s: %s' % (key, value))
            return
        require(not path.exists(), 'Refusing to overwrite ' + str(path))
        config = read_json(ROOT / 'build_data/build_config.json')
        game = target_spec(config, args.target)['game_version'] if args.target else config['game']['version']
        text = render(args.version, target, args.commit, game, args.package_sha256)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        print('Wrote %s; results stay NOT TESTED until a person records them.' % path)
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, 'Validation record: %s\n' % error)


if __name__ == '__main__':
    main()
