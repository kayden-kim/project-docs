# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Collect real command receipts and decide whether each one completes its required step."""

import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from evidence import collect, verify_raw
from gates import expand_required, gate_issue, validate_required


# Writes what job.json asks for, as a test runner or the project's completion command would.
RUNNER = '''import datetime, hashlib, json, pathlib, sys
at = datetime.datetime.now(datetime.timezone.utc).isoformat()
job = json.loads(pathlib.Path('job.json').read_text(encoding='utf-8'))
if 'junit' in job:
    pathlib.Path(sys.argv[1]).write_text(job['junit'], encoding='utf-8')
folder = pathlib.Path('.work/reports/formal')
folder.mkdir(parents=True, exist_ok=True)
reports = {}
for name, data in job.get('reports', {}).items():
    raw = json.dumps(data).encode()
    (folder / (name + '.json')).write_bytes(raw)
    reports[name] = hashlib.sha256(raw).hexdigest()
if 'completion' in job:
    batch = next(iter(job['reports'].values()))
    summary = {'revision': batch['revision'], 'inventory_hash': batch['inventory_hash'],
               'results': batch['results'], 'properties': {'results': batch['properties']}}
    raw = json.dumps(summary | job.get('aggregate', {})).encode()
    if not job.get('leave_previous_summary'):
        path = folder.parent / 'formal-coverage/summary.json'
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
    done = {'at': at, 'attempt': 'attempt-1', 'summary_hash': hashlib.sha256(raw).hexdigest(),
            'reports': reports, **job['completion']}
    (folder / 'completion.json').write_text(json.dumps(done), encoding='utf-8')
sys.exit(job.get('code', 0))
'''
COMMAND = [sys.executable, '-B', 'run.py', '{result}']
LINT = {'kind': 'command', 'command': ['just', 'lint']}
TESTS = {'kind': 'tests', 'format': 'junit', 'command': COMMAND, 'tests': ['Cart.limit']}
PROPERTIES = {'kind': 'properties', 'command': COMMAND, 'tests': ['cart/limit'], 'completion': True,
              'result': '.work/reports/formal/properties.json'}
FORMAL = PROPERTIES | {'kind': 'formal', 'result': '.work/reports/formal/formal.json'}


def plan(**required):
    return {'suites': {'unit': {}}, 'required': required}


def junit(**cases):
    rows = ''.join(f'<testcase classname="Cart" name="{name}">{child}</testcase>' for name, child in cases.items())
    return f'<testsuite name="cart">{rows}</testsuite>'


def receipt(kind, *, status='passed', origin='executed', inventory=None):
    """One check in the batch shape of scripts/formal.py."""
    ran = int(status != 'not_run')
    check = {'status': status, 'collected': 1, 'executed': ran, 'skipped': 0,
             'run': {'id': 'run-1', 'scope': kind, 'origin': origin, 'observed': True, 'revision': 'v1',
                     'workload': {'cases': 3}}}
    data = {'revision': 'v1', 'inventory_hash': inventory, 'results': {}, 'properties': {},
            'metrics': {'executed': int(origin == 'executed'), 'reused': int(origin == 'reused'), 'excluded': 0}}
    data['results' if kind == 'formal' else 'properties'] = {'cart/limit': check}
    if kind == 'properties':
        data['selection'] = {'mode': 'all', 'groups': ['properties']}
    return data


class GateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root, self.folder = base / 'project', base / 'records'
        self.root.mkdir()
        (self.folder / 'raw').mkdir(parents=True)
        (self.root / 'run.py').write_text(RUNNER, encoding='utf-8')
        self.completion = self.root / '.work/reports/formal/completion.json'

    def issue(self, spec, *others, **job):
        """Run one step of a plan. `others` are steps of the same plan that this test does not run."""
        required = plan(step=spec, **{f'other-{index}': other for index, other in enumerate(others)})
        validate_required(required)
        name, spec = expand_required(required)[0]
        (self.root / 'job.json').write_text(json.dumps(job), encoding='utf-8')
        state = {'deadline': time.time() + 30, 'reserve': 0, 'sequence': 0}
        self.record = collect(self.folder, state, self.root, name, spec, 'required')
        return gate_issue(spec, self.record)

    def test_exit_code_decides_only_a_plain_command(self):
        command = {'kind': 'command', 'command': COMMAND}
        self.assertIsNone(self.issue(command))
        self.assertIn('3', self.issue(command, code=3))
        self.assertIsNotNone(self.issue(command | {'command': ['no-such-program-for-this-test']}))
        # The same successful exit without a report proves no test.
        self.assertIsNotNone(self.issue(TESTS))

    def test_mandatory_cases_need_a_pass_from_this_run(self):
        self.assertIsNone(self.issue(TESTS, junit=junit(limit='', windows_only='<skipped/>')))
        for cases in ({'other': ''}, {'limit': '<skipped/>', 'other': ''}):
            with self.subTest(cases=cases):
                self.assertIn('Cart.limit', self.issue(TESTS, junit=junit(**cases)))
        for child in ('<failure/>', '<flakyFailure/>'):
            with self.subTest(child=child):
                self.assertIn('Cart.other', self.issue(TESTS, junit=junit(limit='', other=child)))
        self.assertIsNotNone(self.issue(TESTS, junit=junit(limit=''), code=1))

    def test_expected_failure_and_cached_pass_are_not_direct_passes(self):
        row = {'interruption': None, 'code': 0, 'reused': False, 'cases': {'Cart.limit': 'passed'}}
        self.assertIsNone(gate_issue(TESTS, row))
        known = {'Cart.limit': 'passed', 'Cart.known': 'expected_failure'}
        self.assertIsNone(gate_issue(TESTS, row | {'cases': known}))
        self.assertIn('Cart.limit', gate_issue(TESTS, row | {'cases': {'Cart.limit': 'expected_failure'}}))
        self.assertIsNotNone(gate_issue(TESTS, row | {'reused': True}))

    def test_completion_must_belong_to_this_run_and_this_receipt(self):
        reports = {'properties': receipt('properties', inventory='abc')}
        self.assertIsNotNone(self.issue(PROPERTIES, reports=reports))  # The runner passed without a decision.
        self.assertIsNone(self.issue(PROPERTIES, reports=reports, completion={}))
        # The decision of the previous command is still on disk, with the hash of an identical receipt.
        self.assertTrue(self.completion.is_file())
        self.assertIsNotNone(self.issue(PROPERTIES, reports=reports))
        for changed in ({'reports': {'properties': '0' * 64}}, {'reports': {}}, {'at': 'yesterday'}, {'reports': []}):
            with self.subTest(changed=changed):
                self.assertIsNotNone(self.issue(PROPERTIES, reports=reports, completion=changed))

    def test_aggregate_must_be_fresh_match_the_receipt_and_survive_rechecking(self):
        reports = {'properties': receipt('properties', inventory='abc')}
        self.assertIsNone(self.issue(PROPERTIES, reports=reports, completion={}))
        verify_raw(self.folder, self.record)
        (self.folder / self.record['path'] / 'summary.json').write_text('{}')
        with self.assertRaises(ValueError):
            verify_raw(self.folder, self.record)
        self.assertIsNotNone(self.issue(PROPERTIES, reports=reports, completion={}, leave_previous_summary=True))
        self.assertIsNotNone(self.issue(PROPERTIES, reports=reports, completion={'summary_hash': '0' * 64}))
        for change in ({'revision': 'v2'}, {'inventory_hash': 'other'}, {'properties': {'results': {'other': {}}}}):
            with self.subTest(change=change):
                self.assertIsNotNone(self.issue(PROPERTIES, reports=reports, completion={}, aggregate=change))

    def test_adopted_inventory_cannot_be_completed_without_its_decision(self):
        partial = PROPERTIES | {'completion': False}
        adopted = {'properties': receipt('properties', inventory='abc')}
        self.assertIsNone(self.issue(partial, reports={'properties': receipt('properties')}))
        self.assertIn('completion', self.issue(partial, reports=adopted))
        decision = {'kind': 'group', 'steps': {'decision': PROPERTIES | {'command': ['just', 'formal-verify']}}}
        self.assertIn('completion', self.issue(partial, decision, reports=adopted))

    def test_reused_design_counts_only_through_the_completion_decision(self):
        reports = {'formal': receipt('formal', origin='reused')}
        self.assertIsNotNone(self.issue(FORMAL | {'completion': False}, reports=reports))
        self.assertIsNone(self.issue(FORMAL, reports=reports, completion={}))
        # A product check is never taken from an earlier run, whatever the decision says.
        reports = {'properties': receipt('properties', origin='reused')}
        self.assertIsNotNone(self.issue(PROPERTIES, reports=reports, completion={}))

    def test_runner_receipt_needs_every_mandatory_check(self):
        reports = {'formal': receipt('formal')}
        self.assertIn('cart/retry', self.issue(FORMAL | {'tests': ['cart/limit', 'cart/retry']},
                                               reports=reports, completion={}))
        self.assertIsNotNone(self.issue(FORMAL, reports={'formal': receipt('formal', status='not_run')}, completion={}))


class PlanTest(unittest.TestCase):
    def test_groups_expand_once_in_declared_order(self):
        build = {'kind': 'command', 'command': ['just', 'build']}
        required = plan(release={'kind': 'group', 'steps': {
            'rules': PROPERTIES, 'static': {'kind': 'group', 'steps': {'lint': LINT, 'build': build}}}}, api=TESTS | {
                'command': ['pytest', '--junitxml={result}']})
        validate_required(required)
        steps = expand_required(required)
        self.assertEqual([name for name, _ in steps], ['rules', 'lint', 'build', 'api'])
        self.assertEqual(steps[0][1]['format'], 'properties')
        self.assertNotIn('format', steps[1][1])
        validate_required(plan())
        self.assertEqual(expand_required(plan()), [])

    def test_ambiguous_or_unprovable_steps_are_rejected(self):
        group = {'kind': 'group', 'steps': {'lint': LINT}}
        for name, required in {
            'legacy array': {'lint': ['just', 'lint']},
            'no kind': {'lint': {'command': ['just', 'lint']}},
            'unknown kind': {'lint': LINT | {'kind': 'shell'}},
            'shell string': {'lint': LINT | {'command': 'just lint'}},
            'tests on a plain command': {'lint': LINT | {'tests': ['Cart.limit']}},
            'no mandatory tests': {'api': TESTS | {'tests': []}},
            'repeated test': {'api': TESTS | {'tests': ['Cart.limit', 'Cart.limit']}},
            'runner format as tests': {'api': TESTS | {'format': 'formal'}},
            'outside result': {'api': TESTS | {'result': '../result.xml'}},
            'undeclared completion': {'rules': {k: v for k, v in PROPERTIES.items() if k != 'completion'}},
            'completion text': {'rules': PROPERTIES | {'completion': 'yes'}},
            'empty group': {'all': {'kind': 'group', 'steps': {}}},
            'unsafe name': {'Lint/all': LINT},
            'suite name': {'unit': LINT},
            'same name in a group': {'lint': LINT | {'command': ['ruff']}, 'all': group},
            'same command in a group': {'style': LINT, 'all': group},
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                validate_required(plan(**required))
        with self.assertRaises(ValueError):
            validate_required({'suites': {}, 'required': [LINT]})


if __name__ == '__main__':
    unittest.main()
