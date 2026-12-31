# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Run the native adapter against real Rust and Node suites and JUnit edge cases."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ADAPTER = Path(__file__).resolve().with_name('formal_native.py')
CODES = {'passed': 0, 'failed': 1, 'not_run': 2}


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
                   FORMAL_COLLECT_IDS='1', FORMAL_WORKLOAD=str(self.stats), FORMAL_READS=str(self.trace), **extra)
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


@unittest.skipUnless(shutil.which('cargo'), 'cargo 없음')
class RustTest(AdapterCase):
    def cargo(self, source, *args):
        (self.root / 'src').mkdir(exist_ok=True)
        (self.root / 'Cargo.toml').write_text(
            '[package]\nname = "probe"\nversion = "0.0.0"\nedition = "2021"\n[workspace]\n', encoding='utf-8')
        (self.root / 'src/lib.rs').write_text(source, encoding='utf-8')
        return self.adapt('rust', 'cargo', 'test', '--offline', *args,
                          CARGO_TARGET_DIR=str(self.root / 'target'))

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
            let stats = format!(r#"{{"workload":{{"cases":{cases}}},"replay":"amount={amount}"}}"#);
            std::fs::write(dir.join("amount.json"), stats).unwrap();
            panic!("amount exceeds limit");
        }
    }
}''', '--lib')
        self.check(result, 'failed', 1, 1, 0)
        self.assertIn('amount=4', result['replay'])
        self.assertEqual(json.loads(self.stats.read_bytes()), {'cases': 3})  # 0 and 2 passed, 4 failed.
        trace = json.loads(self.trace.read_bytes())
        self.assertFalse(trace['complete'])
        self.assertTrue({'Cargo.toml', 'src/lib.rs', 'src/limit.rs'} <= set(trace['files']), trace)

    def test_pass_then_failure_with_counterexample(self):
        passed = self.cargo('#[test] fn a() {}\n#[test] fn b() {}\n')
        self.check(passed, 'passed', 2, 2, 0)
        self.assertCountEqual(passed['test_ids'], ['a', 'b'])
        result = self.cargo('#[test] fn a() {}\n#[test] fn b() { assert!(1 > 2, "counterexample 41"); }\n')
        self.check(result, 'failed', 2, 2, 0)
        self.assertIn('counterexample 41', self.log)
        self.assertIn('cargo test', result['replay'])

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
    HEAD = "import {test, describe, it, before} from 'node:test';\nimport assert from 'node:assert';\n"

    def node(self, *bodies, options=()):
        names = []
        for index, body in enumerate(bodies):
            names.append(f'case{index}.test.mjs')
            (self.root / names[-1]).write_text(self.HEAD + body, encoding='utf-8')
        return self.adapt('node', 'node', *options, '--test', *names)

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


class JUnitTest(AdapterCase):
    def junit(self, xml, code=0):
        script = self.root / 'tool.py'
        script.write_text('import sys\nfrom pathlib import Path\n'
                          f'if {xml!r} is not None: Path(sys.argv[1].partition("=")[2]).write_text({xml!r})\n'
                          f'sys.exit({code})\n', encoding='utf-8')
        return self.adapt('junit', sys.executable, str(script), '--junitxml={report}')

    def suite(self, *cases, attrs=''):
        body = ''.join(f'<testcase name="t{i}">{case}</testcase>' for i, case in enumerate(cases))
        return f'<testsuites><testsuite {attrs}>{body}</testsuite></testsuites>'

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


if __name__ == '__main__':
    if '--require-tools' in sys.argv:
        sys.argv.remove('--require-tools')
        missing = [tool for tool in ('cargo', 'node') if not shutil.which(tool)]
        if missing:
            sys.exit(f'필수 실행 도구 누락: {", ".join(missing)}')
    unittest.main()
