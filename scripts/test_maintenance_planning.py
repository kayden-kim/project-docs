# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check that a drafted plan copies reviewed links and limits, and leaves everything else open."""

from contextlib import chdir
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.agents/skills/verification-maintenance/scripts'))
from evidence import validate_plan
from formal_coverage import report as summarize
from planning import draft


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


if __name__ == '__main__':
    unittest.main()
