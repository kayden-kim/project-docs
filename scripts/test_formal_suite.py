# /// script
# requires-python = ">=3.11"
# ///
"""Run formal_python.py --suite as a real process: one interpreter, separate verdicts, one accounted check."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
from formal_contract import catalog, pass_problem, validate_counts, validate_workload


ADAPTER = Path(__file__).resolve().parent / 'formal_python.py'
HEADER = '''import json, os, sys, unittest
from pathlib import Path


def report(**stats):
    Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps(stats), encoding='utf-8')
'''
PASSING = '''
class Good(unittest.TestCase):
    def test_once(self):
        report(cases=1)
'''
FAILING = '''
class Broken(unittest.TestCase):
    def test_violation(self):
        self.assertEqual(1, 2)
'''


class SuiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / '.work').mkdir()
        (self.root / 'tests').mkdir()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return name

    def module(self, name, body):
        return self.put(f'tests/{name}.py', HEADER + body)

    def run_adapter(self, *args, scope='properties', **extra):
        out = {key: self.root / '.work' / f'{key}.json' for key in ('reads', 'result', 'workload')}
        for path in out.values():
            path.unlink(missing_ok=True)
        env = {key: value for key, value in os.environ.items() if not key.startswith('FORMAL_')}
        env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', FORMAL_CHECK_ID='suite', FORMAL_SCOPE=scope,
                   FORMAL_READS=str(out['reads']), FORMAL_RESULT=str(out['result']),
                   FORMAL_WORKLOAD=str(out['workload']), **extra)
        proc = subprocess.run([sys.executable, str(ADAPTER), *args], cwd=self.root, env=env,
                              capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertTrue(out['result'].is_file(), proc.stderr)
        result, workload, reads = (json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None
                                   for path in (out['result'], out['workload'], out['reads']))
        self.assertEqual(proc.returncode, {'passed': 0, 'failed': 1, 'not_run': 2}[result['status']], proc.stderr)
        validate_counts(result, 'suite')
        if workload is not None:
            validate_workload(workload, 'suite')
        return result, workload, reads

    def test_one_process_keeps_identity_accounting_arguments_and_observed_inputs(self):
        self.put('tests/helper.py', 'import os\nseen = []\n')
        self.put('data.txt', '3')
        first = self.module('test_a', '''
import helper

assert sys.argv == ['tests/test_a.py', '--extended', '-v'], sys.argv


class Rule(unittest.TestCase):
    def test_once(self):
        helper.seen.append(os.getpid())
        sys.argv.append('leaked')


def tearDownModule():
    report(cases=int(Path('data.txt').read_text()), rejected=1, setup_ns=8, judge_ns=3,
           class_hits={'retry': 1}, max_sequence=5)
''')
        second = self.module('test_b', '''
import helper

assert sys.argv == ['tests/test_b.py', '--extended', '-v'], sys.argv


class Rule(unittest.TestCase):
    def test_once(self):
        self.assertEqual(helper.seen, [os.getpid()])

    def test_twice(self):
        pass

    @classmethod
    def tearDownClass(cls):
        report(cases=6, rejected=0, setup_ns=5, judge_ns=7, class_hits={'retry': 2, 'lost': 0}, max_sequence=2,
               test_cases={'Rule.test_once': 2, 'Rule.test_twice': 4})
''')
        result, workload, reads = self.run_adapter('--suite', first, second, '--', '--extended', '-v')
        ids = ['tests/test_a.py::Rule.test_once', 'tests/test_b.py::Rule.test_once',
               'tests/test_b.py::Rule.test_twice']
        self.assertEqual(result, dict(check='suite', status='passed', collected=3, executed=3, skipped=0,
                                      test_ids=ids, tool_observations={'python_version': sys.version.split()[0]}))
        self.assertEqual(workload, dict(cases=9, rejected=1, setup_ns=13, judge_ns=10,
                                        class_hits={'retry': 3, 'lost': 0}, max_sequence=5,
                                        test_cases=dict(zip(ids, (3, 2, 4)))))
        contract = {'policy': {'kind': 'generated', 'test_ids': ids, 'required_classes': {'retry': 3}}}
        self.assertEqual(pass_problem(result, workload, contract), '')
        self.assertEqual(reads, {'files': ['data.txt', 'tests/helper.py', first, second], 'complete': True})

        reused, _, reads = self.run_adapter('--no-reuse', '--suite', first, second, '--', '--extended', '-v')
        self.assertEqual((reused['status'], reads['complete']), ('passed', False))

    def test_fixed_durations_cover_each_method_of_every_module_in_nanoseconds(self):
        slow = self.module('test_a', '''
import time

class Rule(unittest.TestCase):
    def setUp(self):
        time.sleep(0.03)

    def test_once(self):
        pass
''')
        quick = self.module('test_b', PASSING.replace('report(cases=1)', 'pass'))
        timing = dict(FORMAL_FIXED_TIMING='1', FORMAL_COLLECT_IDS='1')
        ids = [f'{slow}::Rule.test_once', f'{quick}::Good.test_once']
        for args, expected in (((slow,), ['Rule.test_once']), (('--suite', slow, quick), ids)):
            with self.subTest(args=args):
                result, _, _ = self.run_adapter(*args, **timing)
                self.assertEqual((result['status'], list(result['test_ns'])), ('passed', expected), result)
                slowest = result['test_ns'][expected[0]]
                self.assertIs(type(slowest), int)
                # setUp is part of the method's time; a wrong unit would be off by orders of magnitude.
                self.assertTrue(20_000_000 <= slowest < 10_000_000_000, result)
        # Repeated names passed before a fixed check started collecting IDs, and still do.
        result, _, _ = self.run_adapter(self.module('test_alias', PASSING.replace('report(cases=1)', 'pass')
                                                    + '\nAlias = Good\n'), **timing)
        self.assertEqual((result['status'], result['collected']), ('passed', 2), result)
        self.assertFalse({'test_ids', 'test_ns'} & result.keys(), result)

    def test_only_an_unambiguous_assertion_can_identify_a_counterexample(self):
        bad = self.module('test_bad', FAILING)
        good = self.module('test_good', PASSING.replace('report(cases=1)', 'pass'))
        other = self.module('test_other', FAILING.replace('1, 2', '3, 4'))
        for args in [(bad,), ('--suite', bad, good)]:
            result, _, _ = self.run_adapter(*args)
            self.assertEqual(result['replay'], 'test_bad.py::Broken.test_violation\nAssertionError: 1 != 2')
        result, _, _ = self.run_adapter('--suite', bad, other)
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('replay', result)

    def test_a_module_that_did_not_run_cannot_pass_and_cannot_hide_a_violation(self):
        good = self.module('test_good', PASSING)
        violation = self.module('test_violation', FAILING)
        broken = {
            'empty': '',
            'skip': PASSING.replace('    def', '    @unittest.skip("later")\n    def'),
            'expected_failure': FAILING.replace('    def', '    @unittest.expectedFailure\n    def'),
            'import_error': 'import absent_formal_dependency\n',
            'module_skip': 'raise unittest.SkipTest("unavailable")\n',
            'exit': 'sys.exit(0)\n',
            'setup_assertion': PASSING + '\ndef setUpModule():\n    assert False\n',
            'duplicate': PASSING + '\nAlias = Good\n',
        }
        for name, body in broken.items():
            other = self.module(f'test_{name}', body)
            for first, status in ((good, 'not_run'), (violation, 'failed')):
                with self.subTest(name=name, status=status):
                    result, _, _ = self.run_adapter('--suite', first, other)
                    self.assertEqual(result['status'], status, result)
                    self.assertIn(other, result['reason'])
        result, _, _ = self.run_adapter('--suite', good, violation)
        self.assertEqual((result['status'], result['executed']), ('failed', 2))

    def test_folder_selection_runs_every_test_module_and_cannot_silently_shrink(self):
        for name in ('test_b', 'test_a'):
            self.put(f'tests/sel/{name}.py', HEADER + PASSING)
        # Neither a helper nor a nested module is selected.
        self.put('tests/sel/helper_test.py', 'raise RuntimeError')
        self.put('tests/sel/nested/test_c.py', 'raise RuntimeError')
        counts = ('--modules', '2', '--tests', '2')
        result, workload, reads = self.run_adapter('--suite', 'tests/sel', *counts)
        ids = [f'tests/sel/{name}.py::Good.test_once' for name in ('test_a', 'test_b')]
        self.assertEqual((result['status'], result['test_ids'], workload['cases']), ('passed', ids, 2), result)
        self.assertTrue(reads['complete'])
        for modules, tests in (('3', '2'), ('1', '2'), ('2', '3')):
            with self.subTest(modules=modules, tests=tests):
                result, workload, _ = self.run_adapter('--suite', 'tests/sel', '--modules', modules, '--tests', tests)
                self.assertEqual((result['status'], workload), ('not_run', None), result)
        self.put('tests/sel/test_b.py', HEADER + FAILING)
        result, _, _ = self.run_adapter('--suite', 'tests/sel', '--modules', '3', '--tests', '3')
        self.assertEqual(result['status'], 'failed', result)

        (self.root / 'tests/empty').mkdir()
        for args in (('tests/sel',), ('tests/sel', '--modules', '2'), ('tests/sel', '--tests', '2', '--modules', '2'),
                     ('tests/sel', '--modules', '0', '--tests', '2'), ('tests/sel', 'tests/sel/test_a.py', *counts),
                     ('tests/absent', *counts), ('tests/empty', *counts), ('.', *counts)):
            with self.subTest(args=args):
                result, _, _ = self.run_adapter('--suite', *args)
                self.assertEqual((result['status'], result['collected']), ('not_run', 0), result)

    def test_build_and_wait_times_are_reported_only_when_every_module_measured_them(self):
        body = PASSING.replace('cases=1', 'cases=1, setup_ns=1, judge_ns=2, build_ns=%s, wait_ns=%s')
        first = self.module('test_a', body % (5, 7))
        second = self.module('test_b', body % (11, 13))
        _, workload, _ = self.run_adapter('--suite', first, second)
        self.assertEqual((workload['build_ns'], workload['wait_ns']), (16, 20))

        partial = PASSING.replace('cases=1', 'cases=1, setup_ns=1, judge_ns=2, build_ns=%s')
        third = self.module('test_c', partial % 3)
        result, workload, _ = self.run_adapter('--suite', first, third)
        self.assertEqual((result['status'], workload['build_ns'], workload['setup_ns']), ('passed', 8, 2), result)
        self.assertNotIn('wait_ns', workload)
        # A value that will not be summed is still validated.
        result, workload, _ = self.run_adapter('--suite', self.module('test_d', partial % -1), first)
        self.assertEqual((result['status'], workload), ('not_run', None), result)

    def test_incomplete_or_unsupported_statistics_are_never_merged(self):
        good = self.module('test_good', PASSING)
        two = '''
class Two(unittest.TestCase):
    def test_a(self):
        report(%s)

    def test_b(self):
        pass
'''
        one = PASSING.replace('cases=1', '%s')
        broken = {
            'silent': PASSING.replace('report(cases=1)', 'pass'),
            'no_per_test': two % 'cases=2',
            'zero_test': two % "cases=2, test_cases={'Two.test_a': 2, 'Two.test_b': 0}",
            'foreign_name': two % "cases=2, test_cases={'Two.test_a': 1, 'Other.test_b': 1}",
            'zero': one % 'cases=0',
            'replay': one % "cases=1, replay='seed=1'",
            'model_field': one % 'states=1',
            'limit': one % 'cases=1, sequence_limit=8',
            'invalid': one % 'cases=True',
            'null_counts': one % 'cases=1, test_cases=None',
            'mixed_measurement': one % 'cases=1, setup_ns=1, judge_ns=3',
            'partial_timing': one % 'cases=1, setup_ns=1',
        }
        for name, body in broken.items():
            other = self.module(f'test_{name}', body)
            with self.subTest(name=name):
                result, workload, _ = self.run_adapter('--suite', good, other)
                self.assertEqual((result['status'], workload), ('not_run', None), result)

        other = self.module('test_late', FAILING + "\ndef tearDownModule():\n    report(cases=1, replay='seed=1')\n")
        result, workload, _ = self.run_adapter('--suite', good, other)
        self.assertEqual((result['status'], workload), ('failed', None), result)

    def test_opposite_count_errors_cannot_cancel_between_modules(self):
        # Both aggregate totals are three. Neither module accounts for its own cases.
        modules = [self.module(f'test_{name}', PASSING.replace(
            'cases=1', f"cases={cases}, test_cases={{'Good.test_once': {reported}}}"))
            for name, cases, reported in [('under', 2, 1), ('over', 1, 2)]]
        result, workload, _ = self.run_adapter('--suite', *modules)
        self.assertEqual((result['status'], workload), ('not_run', None))
        for path in modules:
            self.assertIn(path, result['reason'])

    def test_per_test_classes_stay_with_their_module_and_test(self):
        body = PASSING.replace('cases=1', "cases=3, class_hits={'retry': %d}, test_class_hits={'Good.test_once': %s}")
        first = self.module('test_a', body % (2, "{'retry': 2}"))
        second = self.module('test_b', body % (0, '{}'))
        result, workload, _ = self.run_adapter('--suite', first, second)
        ids = [f'{name}::Good.test_once' for name in (first, second)]
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(workload['test_class_hits'], {ids[0]: {'retry': 2}, ids[1]: {}})
        policy = {'kind': 'generated', 'test_ids': ids, 'required_classes': {'retry': 2},
                  'required_test_classes': {ids[0]: {'retry': 2}}}
        self.assertEqual(pass_problem(result, workload, {'policy': policy}), '')
        # The aggregate floor is met, but another test's hits cannot satisfy this one.
        for required in ({ids[1]: {'retry': 1}}, {ids[0]: {'retry': 3}}):
            problem = pass_problem(result, workload, {'policy': dict(policy, required_test_classes=required)})
            self.assertIn('test_class_hits', problem)
        self.assertIn('test_class_hits', pass_problem(
            result, {key: value for key, value in workload.items() if key != 'test_class_hits'}, {'policy': policy}))

        for name, broken in {
            'foreign': body.replace("{'Good.test_once': %s}", "{'Other.test_once': %s}") % (1, "{'retry': 1}"),
            'not_a_map': body.replace("{'Good.test_once': %s}", '%s') % (1, 'None'),
            'total': body % (2, "{'retry': 1}"),
            'absent': PASSING.replace('cases=1', "cases=3, class_hits={'retry': 1}"),
        }.items():
            other = self.module(f'test_{name}', broken)
            with self.subTest(name=name):
                result, workload, _ = self.run_adapter('--suite', first, other)
                self.assertEqual((result['status'], workload), ('not_run', None), result)

    def test_per_test_classes_are_validated_in_statistics_and_policy(self):
        stats = {'cases': 3, 'test_cases': {'a': 2, 'b': 1}, 'class_hits': {'retry': 2, 'lost': 1},
                 'test_class_hits': {'a': {'retry': 2, 'lost': 1}, 'b': {}}}
        validate_workload(stats, 'check')  # Classes may overlap within one test.
        for broken in ({'a': {'retry': 2, 'lost': 1}}, {'a': {'retry': 2}, 'b': {}, 'c': {'lost': 1}},
                       {'a': {'retry': 2}, 'b': {'lost': 2}}, {'a': {'retry': True, 'lost': 1}, 'b': {'retry': 1}},
                       {'a': {'retry': 3, 'lost': 1}, 'b': {'retry': -1}}, {'a': {'retry': 2}, 'b': {}},
                       {'a': {'retry': 2, 'lost': 1}, 'b': []}):
            with self.subTest(broken=broken), self.assertRaisesRegex(ValueError, 'test_class_hits'):
                validate_workload(dict(stats, test_class_hits=broken), 'check')
        for missing in ('test_cases', 'class_hits'):
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, 'test_class_hits'):
                validate_workload({key: value for key, value in stats.items() if key != missing}, 'check')

        rule = {'id': 'limit', 'description': 'limit', 'source': 'spec', 'scenarios': [], 'basis': 'contract',
                'coverage': 'not_applicable', 'note': 'implementation only',
                'properties': {'coverage': 'direct', 'checks': ['native']}}

        def load(**policy):
            catalog({'revision': 'v1', 'rules': [rule], 'check_policy': {'native': policy}})

        load(kind='generated', test_ids=['a', 'b'], required_test_classes={'a': {'retry': 1}})
        for required in ({}, [], {'c': {'retry': 1}}, {'a': {}}, {'a': {'retry': 0}}, {'a': {'retry': True}}):
            with self.subTest(required=required), self.assertRaisesRegex(ValueError, 'required_test_classes'):
                load(kind='generated', test_ids=['a', 'b'], required_test_classes=required)
        for policy in ({'kind': 'test', 'test_ids': ['a']}, {'kind': 'generated'}):
            with self.subTest(policy=policy), self.assertRaisesRegex(ValueError, 'required_test_classes'):
                load(**policy, required_test_classes={'a': {'retry': 1}})

    def test_rejects_suites_it_cannot_judge_separately(self):
        first = self.module('test_a', PASSING)
        second = self.module('test_b', PASSING)
        elsewhere = self.put('other/test_c.py', HEADER + PASSING)
        for args in (('--suite',), ('--suite', first), ('--suite', first, f'./{first}'), ('--suite', first, elsewhere),
                     ('--suite', first, '--', second)):
            with self.subTest(args=args):
                result, _, _ = self.run_adapter(*args)
                self.assertEqual((result['status'], result['collected']), ('not_run', 0), result)
        result, _, _ = self.run_adapter('--suite', first, second, scope='formal')
        self.assertEqual((result['status'], result['collected']), ('not_run', 0), result)


if __name__ == '__main__':
    unittest.main()
