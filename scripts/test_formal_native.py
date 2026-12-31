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

    def adapt(self, mode, *argv, **extra):
        env = dict(os.environ, FORMAL_RESULT=str(self.target), FORMAL_CHECK_ID='orders/Limit', **extra)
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

    def test_pass_then_failure_with_counterexample(self):
        self.check(self.cargo('#[test] fn a() {}\n#[test] fn b() {}\n'), 'passed', 2, 2, 0)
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

    def test_pass_counts_suites_and_subtests(self):
        result = self.node("describe('s', () => { it('a', () => {}); });\n"
                           "test('p', async t => { await t.test('c', () => {}); });\n",
                           "console.log('no tests here');\n")
        self.check(result, 'passed', 3, 3, 0)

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
    unittest.main()
