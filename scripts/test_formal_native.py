# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Run the result adapters against real unittest, Rust and Node suites and JUnit edge cases."""

import importlib.util
from itertools import permutations
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from formal_contract import add_generated_workload, validate_workload, workload_volume


ADAPTER = Path(__file__).resolve().with_name('formal_native.py')
PYTHON_ADAPTER = ADAPTER.with_name('formal_python.py')
METERING = ADAPTER.parent.parent / 'tests/native/metering.py'
CODES = {'passed': 0, 'failed': 1, 'not_run': 2}
# The same failure situation in every language: status, collected, executed, skipped.
VERDICTS = {
    'assertion': ('failed', 1, 1, 0),
    'exception': ('not_run', 1, 0, 0),
    'setup': ('not_run', 1, 0, 0),
    'skip': ('not_run', 1, 0, 1),
    'empty': ('not_run', 0, 0, 0),
    'assertion_and_exception': ('failed', 2, 1, 0),
}


class AdapterCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.target = self.root / 'result.json'
        self.stats = self.root / 'workload.json'
        self.trace = self.root / 'reads.json'

    def adapt(self, mode, *argv, **extra):
        env = dict(os.environ, FORMAL_RESULT=str(self.target), FORMAL_CHECK_ID='orders/Limit',
                   FORMAL_COLLECT_IDS='1', FORMAL_WORKLOAD=str(self.stats), FORMAL_READS=str(self.trace))
        env.pop('FORMAL_NATIVE_INPUTS', None)
        env.update(extra)
        proc = subprocess.run([sys.executable, str(ADAPTER), mode, '--', *argv], cwd=self.root, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.log = proc.stdout.decode('utf-8', 'replace')
        result = json.loads(self.target.read_text(encoding='utf-8'))
        self.assertEqual(proc.returncode, CODES[result['status']], self.log)
        self.assertEqual(result['check'], 'orders/Limit')
        self.assertEqual('reason' in result, result['status'] != 'passed', result)
        return result

    def check(self, result, status, collected, executed, skipped):
        self.assertEqual((result['status'], result['collected'], result['executed'], result['skipped']),
                         (status, collected, executed, skipped), f'{result}\n{self.log}')

    def complete(self):
        return json.loads(self.trace.read_bytes())['complete']

    def check_common_verdicts(self, run, sources):
        self.assertEqual(sources.keys(), VERDICTS.keys())
        for name, source in sources.items():
            with self.subTest(name):
                self.check(run(source), *VERDICTS[name])


class PythonTest(AdapterCase):
    def python(self, body, **extra):
        (self.root / 'probe.py').write_text('import unittest\n' + body, encoding='utf-8')
        env = dict(os.environ, FORMAL_RESULT=str(self.target), FORMAL_CHECK_ID='orders/Limit',
                   FORMAL_SCOPE='properties', FORMAL_READS=str(self.trace), **extra)
        proc = subprocess.run([sys.executable, str(PYTHON_ADAPTER), 'probe.py'], cwd=self.root, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.log = proc.stdout.decode('utf-8', 'replace')
        result = json.loads(self.target.read_text(encoding='utf-8'))
        self.assertEqual(proc.returncode, CODES[result['status']], self.log)
        return result

    def suite(self, *methods, base='TestCase'):
        return f'class Probe(unittest.{base}):\n' + ''.join(f'    {method}\n' for method in methods)

    def test_metering_files_each_test_and_stops_counting_after_a_failed_or_aborted_case(self):
        shutil.copy(METERING, self.root / 'metering.py')
        result = self.python('''from metering import Meter
meter = Meter(sequence_limit=4)

class Probe(unittest.TestCase):
    def test_judged(self):
        record = meter.record(self)
        record.start()
        record.reject()
        for steps in (2, 3):
            record.start()
            record.prepared()
            record.judged(True, steps, {'duplicate': steps > 2, 'retry': False})

    def test_violation(self):
        record = meter.record(self)
        record.start()
        record.judged(False, 1, {'duplicate': True, 'retry': True})
        for _ in range(3):  # Shrinking and replay.
            record.start()
            record.judged(True, 4, {'duplicate': True, 'retry': True})
        record.start()
        record.reject()
        self.fail('violation')

    def test_aborted(self):
        record = meter.record(self)
        record.start()  # Raises before its verdict, as a product error does.
        record.start()
        record.judged(True, 4, {'duplicate': True, 'retry': True})
''', FORMAL_WORKLOAD=str(self.stats), FORMAL_COLLECT_IDS='1')
        self.check(result, 'failed', 3, 3, 0)
        workload = json.loads(self.stats.read_bytes())
        for phase in ('setup_ns', 'judge_ns'):
            self.assertGreaterEqual(workload.pop(phase), 0)
        self.assertEqual(workload, {
            'cases': 3, 'rejected': 1, 'sequence_limit': 4, 'max_sequence': 3,
            'class_hits': {'duplicate': 2, 'retry': 1},
            'test_cases': {'Probe.test_judged': 2, 'Probe.test_violation': 1, 'Probe.test_aborted': 0},
            'test_class_hits': {'Probe.test_judged': {'duplicate': 1, 'retry': 0},
                                'Probe.test_violation': {'duplicate': 1, 'retry': 1},
                                'Probe.test_aborted': {}}})

    def test_common_verdicts(self):
        assertion = 'def test_a(self): self.assertEqual(41, 42)'
        exception = 'def test_b(self): None.amount'
        self.check_common_verdicts(self.python, {
            'assertion': self.suite(assertion),
            'exception': self.suite(exception),
            'setup': self.suite('def setUp(self): self.fail("fixture")', 'def test_a(self): pass'),
            'skip': self.suite('@unittest.skip("later")', assertion),
            'empty': '',
            'assertion_and_exception': self.suite(assertion, exception),
        })

    def test_only_the_test_body_judges_the_product(self):
        passing = 'def test_a(self): pass'
        for name, source in {
            'tearDown': self.suite('def tearDown(self): self.fail("fixture")', passing),
            'subTest': self.suite('def setUp(self):\n        with self.subTest(): self.fail("fixture")', passing),
            'cleanup': self.suite('def test_a(self): self.addCleanup(self.fail, "fixture")'),
            'asyncSetUp': self.suite('async def asyncSetUp(self): self.fail("fixture")',
                                     'async def test_a(self): pass', base='IsolatedAsyncioTestCase'),
        }.items():
            with self.subTest(name):
                self.check(self.python(source), 'not_run', 1, 0, 0)
        # A subtest inside a helper is still the body, and a broken teardown cannot hide it.
        self.check(self.python(self.suite(
            'def amount(self):\n        with self.subTest(amount=4): self.fail("counterexample")',
            'def test_a(self): self.amount()',
            'def tearDown(self): self.fail("fixture")')), 'failed', 1, 1, 0)


@unittest.skipUnless(shutil.which('cargo'), 'cargo 없음')
class RustTest(AdapterCase):
    def cargo(self, source, *args, **env):
        (self.root / 'src').mkdir(exist_ok=True)
        (self.root / 'Cargo.toml').write_text(
            '[package]\nname = "probe"\nversion = "0.0.0"\nedition = "2021"\n[workspace]\n', encoding='utf-8')
        (self.root / 'src/lib.rs').write_text(source, encoding='utf-8')
        return self.adapt('rust', 'cargo', 'test', '--offline', *args,
                          CARGO_TARGET_DIR=str(self.root / 'target'), **env)

    def test_opted_in_trace_needs_every_file_cargo_compiled(self):
        (self.root / 'src').mkdir()
        (self.root / 'src/limit.rs').write_text('pub const LIMIT: &str = include_str!("limit.txt");')
        (self.root / 'src/limit.txt').write_text('3')
        files = ['Cargo.toml', 'Cargo.lock', 'src/lib.rs', 'src/limit.rs', 'src/limit.txt']
        for declared, mode, expected in ((files, 'rust', True), (files, None, False), (files, 'go', False),
                                         (files[:-1], 'rust', False), (files[:1] + files[2:], 'rust', False)):
            with self.subTest(declared=declared, mode=mode):
                trace = json.dumps({'files': declared, 'complete': True})
                result = self.cargo(f'''mod limit;
#[test] fn amount() {{
    assert_eq!(limit::LIMIT, "3");
    std::fs::write(std::env::var_os("FORMAL_READS").unwrap(), r#"{trace}"#).unwrap();
}}''', '--lib', **({'FORMAL_NATIVE_INPUTS': mode} if mode else {}))
                self.check(result, 'passed', 1, 1, 0)
                self.assertEqual(self.complete(), expected, self.log)
                if expected:
                    self.assertEqual(json.loads(self.trace.read_bytes())['files'], sorted(files))

    def test_cargo_records_local_inputs_and_replay_without_claiming_full_observation(self):
        (self.root / 'src').mkdir()
        (self.root / 'src/limit.rs').write_text('pub const LIMIT: u8 = 3;')
        result = self.cargo('''mod limit;
#[test] fn amount() {
    let mut cases = 0;
    for amount in (0..=10).step_by(2) {
        cases += 1;
        if amount > limit::LIMIT {
            let dir = std::path::PathBuf::from(std::env::var_os("FORMAL_PARTS").unwrap());
            let stats = format!(r#"{{"test_id":"amount","workload":{{"cases":{cases}}},"replay":"amount={amount}"}}"#);
            std::fs::write(dir.join("amount.json"), stats).unwrap();
            assert!(amount <= limit::LIMIT);
        }
    }
}''', '--lib')
        self.check(result, 'failed', 1, 1, 0)
        self.assertIn('amount=4', result['replay'])
        # 0 and 2 passed, 4 failed; libtest reports the ID of the failing test too.
        self.assertEqual(json.loads(self.stats.read_bytes()),
                         {'cases': 3, 'class_hits': {}, 'test_cases': {'amount': 3},
                          'test_class_hits': {'amount': {}}})
        trace = json.loads(self.trace.read_bytes())
        self.assertFalse(trace['complete'])
        self.assertTrue({'Cargo.toml', 'src/lib.rs', 'src/limit.rs'} <= set(trace['files']), trace)

    def test_pass_then_failure_with_counterexample(self):
        passed = self.cargo('#[test] fn a() {}\n#[test] fn b() {}\n')
        self.check(passed, 'passed', 2, 2, 0)
        self.assertCountEqual(passed['test_ids'], ['a', 'b'])
        self.assertGreater(passed['tool_observations']['cargo_rebuilt'], 0)
        warm = self.adapt('rust', 'cargo', 'test', '--offline', CARGO_TARGET_DIR=str(self.root / 'target'))
        self.assertGreater(warm['tool_observations']['cargo_fresh'], 0)
        self.assertEqual(warm['tool_observations']['cargo_rebuilt'], 0)
        result = self.cargo('#[test] fn a() {}\n#[test] fn b() { assert_eq!(41, 42, "counterexample 41"); }\n')
        self.check(result, 'failed', 2, 2, 0)
        self.assertIn('counterexample 41', self.log)
        self.assertIn('cargo test', result['replay'])

    def test_common_verdicts(self):
        assertion = '#[test] fn a() { assert!(std::hint::black_box(41) == 42); }\n'
        exception = '#[test] fn b() { std::hint::black_box(None::<u8>).unwrap(); }\n'
        self.check_common_verdicts(self.cargo, {
            'assertion': assertion,
            'exception': exception,
            'setup': '#[test] fn a() { std::fs::read("absent").expect("fixture"); }\n',
            'skip': '#[test] #[ignore] fn a() {}\n',
            'empty': '',
            'assertion_and_exception': assertion + exception,
        })

    def test_libtest_output_without_assertion_evidence_is_not_a_counterexample(self):
        for source in ('#[test] fn a() { assert!(std::hint::black_box(false), "custom message"); }\n',
                       '#[test] fn a() -> Result<(), String> { Err("assertion failed".into()) }\n'):
            with self.subTest(source=source):
                self.check(self.cargo(source), 'not_run', 1, 0, 0)
        self.check(self.cargo('#[test] #[should_panic] fn a() {}\n'), 'failed', 1, 1, 0)
        result = self.cargo('''#[test] fn broken_generator() {
    let dir = std::path::PathBuf::from(std::env::var_os("FORMAL_PARTS").unwrap());
    std::fs::write(dir.join("case.json"), r#"{"replay":"seed=41"}"#).unwrap();
    panic!("generator setup");
}''')
        self.check(result, 'not_run', 1, 0, 0)
        proptest = '#[test] fn a() { panic!("Test failed: assertion failed: n < 4; minimal failing input: 4"); }\n'
        self.check(self.cargo(proptest), 'failed', 1, 1, 0)

    def test_ignored_and_filtered_tests_do_not_pass(self):
        source = '#[test] fn a() {}\n#[test] #[ignore] fn b() {}\n'
        self.check(self.cargo(source), 'not_run', 2, 1, 1)
        self.check(self.cargo(source, '--lib', 'a'), 'not_run', 2, 1, 1)

    def test_no_tests_compile_error_and_abort_are_not_verdicts(self):
        self.check(self.cargo('pub fn f() {}\n'), 'not_run', 0, 0, 0)
        self.check(self.cargo('#[test] fn a() { missing(); }\n'), 'not_run', 0, 0, 0)
        self.check(self.cargo('#[test] fn a() { std::process::abort(); }\n'), 'not_run', 1, 0, 0)


@unittest.skipUnless(shutil.which('node'), 'node 없음')
class NodeTest(AdapterCase):
    HEAD = "import {test, describe, it, before, beforeEach} from 'node:test';\nimport assert from 'node:assert';\n"

    def node(self, *bodies, options=(), **env):
        names = []
        for index, body in enumerate(bodies):
            names.append(f'case{index}.test.mjs')
            (self.root / names[-1]).write_text(self.HEAD + body, encoding='utf-8')
        return self.adapt('node', 'node', *options, '--test', *names, **env)

    @unittest.skipIf(shutil.which('node') and subprocess.run(
        ['node', '-e', 'process.exit(+!require("node:module").registerHooks)']).returncode, 'Node 22.15+ 필요')
    def test_opted_in_trace_needs_loaded_modules_and_package_files(self):
        (self.root / 'policy.cjs').write_text('exports.limit = 4;')
        (self.root / 'package.json').write_text('{"name":"probe"}')
        (self.root / 'node_modules/dep').mkdir(parents=True)
        (self.root / 'node_modules/dep/index.js').write_text('exports.one = 1;')
        base = ['case0.test.mjs', 'package.json', 'policy.cjs']

        def run(declared, *, external=False, lock=False):
            (self.root / 'package-lock.json').unlink(missing_ok=True)
            if lock:
                (self.root / 'package-lock.json').write_text('{"lockfileVersion":3}')
            body = "import policy from './policy.cjs';\nimport {writeFileSync} from 'node:fs';\n"
            if external:
                body += "import 'dep';\n"
            trace = json.dumps({'files': declared, 'complete': True})
            body += f"test('a', () => writeFileSync(process.env.FORMAL_READS, {trace!r}));\n"
            self.check(self.node(body, FORMAL_NATIVE_INPUTS='node'), 'passed', 1, 1, 0)
            return self.complete()

        self.assertTrue(run(base), self.log)
        self.assertFalse(run(base[:-1]), self.log)  # The loaded module is missing.
        self.assertFalse(run([base[0], base[2]]), self.log)  # package.json decides how it loads.
        self.assertFalse(run(base, external=True), self.log)  # An installed package without a lock file.
        self.assertFalse(run(base, external=True, lock=True), self.log)  # The lock file is not declared.
        self.assertTrue(run([*base, 'package-lock.json'], external=True, lock=True), self.log)

    def test_worker_totals_count_only_judged_cases_and_observe_imports(self):
        (self.root / 'policy.mjs').write_text('export const limit = 4;')
        (self.root / 'amount.txt').write_text('2')
        body = """
import {limit} from './policy.mjs';
import {readFileSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
test('amount', () => {
    const start = Number(readFileSync('amount.txt', 'utf8'));
    let cases = 0, rejected = 0, last = 0, max_sequence = 0;
    const sequence_limit = 8;
    for (let n = 0; n < limit; n++) {
        if (n < start) { rejected++; continue; }
        const keys = Array.from({length: Math.min(n + OFFSET, sequence_limit)}, (_, i) => i);
        assert.equal(new Set(keys).size, keys.length);
        max_sequence = Math.max(max_sequence, keys.length);
        if (n === limit - 1) last++;
        cases++;
    }
    const test_id = import.meta.url.split('/').pop() + '::amount';
    const workload = {cases, test_cases: {[test_id]: cases}, rejected, class_hits: {last}, sequence_limit, max_sequence};
    writeFileSync(join(process.env.FORMAL_PARTS, `${process.pid}.json`),
                  JSON.stringify({files: ['amount.txt'], workload}), {flag: 'wx'});
});
"""
        result = self.node(body.replace('OFFSET', '0'), body.replace('OFFSET', '1'))
        self.check(result, 'passed', 2, 2, 0)
        self.assertEqual(json.loads(self.stats.read_bytes()),
                         {'cases': 4, 'test_cases': {'case0.test.mjs::amount': 2, 'case1.test.mjs::amount': 2},
                          'rejected': 4, 'class_hits': {'last': 2}, 'max_sequence': 4, 'sequence_limit': 8})
        trace = json.loads(self.trace.read_bytes())
        self.assertFalse(trace['complete'])
        expected = {'amount.txt', 'case0.test.mjs', 'case1.test.mjs'}
        if subprocess.run(['node', '-e', 'process.exit(+!require("node:module").registerHooks)']).returncode == 0:
            expected.add('policy.mjs')
        self.assertEqual(set(trace['files']), expected)

    def test_pass_counts_suites_and_subtests(self):
        result = self.node("describe('s', () => { it('a', () => {}); });\n"
                           "test('p', async t => { await t.test('c', () => {}); });\n",
                           "console.log('no tests here');\n")
        self.check(result, 'passed', 3, 3, 0)
        self.assertCountEqual(result['test_ids'], [f'case0.test.mjs::{name}' for name in ('a', 'p', 'c')])
        self.assertEqual(result['tool_observations'], {'node_version': subprocess.check_output(
            ['node', '--version'], text=True).strip()})

    def test_fixed_durations_need_one_measured_time_per_unique_id(self):
        result = self.node("test('a', () => new Promise(done => setTimeout(done, 30)));\n",
                           FORMAL_FIXED_TIMING='1')
        self.assertEqual(list(result['test_ns']), result['test_ids'], self.log)
        self.assertTrue(20_000_000 <= result['test_ns']['case0.test.mjs::a'] < 10_000_000_000, result)
        # Suite names are not part of the ID, so these two cannot be told apart.
        result = self.node("describe('s', () => { it('a', () => {}); });\n"
                           "describe('t', () => { it('a', () => {}); });\n", FORMAL_FIXED_TIMING='1')
        self.check(result, 'passed', 2, 2, 0)
        self.assertFalse({'test_ids', 'test_ns'} & result.keys(), result)

    def test_common_verdicts(self):
        assertion = "test('a', () => assert.strictEqual(41, 42));\n"
        exception = "test('b', () => null.amount);\n"
        self.check_common_verdicts(self.node, {
            'assertion': assertion,
            'exception': exception,
            'setup': "describe('s', () => { beforeEach(() => assert.fail('fixture')); it('a', () => {}); });\n",
            'skip': "test('a', {skip: true}, () => {});\n",
            'empty': '',
            'assertion_and_exception': assertion + exception,
        })

    def test_only_assertions_judge_the_product_on_every_failure_path(self):
        later = "test('a', () => new Promise(() => %s));\n"
        wrapped = ("test('a', () => { throw new Error('Property failed after 1 tests',"
                   " {cause: %s}); });\n")
        for body, status in (
            (later % "setTimeout(() => assert.fail('later'), 1)", 'failed'),
            (later % "setTimeout(() => null.amount, 1)", 'not_run'),
            (later % "{ Promise.reject(new assert.AssertionError({message: 'later'})); }", 'failed'),
            (later % "{ Promise.reject(new TypeError('later')); }", 'not_run'),
            (wrapped % "new assert.AssertionError({message: 'property'})", 'failed'),
            (wrapped % "new Error('Property failed by returning false')", 'failed'),
            (wrapped % "new TypeError('property')", 'not_run'),
            ("test('a', t => { t.plan(1); });\n", 'not_run'),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.node(body)['status'], status, self.log)

    def test_failures_including_a_parent_after_its_subtests(self):
        result = self.node("test('a', () => assert.strictEqual(41, 42, 'counterexample 41'));\n")
        self.check(result, 'failed', 1, 1, 0)
        self.assertIn('counterexample 41', self.log)
        result = self.node("test('p', async t => { await t.test('c', () => {}); assert.fail('parent'); });\n")
        self.check(result, 'failed', 2, 2, 0)

    def test_skip_todo_and_skipped_suite_do_not_pass(self):
        result = self.node("test('a', () => {});\ntest('b', {skip: true}, () => {});\n"
                           "test('c', {todo: true}, () => assert.fail());\n"
                           "describe.skip('s', () => { it('d', () => {}); });\n")
        self.check(result, 'not_run', 4, 1, 3)

    def test_nothing_collected_is_not_run(self):
        self.check(self.node("describe('empty', () => {});\n"), 'not_run', 0, 0, 0)
        self.check(self.node("test('a', () => assert.fail());\n",
                             options=('--test-name-pattern=absent',)), 'not_run', 0, 0, 0)

    def test_load_setup_and_exit_errors_are_not_verdicts(self):
        for body in ("import './missing.mjs';\n", 'syntax error (\n',
                     "test('a', () => {});\ntest('b', () => process.exit(3));\n",
                     "describe('s', () => { before(() => { throw new Error('setup'); }); it('a', () => {}); });\n",
                     "test('slow', {timeout: 10}, () => new Promise(r => setTimeout(r, 200)));\n"):
            with self.subTest(body=body):
                self.assertEqual(self.node(body)['status'], 'not_run', self.log)
        self.check(self.node("test('a', () => {});\n", "import './missing.mjs';\n"), 'not_run', 1, 1, 0)

    def test_adapter_owns_reporter_selection(self):
        result = self.node("test('a', () => {});\n", options=('--test-reporter=dot',))
        self.check(result, 'not_run', 0, 0, 0)


@unittest.skipUnless(shutil.which('go'), 'go 없음')
class GoTest(AdapterCase):
    def test_opted_in_trace_needs_the_files_go_compiles_under_the_same_tags(self):
        sources = {
            'go.mod': 'module example/probe\n\ngo 1.22\n',
            'probe.go': 'package probe\n\nimport _ "embed"\n\n//go:embed limit.txt\nvar limit string\n',
            'tagged.go': '//go:build formal\n\npackage probe\n\nconst tagged = 1\n',
            'limit.txt': '3',
        }
        for name, source in sources.items():
            (self.root / name).write_text(source, encoding='utf-8')
        files = [*sources, 'probe_test.go']

        def run(declared):
            trace = json.dumps({'files': declared, 'complete': True})
            (self.root / 'probe_test.go').write_text(
                'package probe\n\nimport (\n\t"os"\n\t"testing"\n)\n\nfunc TestLimit(t *testing.T) {\n'
                '\tif limit != "3" || tagged != 1 {\n\t\tt.Fatal(limit)\n\t}\n'
                f'\tos.WriteFile(os.Getenv("FORMAL_READS"), []byte(`{trace}`), 0o600)\n}}\n', encoding='utf-8')
            result = self.adapt('go', 'go', 'test', '-tags', 'formal', './...', FORMAL_NATIVE_INPUTS='go',
                                GOFLAGS='', GOWORK='off', GOTOOLCHAIN='local')
            self.check(result, 'passed', 1, 1, 0)
            self.assertEqual(result['tool_observations'], {'go_test_cached': 0, 'go_test_ran': 1})
            return self.complete()

        self.assertTrue(run(files), self.log)
        for omitted in ('go.mod', 'tagged.go', 'limit.txt'):
            with self.subTest(omitted=omitted):
                self.assertFalse(run([name for name in files if name != omitted]), self.log)

    def test_fixed_durations_are_the_elapsed_times_go_reports(self):
        (self.root / 'go.mod').write_text('module example/probe\n\ngo 1.22\n', encoding='utf-8')
        (self.root / 'probe_test.go').write_text(
            'package probe\n\nimport (\n\t"testing"\n\t"time"\n)\n\n'
            'func TestSlow(t *testing.T) { t.Run("sub", func(t *testing.T) { time.Sleep(50 * time.Millisecond) }) }\n',
            encoding='utf-8')
        result = self.adapt('go', 'go', 'test', './...', FORMAL_FIXED_TIMING='1', GOFLAGS='', GOWORK='off',
                            GOTOOLCHAIN='local')
        self.check(result, 'passed', 2, 2, 0)
        self.assertEqual(list(result['test_ns']), result['test_ids'], self.log)
        for ns in result['test_ns'].values():
            self.assertTrue(40_000_000 <= ns < 10_000_000_000, result)


class JUnitTest(AdapterCase):
    FILES = ['pom.xml', 'src/example/LedgerTest.java']

    def jvm(self, trace, *, opted='junit', class_file=b'\xca\xfe\xba\xbe', age=0, case='', extra=''):
        """A stand-in build tool: a report, a compiled test class and the trace the project wrapper writes."""
        for name in self.FILES:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text('source', encoding='utf-8')
        script = self.root / 'build.py'
        xml = f'<testsuite><testcase classname="example.LedgerTest$Nested" name="a">{case}</testcase></testsuite>'
        script.write_text('import os, sys\nfrom pathlib import Path\n'
                          f'Path(sys.argv[1]).write_text({xml!r})\n'
                          'output = Path(".work/classes/example/LedgerTest$Nested.class")\n'
                          'output.parent.mkdir(parents=True, exist_ok=True)\n'
                          f'output.write_bytes({class_file!r})\n'
                          f'if {age}: os.utime(output, (output.stat().st_mtime - {age},) * 2)\n'
                          + (f'Path(os.environ["FORMAL_READS"]).write_text({trace!r})\n' if trace else '')
                          + extra, encoding='utf-8')
        env = {'FORMAL_NATIVE_INPUTS': opted} if opted else {}
        return self.adapt('junit', sys.executable, str(script), '{report}', **env)

    def trace_of(self, files=None, complete=True, build=('.work/classes/example/LedgerTest$Nested.class',)):
        return json.dumps({'files': self.FILES if files is None else files, 'complete': complete,
                           'build': list(build)})

    def test_opted_in_trace_needs_fresh_build_evidence_and_declared_inputs(self):
        self.check(self.jvm(self.trace_of()), 'passed', 1, 1, 0)
        self.assertEqual(json.loads(self.trace.read_bytes()), {'files': self.FILES, 'complete': True})
        self.check(self.jvm(self.trace_of(), case='<failure/>'), 'failed', 1, 1, 0)
        self.assertTrue(self.complete(), self.log)
        self.check(self.jvm(self.trace_of(), case='<skipped/>'), 'not_run', 1, 0, 1)
        self.assertFalse(self.complete())
        for name, options in {
            'no opt-in': dict(trace=self.trace_of(), opted=None),
            'other language': dict(trace=self.trace_of(), opted='rust'),
            'no trace': dict(trace=None),
            'partial trace': dict(trace=self.trace_of(complete=False)),
            'no build': dict(trace=self.trace_of(build=())),
            'stale class': dict(trace=self.trace_of(), age=60),
            'not a class file': dict(trace=self.trace_of(), class_file=b'text'),
            'no source': dict(trace=self.trace_of(files=['pom.xml'])),
            'no build file': dict(trace=self.trace_of(files=self.FILES[1:])),
            'absent file': dict(trace=self.trace_of(files=[*self.FILES, 'absent.properties'])),
            'outside file': dict(trace=self.trace_of(files=[*self.FILES, sys.executable])),
            'unobserved part': dict(trace=self.trace_of(), extra=(
                'Path("data.txt").write_text("1")\n'
                'Path(os.environ["FORMAL_PARTS"], "a.json").write_text(\'{"files":["data.txt"]}\')\n')),
        }.items():
            with self.subTest(name):
                self.check(self.jvm(**options), 'passed', 1, 1, 0)
                self.assertFalse(self.complete(), self.log)

    def test_worker_inputs_in_a_linked_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            alias = Path(tmp) / 'linked'
            if os.name == 'nt':
                subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', alias, self.root],
                               capture_output=True, check=True)
            else:
                alias.symlink_to(self.root, target_is_directory=True)
            self.root = alias
            for path, expected in [('data.txt', 'passed'), ('.work/data.txt', 'not_run')]:
                with self.subTest(path):
                    part = json.dumps({'files': [path]})
                    result = self.jvm(self.trace_of(), extra=(
                        f'Path({path!r}).write_text("1")\n'
                        f'Path(os.environ["FORMAL_PARTS"], "a.json").write_text({part!r})\n'))
                    self.check(result, expected, 1, 1, 0)
                    if expected == 'passed':
                        self.assertFalse(self.complete(), self.log)  # New input not declared in the trace.

    def test_bad_trace_never_stays_complete(self):
        for trace in ('{', '[]', '{"files":[]}', '{"files":"pom.xml","complete":true}',
                      '{"files":[1],"complete":true}', '{"files":[],"complete":"yes"}',
                      '{"files":[],"complete":true,"other":1}'):
            with self.subTest(trace=trace):
                self.check(self.jvm(trace), 'not_run', 1, 1, 0)
                self.assertFalse(self.trace.exists())
        # A later adapter error leaves no trace the command wrote, with or without a proven failure.
        broken = 'Path(os.environ["FORMAL_PARTS"], "bad.json").write_text("{")\n'
        for case, status in (('', 'not_run'), ('<failure/>', 'failed')):
            with self.subTest(case=case):
                self.check(self.jvm(self.trace_of(), case=case, extra=broken), status, 1, 1, 0)
                self.assertFalse(self.trace.exists())

    def test_common_verdicts(self):
        # JUnit tools report assertions as <failure> and everything else as <error>.
        self.check_common_verdicts(self.junit, {
            'assertion': self.suite('<failure/>'),
            'exception': self.suite('<error/>'),
            'setup': self.suite('<error/>'),
            'skip': self.suite('<skipped/>'),
            'empty': self.suite(),
            'assertion_and_exception': self.suite('<failure/>', '<error/>'),
        })

    def junit(self, xml, code=0):
        script = self.root / 'tool.py'
        script.write_text('import sys\nfrom pathlib import Path\n'
                          f'if {xml!r} is not None: Path(sys.argv[1].partition("=")[2]).write_text({xml!r})\n'
                          f'sys.exit({code})\n', encoding='utf-8')
        return self.adapt('junit', sys.executable, str(script), '--junitxml={report}')

    def suite(self, *cases, attrs=''):
        body = ''.join(f'<testcase name="t{i}">{case}</testcase>' for i, case in enumerate(cases))
        return f'<testsuites><testsuite {attrs}>{body}</testsuite></testsuites>'

    def test_junit_exports_only_an_unambiguous_java_version(self):
        def observations(*versions):
            properties = ''.join(f'<property name="java.version" value="{v}"/>' for v in versions)
            report = f'<testsuite><properties>{properties}<property name="user.dir" value="/local"/>' \
                     '</properties><testcase name="a"/></testsuite>'
            return self.junit(report).get('tool_observations')

        self.assertEqual(observations('21.0.7', '21.0.7'), {'java_version': '21.0.7'})
        self.assertIsNone(observations('17', '21'))
        self.assertIsNone(observations())

    def test_worker_classes_are_added_per_test(self):
        def run(*workloads):
            script = self.root / 'classes.py'
            script.write_text('import os, sys, json\nfrom pathlib import Path\n'
                              f'Path(sys.argv[1]).write_text({self.suite("", "")!r})\n'
                              'folder = Path(os.environ["FORMAL_PARTS"])\n'
                              f'for i, stats in enumerate({list(workloads)!r}):\n'
                              '    (folder / f"{i}.json").write_text(json.dumps({"workload": stats}))\n',
                              encoding='utf-8')
            return self.adapt('junit', sys.executable, str(script), '{report}')

        def part(**tests):
            totals = {}
            for classes in tests.values():
                for name, count in classes.items():
                    totals[name] = totals.get(name, 0) + count
            return {'cases': 2 * len(tests), 'test_cases': dict.fromkeys(tests, 2), 'class_hits': totals,
                    'test_class_hits': tests}

        self.check(run(part(t0={'retry': 1}), part(t0={'retry': 2, 'lost': 1}, t1={})), 'passed', 2, 2, 0)
        stats = json.loads(self.stats.read_bytes())
        self.assertEqual(stats['test_class_hits'], {'t0': {'retry': 3, 'lost': 1}, 't1': {}})
        self.assertEqual((stats['test_cases'], stats['class_hits']), ({'t0': 4, 't1': 2}, {'retry': 3, 'lost': 1}))
        aggregate = {'cases': 2, 'test_cases': {'t1': 2}, 'class_hits': {}}
        for broken in (aggregate, dict(part(t1={}), test_class_hits={'t1': {'retry': 1}})):
            with self.subTest(broken=broken):
                self.check(run(part(t0={'retry': 1}), broken), 'not_run', 2, 2, 0)
                self.assertFalse(self.stats.exists())

    def test_a_part_that_names_its_test_is_counted_for_that_collected_test(self):
        def run(*parts, **env):
            script = self.root / 'labelled.py'
            script.write_text('import os, sys, json\nfrom pathlib import Path\n'
                              f'Path(sys.argv[1]).write_text({self.suite("", "")!r})\n'
                              f'for i, part in enumerate({list(parts)!r}):\n'
                              '    Path(os.environ["FORMAL_PARTS"], f"{i}.json").write_text(json.dumps(part))\n',
                              encoding='utf-8')
            return self.adapt('junit', sys.executable, str(script), '{report}', **env)

        def part(test, cases, **classes):
            return {'test_id': test, 'workload': {'cases': cases, 'class_hits': classes}}

        # Two disjoint workers of t0; a retry is also a duplicate.
        self.check(run(part('t0', 3, duplicate=2, retry=1), part('t0', 2, duplicate=1, retry=1),
                       part('t1', 4, duplicate=0, retry=0)), 'passed', 2, 2, 0)
        self.assertEqual(json.loads(self.stats.read_bytes()), {
            'cases': 9, 'class_hits': {'duplicate': 3, 'retry': 2}, 'test_cases': {'t0': 5, 't1': 4},
            'test_class_hits': {'t0': {'duplicate': 3, 'retry': 2}, 't1': {'duplicate': 0, 'retry': 0}}})
        # A check without registered test_ids has no per-test accounting.
        self.check(run(part('t0', 3), FORMAL_COLLECT_IDS=''), 'passed', 2, 2, 0)
        self.assertEqual(json.loads(self.stats.read_bytes()), {'cases': 3, 'class_hits': {}})
        for broken in (part('absent', 1), {'test_id': 't0'},
                       {'test_id': 't0', 'workload': {'cases': 1, 'test_cases': {'t1': 1}}}):
            with self.subTest(broken=broken):
                self.check(run(part('t1', 1), broken), 'not_run', 2, 2, 0)
                self.assertFalse(self.stats.exists())

    def test_junit_does_not_inflate_measurements_or_override_partial_observation(self):
        def run(parts, extra=''):
            script = self.root / 'parts.py'
            script.write_text('import os, sys, json\nfrom pathlib import Path\n'
                              f'Path(sys.argv[1]).write_text({self.suite("")!r})\n'
                              'folder = Path(os.environ["FORMAL_PARTS"])\n'
                              f'for i, part in enumerate({parts!r}): (folder / f"{{i}}.json").write_text(json.dumps(part))\n'
                              + extra)
            return self.adapt('junit', sys.executable, str(script), '{report}')

        one = {'workload': {'cases': 1, 'sequence_limit': 2}}
        a = {'workload': {'cases': 3, 'rejected': 1, 'setup_ns': 11, 'judge_ns': 29}}
        b = {'workload': {'cases': 5, 'rejected': 0, 'setup_ns': 0, 'judge_ns': 31}}
        self.check(run([a, b]), 'passed', 1, 1, 0)
        self.assertEqual(json.loads(self.stats.read_bytes()),
                         {'cases': 8, 'rejected': 1, 'setup_ns': 11, 'judge_ns': 60})
        self.check(run([a, {'workload': {'cases': 1, 'rejected': 1}}]), 'not_run', 1, 1, 0)
        for invalid in ({'cases': True}, {'cases': 2, 'rejected': -1}, {'cases': 2, 'class_hits': {'x': 3}},
                        {'cases': 1, 'sequence_limit': 2, 'max_sequence': 3}, {'rejected': 1}):
            with self.subTest(invalid=invalid):
                self.check(run([{'workload': invalid}]), 'not_run', 1, 1, 0)
        self.check(run([one, {'workload': {'cases': 3, 'sequence_limit': 1}}]), 'not_run', 1, 1, 0)
        self.check(run([one, {'workload': {'cases': 0, 'sequence_limit': 2}}]), 'not_run', 1, 1, 0)
        self.check(run([one], 'Path(os.environ["FORMAL_WORKLOAD"]).write_text(\'{"cases":3}\')'), 'not_run', 1, 1, 0)
        self.check(run([{'not_run': 'generator aborted'}]), 'not_run', 1, 1, 0)
        self.check(run([one], 'Path(os.environ["FORMAL_READS"]).write_text(\'{"files":["parts.py"],"complete":true}\')'),
                   'passed', 1, 1, 0)
        self.assertEqual(json.loads(self.trace.read_bytes()), {'files': ['parts.py'], 'complete': False})
        self.assertEqual(json.loads(self.stats.read_bytes()), one['workload'])

    def test_malformed_worker_measurement_cannot_hide_failure(self):
        script = self.root / 'failing.py'
        script.write_text('import os, sys\nfrom pathlib import Path\n'
                          f'Path(sys.argv[1]).write_text({self.suite("<failure/>")!r})\n'
                          'Path(os.environ["FORMAL_PARTS"], "bad.json").write_text(\'{"workload":{"cases":-1}}\')\n')
        result = self.adapt('junit', sys.executable, str(script), '{report}')
        self.check(result, 'failed', 1, 1, 0)
        self.assertIn('테스트 1개 실패', result['reason'])
        self.assertIn('cases', result['reason'])

    def test_fixed_durations_are_reported_only_when_every_test_has_a_usable_time(self):
        def run(*times, **env):
            cases = ''.join(f'<testcase name="t{i}"' + ('' if value is None else f' time="{value}"') + '/>'
                            for i, value in enumerate(times))
            script = self.root / 'timed.py'
            script.write_text('import sys\nfrom pathlib import Path\n'
                              f'Path(sys.argv[1]).write_text({f"<testsuite>{cases}</testsuite>"!r})\n',
                              encoding='utf-8')
            result = self.adapt('junit', sys.executable, str(script), '{report}', **env)
            self.assertEqual((result['status'], result['test_ids']), ('passed', [f't{i}' for i in range(len(times))]))
            return result.get('test_ns')

        self.assertEqual(run('1.5', '0', '0.000000001', FORMAL_FIXED_TIMING='1'),
                         {'t0': 1_500_000_000, 't1': 0, 't2': 1})
        for unusable in (None, '', '1,000.5', '-1', 'nan', 'inf'):
            with self.subTest(unusable=unusable):
                self.assertIsNone(run('1', unusable, FORMAL_FIXED_TIMING='1'))
        self.assertIsNone(run('1', FORMAL_FIXED_TIMING=''))

    def test_ids_include_the_suite_class_when_reported(self):
        xml = '<testsuite><testcase classname="Refund" name="once"/><testcase name="retry"/></testsuite>'
        self.assertEqual(self.junit(xml)['test_ids'], ['Refund.once', 'retry'])

    def test_verdicts(self):
        for xml, code, expected in (
            (self.suite('', ''), 0, ('passed', 2, 2, 0)),
            (self.suite('', '<failure/>'), 1, ('failed', 2, 2, 0)),
            (self.suite('<failure/>'), 0, ('failed', 1, 1, 0)),
            (self.suite('<failure/>', '<error/>'), 1, ('failed', 2, 1, 0)),
            (self.suite('', '<error/>'), 1, ('not_run', 2, 1, 0)),
            (self.suite('', '<skipped/>'), 0, ('not_run', 2, 1, 1)),
            (self.suite('<skipped type="todo"/><failure/>'), 0, ('not_run', 1, 0, 1)),
            (self.suite(), 5, ('not_run', 0, 0, 0)),
            (self.suite(), 0, ('not_run', 0, 0, 0)),
            (self.suite(''), 3, ('not_run', 1, 1, 0)),
            (self.suite('', attrs='errors="1"'), 0, ('not_run', 1, 1, 0)),
            (self.suite('', attrs='tests="2"'), 0, ('not_run', 1, 1, 0)),
            (self.suite('', attrs='failures="1"'), 0, ('not_run', 1, 1, 0)),
            ('<testsuite><error/><testcase/></testsuite>', 0, ('not_run', 1, 1, 0)),
            ('<testsuite><testcase/>', 0, ('not_run', 0, 0, 0)),
            ('<html/>', 0, ('not_run', 0, 0, 0)),
            (None, 2, ('not_run', 0, 0, 0)),
        ):
            with self.subTest(xml=xml, code=code):
                self.check(self.junit(xml, code), *expected)

    def test_unusable_commands_replace_a_stale_result(self):
        batch = self.root / 'tool.cmd'
        batch.write_text('exit 0\n', encoding='utf-8')
        batch.chmod(0o755)
        for argv in ((sys.executable, '-c', 'pass'), ('absent-test-tool', '{report}'), (str(batch), '{report}')):
            with self.subTest(argv=argv):
                self.target.write_text('{"status":"passed"}', encoding='utf-8')
                self.check(self.adapt('junit', *argv), 'not_run', 0, 0, 0)

    def test_requires_runner_variables(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith('FORMAL_')}
        proc = subprocess.run([sys.executable, str(ADAPTER), 'junit', '--', 'x'], cwd=self.root, env=env,
                              capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(self.target.exists())


class WorkloadMeasureTest(unittest.TestCase):
    BUILD = {'kind': 'build', 'id': 'fixtures', 'duration_ns': 5, 'count': 1}

    def test_children_and_generation_need_an_unambiguous_shape(self):
        timed = {'cases': 1, 'setup_ns': 1, 'judge_ns': 1, 'generation_ns': 0}
        validate_workload(timed, 'check')
        # The same ID names different work under another kind, and a child needs no collected test.
        validate_workload({'children': [self.BUILD, {'kind': 'wait', 'id': 'fixtures', 'duration_ns': 0}]}, 'check')
        broken = [[], self.BUILD, [self.BUILD, self.BUILD], ['fixtures']]
        broken += [[dict(self.BUILD, **change)] for change in (
            {'kind': 'pass'}, {'id': ' fixtures'}, {'id': 3}, {'duration_ns': -1}, {'duration_ns': 1.5},
            {'duration_ns': True}, {'count': -1}, {'status': 'passed'})]
        broken.append([{'kind': 'build', 'id': 'fixtures'}])
        for children in broken:
            with self.subTest(children=children), self.assertRaisesRegex(ValueError, 'children'):
                validate_workload({'children': children}, 'check')
        for workload in ({'cases': 1, 'generation_ns': 1}, dict(timed, generation_ns=-1),
                         dict(timed, generation_ns=None)):
            with self.subTest(workload=workload), self.assertRaises(ValueError):
                validate_workload(workload, 'check')

    def test_workers_sum_matching_measurements_and_reject_uneven_generation(self):
        first = {'cases': 2, 'setup_ns': 3, 'generation_ns': 10, 'judge_ns': 1,
                 'children': [self.BUILD, {'kind': 'test', 'id': 'retry', 'duration_ns': 2}]}
        silent = {'cases': 1, 'setup_ns': 4, 'generation_ns': 1, 'judge_ns': 1}  # Reports no children.
        last = {'cases': 1, 'setup_ns': 1, 'generation_ns': 2, 'judge_ns': 1,
                'children': [dict(self.BUILD, duration_ns=7, count=2)]}
        original = json.dumps([first, silent, last])
        volumes = []
        for order in permutations((first, silent, last)):
            total = {}
            for part in order:
                add_generated_workload(total, part, 'part')
            self.assertEqual((total['setup_ns'], total['generation_ns']), (8, 13))
            self.assertEqual(sorted(total['children'], key=lambda child: child['kind']),
                             [{'kind': 'build', 'id': 'fixtures', 'duration_ns': 12, 'count': 3},
                              {'kind': 'test', 'id': 'retry', 'duration_ns': 2}])
            volumes.append(workload_volume(total))
        self.assertEqual(volumes, volumes[:1] * len(volumes))
        self.assertEqual(json.dumps([first, silent, last]), original)
        unsplit = {'cases': 1, 'setup_ns': 4, 'judge_ns': 1}
        for order in ((first, unsplit), (unsplit, first)):
            total = {}
            add_generated_workload(total, order[0], 'part')
            with self.subTest(order=order), self.assertRaisesRegex(ValueError, '통계 항목'):
                add_generated_workload(total, order[1], 'part')
        total = {}
        add_generated_workload(total, last, 'part')
        with self.assertRaisesRegex(ValueError, 'count'):
            add_generated_workload(total, dict(last, children=[{'kind': 'build', 'id': 'fixtures',
                                                                'duration_ns': 1}]), 'part')

    def test_meter_reports_generation_only_when_every_judged_case_generated(self):
        spec = importlib.util.spec_from_file_location('metering_example', METERING)
        metering = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(metering)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        target = Path(folder.name, 'workload.json')
        test = mock.Mock(**{'id.return_value': 'Probe.test'})

        def measure(ticks, *cases):
            meter = metering.Meter(sequence_limit=1)
            record = meter.record(test)
            clock = mock.Mock(**{'perf_counter_ns.side_effect': ticks})
            with mock.patch.object(metering, 'time', clock), \
                    mock.patch.dict(os.environ, FORMAL_WORKLOAD=str(target), FORMAL_COLLECT_IDS=''):
                for calls in cases:
                    record.start()
                    for call in calls:
                        getattr(record, call)()
                    record.judged(True, 1, {})
                meter.write()
            workload = json.loads(target.read_bytes())
            return workload['setup_ns'], workload.get('generation_ns'), workload['judge_ns']

        both = ('generated', 'prepared')
        self.assertEqual(measure([0, 10, 13, 20], both), (3, 10, 7))
        # Without prepared(), setup ends where generation does.
        self.assertEqual(measure([0, 4, 9], ('generated',)), (0, 4, 5))
        # An incomplete generation total is dropped, never moved into setup.
        self.assertEqual(measure([0, 10, 13, 20, 100, 105, 106], both, ('prepared',)), (8, None, 8))

    def test_suite_names_children_by_module_and_keeps_generation_out_of_setup(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        stats = root / 'workload.json'
        env = dict(os.environ, FORMAL_RESULT=str(root / 'result.json'), FORMAL_CHECK_ID='suite',
                   FORMAL_SCOPE='properties', FORMAL_READS=str(root / 'reads.json'), FORMAL_WORKLOAD=str(stats),
                   PYTHONDONTWRITEBYTECODE='1')
        for extra, generation in (({'generation_ns': 10}, 20), ({}, None)):
            for name, measured in (('a.py', {'generation_ns': 10}), ('b.py', extra)):
                workload = dict(cases=1, setup_ns=1, judge_ns=2, children=[self.BUILD], **measured)
                (root / name).write_text(
                    'import json, os, unittest\nfrom pathlib import Path\n'
                    'class Probe(unittest.TestCase):\n    def test_once(self): pass\n'
                    'def tearDownModule():\n'
                    f'    Path(os.environ["FORMAL_WORKLOAD"]).write_text(json.dumps({workload!r}))\n',
                    encoding='utf-8')
            stats.unlink(missing_ok=True)
            proc = subprocess.run([sys.executable, str(PYTHON_ADAPTER), '--suite', 'a.py', 'b.py'], cwd=root,
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout.decode('utf-8', 'replace'))
            workload = json.loads(stats.read_bytes())
            self.assertEqual((workload['setup_ns'], workload.get('generation_ns')), (2, generation))
            self.assertEqual([child['id'] for child in workload['children']], ['a.py::fixtures', 'b.py::fixtures'])


if __name__ == '__main__':
    if '--require-tools' in sys.argv:
        sys.argv.remove('--require-tools')
        missing = [tool for tool in ('cargo', 'node') if not shutil.which(tool)]
        if missing:
            sys.exit(f'필수 실행 도구 누락: {", ".join(missing)}')
    unittest.main()
