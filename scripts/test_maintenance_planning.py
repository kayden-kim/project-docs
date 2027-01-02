# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check that a drafted plan copies reviewed links and limits, and leaves everything else open."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.agents/skills/verification-maintenance/scripts'))
from evidence import digest, read, validate_plan, write
from formal_coverage import report as summarize
import planning
from planning import draft
from report import main


TEMPLATE = ROOT / 'docs/templates/formal-coverage.template.json'  # The inventory example that projects copy.
FIRST, LOST, NOTICE = 'orders.md:SCN-1', 'orders.md:SCN-2', 'orders.md:SCN-3'
RACE, RETRY = 'design::cancel/concurrent/RefundOnce', 'design::cancel/retry/RefundOnce'
ONCE, UNIT = 'rules::orders/refund-once', 'rules::orders/refund-unit'
JUNIT = '''<testsuite name="api" tests="2"><testcase classname="api.Refund" name="repeat"/>
<testcase classname="api.Refund" name="lost"/></testsuite>'''


def receipt(kind, checks, inventory_hash=None):
    """One complete batch of scripts/formal.py with the measured workload of each check."""
    rows = {name: {'status': 'passed', 'collected': 1, 'executed': 1, 'skipped': 0, 'evidence': '1.log',
                   'run': {'id': 'run-1', 'at': '2027-01-01T00:00:00+00:00', 'scope': kind, 'origin': 'executed',
                           'observed': True, 'revision': 'orders-v2', 'input_hash': '0' * 64, 'log_hash': '0' * 64,
                           'duration_ms': 1.5, 'workload': workload}} for name, workload in checks.items()}
    data = {'revision': 'orders-v2', 'inventory_hash': inventory_hash, 'results': {}, 'properties': {},
            'metrics': {'executed': len(rows), 'reused': 0, 'excluded': 0, 'target': None}}
    data['properties' if kind == 'properties' else 'results'] = rows
    if kind == 'properties':
        data['selection'] = {'mode': 'all', 'groups': ['properties']}
    return data


def tagged(*tags, status='passed'):
    return {'scenarios': list(tags), 'status': status, 'evidence': 'api.xml', 'log_hash': '0' * 64}


class PlanningTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(chdir(tmp.name))  # Entered last, so that Windows can remove the folder afterwards.
        raw = TEMPLATE.read_bytes()
        self.template = json.loads(raw)
        Path('formal-coverage.json').write_bytes(raw)
        Path('api.xml').write_text(JUNIT, encoding='utf-8')
        digest = hashlib.sha256(raw).hexdigest()
        self.design = receipt('formal', {'cancel/concurrent/RefundOnce': {'states': 40, 'depth': 6},
                                         'cancel/retry/RefundOnce': {'states': 90, 'depth': 8}}, digest)
        self.rules = receipt('properties', {'orders/refund-once': {'cases': 500, 'max_sequence': 4},
                                            'orders/refund-unit': {}}, digest)
        self.tests = {'revision': 'orders-v2', 'run_id': 'night', 'tests': {
            'api.Refund.repeat': tagged(FIRST), 'api.Refund.lost': tagged(LOST)}}
        self.source = {'suites': {
            'design': {'layer': 'formal', 'format': 'formal', 'report': 'formal.json'},
            'rules': {'layer': 'property', 'format': 'properties', 'report': 'properties.json'},
            'api': {'layer': 'integration', 'format': 'junit', 'report': 'api.xml'}},
            'inventory': 'formal-coverage.json', 'scenarios': 'tests.json'}

    def save(self, name, value):
        Path(name).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return Path(name)

    def draft(self, **changes):
        self.save('formal.json', self.design)
        self.save('properties.json', self.rules)
        self.save('tests.json', self.tests)
        source = {key: value for key, value in (self.source | changes).items() if value is not None}
        return draft(self.save('source.json', source))

    def noted(self, plan, *items):
        """The fields whose review note lists exactly these items."""
        return [row['field'] for row in plan['draft']['review'] if sorted(row.get('items', ())) == sorted(items)]

    def test_reviewed_links_and_limits_become_a_plan_after_the_open_questions_are_answered(self):
        plan = self.draft()
        rows = {key: row['tests'] for key, row in plan['coverage'].items()}
        self.assertEqual(rows, {
            f'formal:refund-once@{FIRST}': [RACE, RETRY], f'formal:refund-once@{LOST}': [RACE, RETRY],
            f'property:refund-once@{FIRST}': [ONCE, UNIT], f'property:refund-once@{LOST}': [ONCE, UNIT],
            f'formal:refund-once/lost-reply@{LOST}': [RETRY], f'formal:refund-once/lost-reply:remaining@{LOST}': [],
            f'property:refund-once/lost-reply@{LOST}': [],
            f'integration:{FIRST}': ['api::api.Refund.repeat'], f'integration:{LOST}': ['api::api.Refund.lost']})
        # The adopted limits are kept, not the larger volume that this one run happened to reach.
        self.assertEqual(plan['minimums'], {
            RACE: {'checked_predicates': ['RefundOnce']},
            RETRY: {'depth': 3, 'state_hits': {'reply-lost': 1}, 'checked_predicates': ['RefundOnce']},
            ONCE: {'cases': 100, 'max_sequence': 2, 'test_ids': ['Refund.test_once', 'Refund.test_retry'],
                   'class_hits': {'duplicate-request': 10},
                   'test_class_hits': {'Refund.test_retry': {'duplicate-request': 5}}},
            UNIT: {'test_ids': ['Refund.test_repeated_order']}})
        self.assertEqual(plan['protected'], sorted({test for tests in rows.values() for test in tests}))
        self.assertEqual(plan['coverage'][f'formal:refund-once/lost-reply@{LOST}']['regressions'], [RETRY])
        # A partial link must not read as if it covered the whole boundary.
        self.assertIn('첫 재시도까지만', plan['coverage'][f'formal:refund-once/lost-reply@{LOST}']['observe'])
        self.assertEqual(self.noted(plan, NOTICE), ['coverage'])
        self.assertFalse(any('다른 버전' in row['reason'] for row in plan['draft']['review']))

        with self.assertRaises(ValueError):
            validate_plan(copy.deepcopy(plan))
        del plan['draft']
        answers = [(plan, 'scope', '주문 취소'), (plan, 'conditions', 'v2 / 시드 7'), (plan, 'required', {}),
                   *((spec, 'command', ['run', name]) for name, spec in plan['suites'].items()),
                   *((row, 'observe', '환불 기록 한 건') for row in plan['coverage'].values() if row['observe'] is None)]
        # The remaining part of the partial link has to be named as well; it cannot pass as covered.
        self.assertIsNone(plan['coverage'][f'formal:refund-once/lost-reply:remaining@{LOST}']['observe'])
        self.assertEqual(len(answers), 9)
        for target, field, answer in answers:
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_plan(copy.deepcopy(plan))
            self.assertIsNone(target[field])
            target[field] = answer
        validate_plan(plan)

    def test_the_coverage_summary_gives_the_same_plan_and_describes_ordinary_tests(self):
        expected = '같은 주문의 환불 기록은 한 건이다'
        summary = summarize(self.template, adopted={tag: {'기대 결과': expected} for tag in (FIRST, LOST, NOTICE)},
                            tests=self.tests)
        summary['inventory_hash'] = self.design['inventory_hash']
        self.save('summary.json', summary)
        plan, other = self.draft(), self.draft(inventory='summary.json', scenarios=None)
        for tag in (FIRST, LOST):
            self.assertEqual(other['coverage'][f'integration:{tag}']['observe'], expected)
            plan['coverage'][f'integration:{tag}']['observe'] = expected
        for field in ('suites', 'coverage', 'protected', 'minimums'):
            self.assertEqual(other[field], plan[field])
        self.assertEqual(self.noted(other, NOTICE), ['coverage'])

    def test_a_required_mutation_protects_only_the_check_that_must_detect_it(self):
        self.template['protection'].update(rules=[], scenarios=[])
        self.save('formal-coverage.json', self.template)
        plan = self.draft()
        self.assertEqual(plan['protected'], [RETRY])
        self.assertEqual([key for key, row in plan['coverage'].items() if 'regressions' in row],
                         [f'formal:refund-once/lost-reply@{LOST}'])
        # Both receipts belong to the inventory before this edit.
        self.assertEqual([row['field'] for row in plan['draft']['review'] if '다른 버전' in row['reason']],
                         ['suites.design', 'suites.rules'])

    def test_ordinary_reports_alone_never_imply_coverage_or_run_a_command(self):
        Path('api.xml').write_text('''<testsuite name="api" tests="3" failures="1" skipped="1">
            <testcase classname="Cart" name="adds"/><testcase classname="Cart" name="pays"><failure/></testcase>
            <testcase classname="Cart" name="later"><skipped/></testcase></testsuite>''', encoding='utf-8')
        run = [sys.executable, '-c', "open('ran', 'w')"]
        plan = self.draft(suites={
            'unit': {'layer': 'unit', 'format': 'junit', 'report': 'api.xml', 'command': run, 'result': 'stdout'},
            'web': {'layer': 'e2e', 'format': 'junit', 'report': 'api.xml'}}, inventory=None, scenarios=None)
        self.assertEqual((plan['coverage'], plan['protected']), ({}, []))
        self.assertNotIn('minimums', plan)
        self.assertEqual(plan['suites'], {
            'unit': {'layer': 'unit', 'format': 'junit', 'command': run, 'result': 'stdout'},
            'web': {'layer': 'e2e', 'format': 'junit', 'command': None}})
        self.assertFalse(Path('ran').exists())
        for suite in ('unit', 'web'):
            self.assertEqual(self.noted(plan, *(f'{suite}::Cart.{name}' for name in ('adds', 'pays', 'later'))),
                             ['coverage'])
            self.assertEqual(plan['draft']['reports'][suite]['cases'], {'passed': 1, 'failed': 1, 'skipped': 1})
            self.assertIn({'Cart.pays': 'failed', 'Cart.later': 'skipped'},
                          [row.get('items') for row in plan['draft']['review'] if row['field'] == f'suites.{suite}'])

    def test_scenario_tags_link_only_a_test_that_one_report_contains(self):
        suites = {name: {'layer': layer, 'format': 'junit', 'report': 'api.xml'}
                  for name, layer in (('api', 'integration'), ('web', 'e2e'))}
        self.tests['tests'] = {'api.Refund.repeat': tagged(FIRST), 'web::api.Refund.lost': tagged(LOST, status='failed'),
                               'Refund.lost': tagged(NOTICE)}
        plan = self.draft(suites=suites, inventory=None)
        self.assertEqual({key: row['tests'] for key, row in plan['coverage'].items()},
                         {f'e2e:{LOST}': ['web::api.Refund.lost']})
        # One name is in both suites; the other only resembles a collected test.
        self.assertEqual(self.noted(plan, 'api.Refund.repeat', 'Refund.lost'), ['coverage'])
        self.assertEqual(self.noted(plan, FIRST, NOTICE), ['coverage'])
        self.assertEqual(self.noted(plan, 'web::api.Refund.lost'), ['coverage'])  # Its two verdicts disagree.

    def test_gaps_unclassified_rules_and_missing_results_stay_visible(self):
        rule = self.template['rules'][0]
        rule.update(coverage='unclassified', note='미검토', properties={'coverage': 'not_applicable', 'note': '순서 문제'})
        del rule['checks']
        boundary = rule['boundaries'][0]
        boundary['checks'] = ['cancel/retry/RefundOnce', 'cancel/other']
        self.template['check_policy']['cancel/other'] = {'kind': 'model'}
        self.save('formal-coverage.json', self.template)
        plan = self.draft()
        self.assertEqual({key: row['tests'] for key, row in plan['coverage'].items() if 'refund-once' in key}, {
            f'formal:refund-once/lost-reply@{LOST}': ['design::cancel/other', RETRY],
            f'formal:refund-once/lost-reply:remaining@{LOST}': [],
            f'property:refund-once/lost-reply@{LOST}': []})
        self.assertEqual(self.noted(plan, 'formal:refund-once'), ['coverage'])
        self.assertEqual(self.noted(plan, 'design::cancel/other'), ['coverage'])
        self.assertEqual(self.noted(plan, RACE), ['coverage'])  # It ran, but nothing says what it observes.
        boundary['checks'] = []
        self.save('formal-coverage.json', self.template)
        with self.assertRaises(ValueError):
            self.draft()

    def test_permissions_impact_and_exceptions_are_copied_or_asked_for_but_never_guessed(self):
        decisions = {'permissions': {'tests': ['tests/'], 'product': ['src/refund.py'], 'approval': '환불 결함 수정 승인'},
                     'impact': {'tests/': ['design', 'rules', 'api']},
                     'exceptions': {'api::api.Refund.lost': {'status': 'skipped', 'reason': '외부 결제 환경 필요'}}}
        plan = self.draft(**decisions)
        self.assertEqual({field: plan[field] for field in decisions}, decisions)
        self.assertFalse(decisions.keys() & {row['field'] for row in plan['draft']['review']})

        plan = self.draft(impact=decisions['impact'])
        self.assertFalse({'permissions', 'exceptions'} & plan.keys())
        asked = [row['field'] for row in plan['draft']['review']]
        self.assertEqual([asked.count(field) for field in decisions], [1, 0, 1])

        for changes in ({'permissions': {'tests': ['tests/'], 'products': ['src/']}}, {'impact': {'tests/': ['web']}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.draft(**changes)

    def test_the_current_inventory_never_replaces_an_adopted_condition_or_lowers_its_floor(self):
        plan = self.draft(scope='주문 취소', conditions='v2', required={}, purpose='operation')
        del plan['draft']
        once = f'property:refund-once@{FIRST}'
        plan['coverage'][once].update(observe='환불 한 건과 잔액', tests=[ONCE], regressions=[])
        plan['minimums'][ONCE]['cases'] = 900  # The inventory asks for 100.
        plan['minimums'][UNIT] = {'test_ids': ['Refund.test_repeated_order'], 'cases': 1}
        del plan['minimums'][RACE], plan['coverage'][f'formal:refund-once@{LOST}']
        plan['protected'] = []
        for name, spec in plan['suites'].items():
            spec['command'] = ['run', name]
        stub = SimpleNamespace(
            id='night', scope='주문 취소', plan=plan, final=[], finished=0, same_machine=True, problems={}, defects={},
            deferrals={}, record={'attestations': {}, 'required': {}}, state={'revision': 'a', 'checked_at': 'b'},
            changed=lambda root, files: set(), witnesses=lambda: [], regressions=dict)
        with mock.patch.object(planning, 'Completed', return_value=stub), \
                mock.patch.object(planning, 'observe', return_value=('a', {})):
            merged = self.draft(previous='night.json')
        row = merged['coverage'][once]
        self.assertEqual((row['observe'], row['tests'], row['regressions']), ('환불 한 건과 잔액', [ONCE], [ONCE]))
        self.assertEqual((merged['minimums'][ONCE]['cases'], merged['minimums'][UNIT]['cases']), (900, 1))
        self.assertEqual(merged['minimums'][RACE], {'checked_predicates': ['RefundOnce']})
        # Protection that the inventory requires now comes back even though the earlier plan had dropped it.
        self.assertLessEqual({RACE, RETRY, ONCE, UNIT}, set(merged['protected']))
        conflicts = next(row['items'] for row in merged['draft']['review'] if '이전 값' in row['reason'])
        self.assertEqual(conflicts.keys(), {once, ONCE, UNIT})
        self.assertEqual(self.noted(merged, f'formal:refund-once@{LOST}'), ['coverage'])

    def test_an_inventory_or_a_receipt_can_be_the_source_itself(self):
        plan = draft(Path('formal-coverage.json'))
        self.assertEqual(plan['suites'], {
            'formal': {'layer': 'formal', 'format': 'formal', 'command': None},
            'properties': {'layer': 'property', 'format': 'properties', 'command': None}})
        self.assertEqual(self.noted(plan, 'formal::cancel/concurrent/RefundOnce', 'formal::cancel/retry/RefundOnce',
                                    'properties::orders/refund-once', 'properties::orders/refund-unit'), ['coverage'])
        for kind, data in (('formal', self.design), ('properties', self.rules)):
            plan = draft(self.save('receipt.json', data))
            self.assertEqual((list(plan['suites']), plan['coverage']), ([kind], {}))
            self.assertEqual(plan['draft']['reports'][kind]['cases'], {'passed': 2})

    def test_partial_evidence_and_mistyped_sources_are_rejected(self):
        junit = {'format': 'junit', 'report': 'api.xml'}
        for changes in ({'inventroy': 'formal-coverage.json'}, {'suites': {}, 'inventory': None},
                        {'suites': {'api': dict(junit, layer='unit', results='stdout')}},
                        {'suites': {'api': dict(junit, layer='manual')}},
                        {'suites': {'api': {'layer': 'unit', 'format': 'properties', 'report': 'properties.json'}}},
                        {'suites': {'api': dict(junit, layer='unit', command='just test')}},
                        {'suites': {'api': {'layer': 'unit', 'format': 'junit'}}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.draft(**changes)
        self.rules['metrics']['excluded'] = 1
        with self.assertRaises(ValueError):
            self.draft()


CHECKS = """from price import charge

def limit():
    assert charge(10, 12) == 0

def copy():
    assert charge(10, 12) == 0
"""
RUNNER = """import sys
import checks
from pathlib import Path
output, only = sys.argv[1], sys.argv[3:]
rows = []
for name in only or ['limit', 'copy']:
    if not hasattr(checks, name):
        continue
    try:
        getattr(checks, name)()
        rows.append(f'<testcase classname="Cart" name="{name}"/>')
    except AssertionError:
        rows.append(f'<testcase classname="Cart" name="{name}"><failure type="AssertionError" message="overdrawn"/></testcase>')
Path(output).write_text(f'<testsuite tests="{len(rows)}">{"".join(rows)}</testsuite>')
sys.exit(any('failure' in row for row in rows))
"""
LIMIT, COPY = 'unit::Cart.limit', 'unit::Cart.copy'
RUN = [sys.executable, '-B', 'run.py', '{result}']
HANDED = {
    'scope': 'checkout', 'conditions': 'fixed cart', 'protected': [LIMIT],
    'permissions': {'tests': ['checks.py'], 'product': ['price.py'], 'approval': 'decision 7'},
    'impact': {'checks.py': ['unit', 'web', 'docs'], 'price.py': ['unit']},
    'required': {'lint': {'kind': 'command', 'command': [sys.executable, '-c', 'pass']}},
    'suites': {name: {'layer': 'unit', 'format': 'junit', 'command': [*RUN, name, *checks]}
               for name, checks in (('unit', ()), ('web', ('limit',)), ('docs', ('limit',)))},
    'coverage': {
        'floor': {'scenario': 'cart:1', 'layer': 'unit', 'observe': 'never below zero', 'tests': [LIMIT, COPY]},
        'shown': {'scenario': 'cart:2', 'layer': 'unit', 'observe': 'same on both', 'tests': [LIMIT, 'web::Cart.limit']},
        'docs': {'scenario': 'cart:3', 'layer': 'unit', 'observe': 'example holds', 'tests': ['docs::Cart.limit']}}}
REPLAY = {'rule': 'floor', 'input': 'cart.json', 'repro': 'charge(10, 12)', 'violation': 'overdrawn'}


def git(folder, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=folder, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def commit(folder):
    git(folder, 'add', '-A')
    git(folder, 'commit', '-qm', 'change')


def cli(run, action, value=None, *, project='project', expected=0):
    """Call the command line in the project folder below the current directory."""
    if action == 'start':
        from test_verification_maintenance import grant
        grant(Path(project).resolve(), run, value, extra_commands=[[*RUN, '{input}', 'limit']])
    if isinstance(value, dict):
        write(Path(f'{action}.json').resolve(), value)
        value = Path(f'{action}.json').resolve()
    stream = io.StringIO()
    with chdir(project), redirect_stderr(stream), redirect_stdout(stream):
        code = main([run, '--' + action, *([str(value)] if value is not None else [])])
    if code != expected:
        raise AssertionError((run, action, code, stream.getvalue()))


def complete(run, plan):
    for action, value in (('start', plan), ('finish', None), ('check', None)):
        cli(run, action, value)


class HandoverTest(unittest.TestCase):
    """Completed runs of the real command line, each copied before a test changes it."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.source = Path(tmp.name).resolve()
        fixed = 'def charge(total, amount):\n    return max(0, total - amount)\n'
        for kind, product in (('reduced', fixed), ('repaired', fixed.replace('max(0, total - amount)', 'total - amount'))):
            project = cls.source / kind / 'project'
            project.mkdir(parents=True)
            for name, text in (('.gitignore', '/.work/\n'), ('price.py', product), ('checks.py', CHECKS),
                               ('run.py', RUNNER), ('cart.json', '[10, 12]')):
                (project / name).write_text(text, encoding='utf-8')
            git(project, 'init', '-q')
            commit(project)
            shutil.copytree(project, project.with_name('trial'))
        with chdir(cls.source / 'reduced'):
            plan = HANDED
            cli('second', 'start', plan)
            cli('second', 'before', {
                'id': 'copy', 'goal': 'simplify', 'files': ['checks.py'], 'change': 'drop the copy',
                'reductions': {COPY: {'to': LIMIT, 'reason': 'same input and check'}}})
            for folder in ('trial', 'project'):
                Path(folder, 'checks.py').write_text(CHECKS.partition('def copy')[0], encoding='utf-8')
                if folder == 'trial':
                    cli('second', 'after', Path('trial').resolve())
                    cli('second', 'accept', {key: {
                        'status': 'direct', 'evidence': '10 minus 12 is still zero',
                        'tests': [test for test in row['tests'] if test != COPY]} for key, row in plan['coverage'].items()})
            cli('second', 'finish')
            cli('second', 'check')
            commit(Path('project'))
        with chdir(cls.source / 'repaired'):
            plan = copy.deepcopy(HANDED)
            plan.update(protected=[], suites={'unit': {**HANDED['suites']['unit'], 'command': [*RUN, 'unit', 'limit']}},
                        coverage={'floor': {**HANDED['coverage']['floor'], 'tests': [LIMIT]}},
                        impact={'price.py': ['unit']})
            cli('fix', 'start', plan)
            cli('fix', 'before', {'id': 'floor', 'goal': 'repair', 'files': ['price.py'], 'change': 'stop at zero',
                                  'replays': {LIMIT: REPLAY | {'command': [*RUN, '{input}', 'limit']}}})
            Path('trial/price.py').write_text(fixed, encoding='utf-8')
            cli('fix', 'after', Path('trial').resolve())
            cli('fix', 'accept', {'floor': {'status': 'direct', 'evidence': 'zero', 'tests': [LIMIT]}})
            Path('project/price.py').write_text(fixed, encoding='utf-8')
            cli('fix', 'finish')
            cli('fix', 'check')
            commit(Path('project'))

    def use(self, kind):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        shutil.copytree(self.source / kind / 'project', self.root / 'project')
        self.enterContext(chdir(self.root / 'project'))
        self.journal = Path('.work/verification-maintenance') / ('second.json' if kind == 'reduced' else 'fix.json')

    def draft(self, **source):
        if not source:
            return draft(self.journal)
        write(Path('.work/source.json').resolve(), {'previous': self.journal.as_posix()} | source)
        return draft(Path('.work/source.json'))

    def found(self, plan, text):
        return [row.get('items') for row in plan['draft']['review'] if text in row['reason']]

    def test_the_adopted_end_state_is_handed_on_but_no_permission_pass_or_review(self):
        self.use('reduced')
        plan = self.draft()
        self.assertEqual(plan['coverage']['floor']['tests'], [LIMIT])  # As adopted, not as first planned.
        self.assertEqual((plan['required'], plan['protected'], plan['scope']),
                         (HANDED['required'], [LIMIT], 'checkout'))
        self.assertEqual(plan['draft']['reports']['unit']['cases'], {'passed': 1})
        self.assertNotIn('permissions', plan)
        self.assertEqual(self.found(plan, '이어받지 않음'), [{'permissions': HANDED['permissions']}])
        self.assertEqual(plan['draft']['review'][0]['items'], {'permissions': HANDED['permissions']})
        # The commit changed checks.py since the revision of that run, but not its content since the run.
        self.assertEqual(plan['draft']['changes'], {'paths': [], 'suites': [], 'fallback': None})
        self.assertFalse(self.found(plan, '직접 대조는 이전 입력'))
        del plan['draft']
        validate_plan(plan)
        self.assertNotIn('10 minus 12', json.dumps(plan))

    def test_a_change_selects_callers_and_falls_back_to_every_suite_when_its_impact_is_unknown(self):
        self.use('reduced')
        with open('price.py', 'a', encoding='utf-8') as file:
            file.write('# rounding\n')
        changes = self.draft(impact={'checks.py': ['docs'], 'price.py': ['unit']})['draft']['changes']
        # checks.py is listed because the older commit lacks it; it widens the selection rather than being dropped.
        self.assertEqual((changes['paths'], changes['suites']), (['checks.py', 'price.py'], ['unit', 'web', 'docs']))
        plan = self.draft(impact={'checks.py': ['unit'], 'price.py': ['unit']})
        # The condition `shown` is observed by unit and web together.
        self.assertEqual((plan['draft']['changes']['suites'], plan['draft']['changes']['fallback']), (['unit', 'web'], None))
        self.assertEqual(len(self.found(plan, '직접 대조는 이전 입력')), 1)

        Path('tax.py').write_text('RATE = 1\n', encoding='utf-8')
        plan = self.draft(impact={'checks.py': ['unit'], 'price.py': ['unit']})
        self.assertEqual(plan['draft']['changes']['suites'], ['unit', 'web', 'docs'])
        self.assertEqual(self.found(plan, '영향 범위를 선언하지 않은'), [['tax.py']])
        with mock.patch('previous._git', side_effect=ValueError('unknown revision')):
            changes = self.draft(impact={'price.py': ['unit']})['draft']['changes']
        self.assertEqual((changes['paths'], changes['suites']), ([], ['unit', 'web', 'docs']))
        self.assertTrue(changes['fallback'])

    def test_a_plan_moved_to_another_machine_keeps_duties_and_asks_for_conditions_again(self):
        self.use('reduced')
        with mock.patch('previous.environment', return_value=['other']):
            plan = self.draft()
        self.assertIsNone(plan['conditions'])
        self.assertEqual(plan['protected'], [LIMIT])
        self.assertEqual(plan['draft']['changes']['suites'], ['unit', 'web', 'docs'])

    def test_edited_or_incomplete_evidence_is_never_a_starting_point(self):
        self.use('reduced')
        original = read(self.journal)
        archive = next(Path('.work/verification-maintenance/history').glob('*/second.json'))
        raw = Path('.work/reports/verification-maintenance/second', original['finals'][-1]['runs'][0]['path'], 'result')

        def journal(change):
            state = copy.deepcopy(original)
            change(state)
            write(self.journal.resolve(), state)

        for name, change in {
            # Without the adopted result, the mapping falls back to the one planned before the reduction.
            'condition': lambda s: s['changes'][-1]['result']['coverage'].pop('floor'), 'guard': lambda s: s['plan'].update(protected=[]),
            'gate': lambda s: s['plan'].update(required={}), 'seal': lambda s: s['summary'].update(attestations={}),
            'open': lambda s: s.update(complete=False), 'format': lambda s: s.update(version=2),
            'impact': lambda s: s['plan']['impact'].update({'checks.py': ['unit']}),
            'detector': lambda s: s['plan'].update(verification=['other/']),
            'result': lambda s: s['finals'][-1]['runs'][0]['cases'].update(extra='passed')}.items():
            journal(change)
            with self.subTest(name), self.assertRaises(ValueError):
                self.draft()
        write(self.journal.resolve(), original)
        for path in (raw, archive):
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                kept = path.read_bytes()
                try:
                    path.write_bytes(kept.replace(b'limit', b'other'))
                    self.draft()
                finally:
                    path.write_bytes(kept)
        self.assertTrue(self.draft()['coverage'])

    def test_an_older_sealed_format_hands_on_its_plan_and_says_what_it_did_not_seal(self):
        self.use('reduced')
        state = read(self.journal)
        state['version'] = 3
        for field in ('required', 'regression_guards'):
            state['summary'].pop(field, None)
        sealed = {'version': 3, 'id': state['id'], 'scope': state['plan']['scope'], 'complete': True,
                  'summary': state['summary']}
        archive = next(Path('.work/verification-maintenance/history').glob('*/second.json')).resolve()
        write(archive, sealed | {'digest': digest(sealed)})
        write(self.journal.resolve(), state)
        archive.parent.with_suffix('.json').unlink()
        plan = self.draft()
        self.assertEqual(plan['required'], HANDED['required'])
        self.assertEqual(len(self.found(plan, '봉인하지 않은 이전 형식')), 1)

    def test_what_later_runs_found_is_shown_and_a_newer_completed_run_replaces_this_one(self):
        self.use('reduced')
        plan = self.draft()
        del plan['draft']
        kept = Path('checks.py').read_text(encoding='utf-8')
        with chdir(self.root):
            cli('later', 'start', plan)
            Path('project/checks.py').write_text(kept, encoding='utf-8')
            cli('later', 'notes', {
                'defects': [{'id': 'D-9', 'test': LIMIT, 'status': 'open', 'repro': 'charge(1, 3)'}],
                'candidates': [{'id': 'web', 'kind': 'cost', 'fingerprint': 'v1', 'status': 'defer', 'reason': 'shared port'}]})
            cli('later', 'close', 'handoff', expected=1)
        with self.assertRaises(ValueError):  # Closed without completing.
            draft(self.journal.with_name('later.json'))
        found = self.draft()
        self.assertEqual(self.found(found, '해결되지 않은 결함'), [{'D-9': f'open · {LIMIT} · charge(1, 3)'}])
        self.assertEqual(self.found(found, '보류한 후보')[0]['web'], 'shared port')
        with chdir(self.root):
            complete('newest', plan)
        with self.assertRaisesRegex(ValueError, 'newest'):
            self.draft()

    def test_a_report_counts_only_when_it_is_newer_than_the_run_and_its_inputs(self):
        self.use('reduced')
        report = Path('.work/new.xml')
        report.write_text('<testsuite tests="1"><testcase classname="Cart" name="total"/></testsuite>', encoding='utf-8')
        finished = os.stat(self.journal).st_mtime
        fresh = {'unit': {'report': str(report)}}
        os.utime(report, (finished + 60, finished + 60))
        plan = self.draft(suites=fresh)
        issues, = self.found(plan, '최종 실행과 검사 집합')
        self.assertEqual(len(issues), 2)  # One check disappeared and one is new.
        self.assertEqual(plan['coverage']['floor']['tests'], [LIMIT])
        self.assertIn(['unit::Cart.total'], self.found(plan, '어떤 조건에도 연결하지 않은'))

        with open('price.py', 'a', encoding='utf-8') as file:
            file.write('# later\n')
        os.utime('price.py', (finished + 120, finished + 120))
        self.assertEqual(self.found(self.draft(suites=fresh), '보고서를 만든 뒤에'), [['price.py']])

        os.utime(report, (finished - 3600, finished - 3600))
        plan = self.draft(suites=fresh)
        self.assertEqual(self.found(plan, '먼저 만든 보고서'), [[str(report)]])
        self.assertEqual(plan['draft']['reports']['unit']['run'], 'second')
        with self.assertRaises(ValueError):
            self.draft(suites={'unit': {'report': str(report), 'layer': 'e2e'}})

    def test_a_repaired_defect_stays_guarded_with_its_exact_counterexample(self):
        self.use('repaired')
        plan = self.draft()
        self.assertEqual((plan['protected'], plan['coverage']['floor']['regressions']), ([LIMIT], [LIMIT]))
        replay, = plan['draft']['replays']
        self.assertEqual((replay['test'], replay['input_state'], replay['violation']), (LIMIT, 'same', 'overdrawn'))
        Path('cart.json').write_text('[10, 9]', encoding='utf-8')
        plan = self.draft()
        self.assertEqual(plan['draft']['replays'][0]['input_state'], 'changed')
        self.assertEqual(len(self.found(plan, '반례 입력이')), 1)
        Path('cart.json').unlink()
        self.assertEqual(self.draft()['draft']['replays'][0]['input_state'], 'missing')

    def test_renaming_or_merging_scopes_names_the_predecessors_and_waits_for_approval(self):
        self.use('reduced')
        plan = self.draft(scope='cart')
        self.assertEqual((plan['scope_sources'], plan['scope_approval']), (['checkout'], None))
        del plan['draft']
        with self.assertRaises(ValueError):
            validate_plan(copy.deepcopy(plan))

        other = self.draft()
        del other['draft']
        other.update(scope='receipts', scope_approval='decision 9: printing is separate', coverage={'printed': {**HANDED['coverage']['docs'], 'observe': 'printed total'}},
                     protected=['docs::Cart.limit'])
        with chdir(self.root):
            complete('receipts', other)
        journals = [self.journal.as_posix(), self.journal.with_name('receipts.json').as_posix()]
        plan = self.draft(previous=journals)
        self.assertEqual((plan['scope'], sorted(plan['scope_sources'])), (None, ['checkout', 'receipts']))
        self.assertEqual(plan['coverage'].keys(), {'floor', 'shown', 'docs', 'printed'})
        self.assertEqual(plan['protected'], ['docs::Cart.limit', LIMIT])
        with self.assertRaises(ValueError):
            self.draft(previous=[journals[0], journals[0]])

        completed = planning.Completed

        def clashing(path, root):
            run = completed(path, root)
            if run.scope == 'receipts':
                run.plan['coverage']['docs'] = {**HANDED['coverage']['docs'], 'observe': 'another promise'}
            return run

        with mock.patch.object(planning, 'Completed', clashing), self.assertRaisesRegex(ValueError, 'docs'):
            self.draft(previous=journals)


if __name__ == '__main__':
    unittest.main()
