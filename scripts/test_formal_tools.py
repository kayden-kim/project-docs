# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "hypothesis==6.179.0"]
# ///
"""Deploy the runner with each language example into a fresh project and run the real tools.
Each example is also run directly, as during development, without the runner's variables.

Needs git, cargo, node, npm, Java 11+ and the pinned tla2tools.jar (TLA2TOOLS, or
~/.cache/tlaplus/v1.7.4/tla2tools.jar). Crates and npm packages may need the network.
A missing tool fails; nothing is skipped.
"""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter_ns
import unittest


SCRIPTS = Path(__file__).resolve().parent
NATIVE = SCRIPTS.parent / 'tests/native'
SCHEMA = 'docs/templates/formal-manifest.v1.schema.json'
DESIGN = 'tests/formal/example'
RUNNER = ('formal', 'formal_workspace', 'formal_contract', 'formal_python')
PROPTEST = '1.9.0'
SERDE_JSON = '1.0.158'
FAST_CHECK = '5.0.1'
CODES = {'passed': 0, 'failed': 1, 'not_run': 2}


def tool(name):
    path = shutil.which(name)
    if not path:
        raise AssertionError(f'필수 도구 누락: {name}')
    return path


def java():
    """A real java executable: version-manager shims need variables the runner does not forward."""
    if path := os.environ.get('JAVA'):
        return tool(path)
    if mise := shutil.which('mise'):
        found = subprocess.run([mise, 'which', 'java'], capture_output=True, text=True)
        if not found.returncode:
            return found.stdout.strip()
    return tool('java')


def language(argv):
    """The language of the check that a deployment registers, read from its runner command."""
    command = ' '.join(argv)
    if 'formal_native.py' in command:
        mode = argv[2]
        if mode == 'node':
            return 'typescript' if any(arg.endswith('.ts') for arg in argv) else 'javascript'
        if mode == 'junit':
            return 'kotlin' if '/kotlin/' in command else 'java'
        return mode
    return 'tla' if 'tlc_check.py' in command else 'python'


def elapsed_ms(started):
    return round((perf_counter_ns() - started) / 1e6, 3)


class DeploymentCase(unittest.TestCase):
    """One product repository holding only the files that its language needs."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name).resolve()
        self.root = self.temp / 'project'
        self.root.mkdir()
        self.env = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        self.env.pop('FORMAL_CI_JOB_ID', None)
        self.steps, self.registered = [], None
        self.addCleanup(self.record_steps)
        self.command([tool('git'), 'init', '-q'])
        for name in RUNNER:
            self.copy(SCRIPTS / f'{name}.py', f'scripts/{name}.py')
        self.copy(SCRIPTS.parent / SCHEMA, SCHEMA)

    def record_steps(self):
        """Under formal_ci.py, file what this example project cost. It is not a product build."""
        if (target := os.environ.get('FORMAL_CI_FIXTURES')) and self.steps:
            row = {'test': self.id(), 'language': self.registered and language(self.registered),
                   'steps': self.steps}
            with open(target, 'a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')

    def command(self, argv):
        started = perf_counter_ns()
        proc = subprocess.run(argv, cwd=self.root, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=600)
        if (name := Path(argv[0]).stem) != 'git':
            # Only names of absolute paths: they hold user and temporary folders.
            self.steps.append({'step': 'fixture', 'duration_ms': elapsed_ms(started), 'exit_code': proc.returncode,
                               'command': [name, *(Path(arg).name if os.path.isabs(arg) else arg
                                                   for arg in argv[1:])]})
        self.assertEqual(proc.returncode, 0, proc.stdout.decode('utf-8', 'replace'))

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8', newline='\n')

    def copy(self, source, name):
        self.write(name, source.read_text(encoding='utf-8'))

    def mutate(self, name, old, new):
        """Inject one change into the deployed copy and return how to undo it."""
        original = (self.root / name).read_text(encoding='utf-8')
        self.assertEqual(original.count(old), 1, f'{name}: 변형 대상 {old!r}')
        self.write(name, original.replace(old, new))
        return lambda: self.write(name, original)

    def register(self, scope, argv, inputs, policy, *, env=(), tools=(), minimums=None):
        """One rule with one required check, as the runner reads it from formal-coverage.json."""
        self.scope, self.check, self.registered = scope, 'example/AcceptOnce', argv
        row = {'id': 'accept-once', 'source': 'example', 'scenarios': ['example.md:SCN-1'],
               'description': '같은 요청은 한 번만 처리한다.'}
        if scope == 'formal':
            folder = DESIGN
            row.update(coverage='direct', checks=[self.check])
        else:
            folder = 'tests/properties'
            row.update(coverage='none', note='설계 모델 없음',
                       properties={'coverage': 'direct', 'checks': [self.check]})
        self.write('formal-coverage.json', json.dumps({
            'revision': 'tools-v1', 'rules': [row], 'check_policy': {self.check: policy},
            'minimums': {self.check: minimums} if minimums else {}}, ensure_ascii=False))
        self.write(f'{folder}/manifest.json', json.dumps({
            'schema_version': 1, 'inputs': inputs, 'env': list(env), 'tools': list(tools),
            'commands': {self.check: argv}}))

    def verify(self, status):
        """Run the deployed runner and return the check's record and log."""
        started = perf_counter_ns()
        proc = subprocess.run(
            [sys.executable, 'scripts/formal.py', '--scope', self.scope], cwd=self.root, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
        duration = elapsed_ms(started)
        output = proc.stdout.decode('utf-8', 'replace')
        receipt = self.root / f'.work/reports/formal/{self.scope}.json'
        self.assertTrue(receipt.is_file(), output)
        axis = 'results' if self.scope == 'formal' else 'properties'
        item = json.loads(receipt.read_text(encoding='utf-8'))[axis][self.check]
        run = item.get('run', {})
        # The whole runner call, and the native command inside it. A reused result keeps its old time.
        self.steps.append({'step': 'adapter-regression', 'duration_ms': duration,
                           'command_ms': run.get('duration_ms'), 'origin': run.get('origin'),
                           'status': item['status']})
        log = (self.root / item['evidence']).read_text(encoding='utf-8', errors='replace')
        self.assertEqual((item['status'], proc.returncode), (status, CODES[status]), f'{item}\n{output}\n{log}')
        return item, log

    def measured(self, item):
        """The discard count and timings that a generated check recorded, whatever its verdict."""
        workload = item['run']['workload']
        for name in ('rejected', 'setup_ns', 'judge_ns'):
            self.assertIn(name, workload)
            self.assertIs(type(workload[name]), int, name)
            self.assertGreaterEqual(workload[name], 0, name)
        return workload

    def judged(self, item, test_id, *, limit):
        workload = self.measured(item)
        self.assertEqual(workload['rejected'], 0)  # Normal generators build only valid inputs.
        self.assertEqual(workload['sequence_limit'], limit)
        self.assertGreaterEqual(workload['cases'], 50)
        self.assertGreaterEqual(workload['class_hits']['duplicate'], 10)
        self.assertGreater(workload['max_sequence'], 1)
        # The batch is filed under the ID that the real tool reported for the test.
        self.assertEqual(workload['test_cases'], {test_id: workload['cases']})
        self.assertEqual(workload['test_class_hits'], {test_id: workload['class_hits']})
        # Overlapping labels: every immediate retry is also a duplicate, and counts for both.
        self.assertGreaterEqual(workload['class_hits']['duplicate'], workload['class_hits']['retry'])
        return workload


class Deployment(DeploymentCase):
    def test_python_hypothesis(self):
        names = ('ledger.py', 'metering.py', 'hypothesis_sequence.py')
        for name in names:
            self.copy(NATIVE / name, f'tests/native/{name}')
        # The tool selected on PATH holds the pinned Hypothesis, not necessarily the base interpreter.
        self.env['PATH'] = os.pathsep.join((str(Path(sys.executable).parent), self.env['PATH']))
        self.command([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests/native',
                      '-p', 'hypothesis_sequence.py'])
        test = 'SequenceTest.test_accepts_each_key_once'
        self.register(
            'properties', ['python', 'scripts/formal_python.py', 'tests/native/hypothesis_sequence.py'],
            ['scripts/formal_python.py', *(f'tests/native/{name}' for name in names)],
            {'kind': 'generated', 'test_ids': [test],
             'required_test_classes': {test: {'duplicate': 10, 'retry': 5}}}, minimums={'cases': 50})
        item, _ = self.verify('passed')
        self.judged(item, test, limit=8)

        undo = self.mutate('tests/native/ledger.py', 'self._keys.add(key)', 'pass')
        item, log = self.verify('failed')
        self.assertIn('keys=[0, 0]', log)  # Minimal counterexample: the same key twice.
        failed = self.measured(item)
        self.assertGreaterEqual(failed['cases'], 1)
        self.assertGreater(failed['judge_ns'], 0)
        undo()

        # unittest still reports one successful test when the property never judges a case.
        undo = self.mutate('tests/native/hypothesis_sequence.py', 'record.start()',
                           'return\n            record.start()')
        item, _ = self.verify('not_run')
        self.assertIn('cases: 실제 검사 0건', item['reason'])
        undo()

        self.mutate('tests/native/hypothesis_sequence.py', 'LIMIT = 8', 'LIMIT = 1')
        item, _ = self.verify('not_run')
        self.assertIn(f'test_class_hits.{test}.duplicate', item['reason'])

    def test_rust_proptest(self):
        cargo = tool('cargo')
        self.env['CARGO_TARGET_DIR'] = str(self.temp / 'target')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        self.copy(NATIVE / 'sequence.rs', 'tests/sequence.rs')
        self.copy(NATIVE / 'support/mod.rs', 'tests/support/mod.rs')
        self.write('src/lib.rs', '')
        self.write('Cargo.toml', f'''[package]
name = "sequence-example"
version = "0.0.0"
edition = "2021"

[dev-dependencies]
proptest = {{ version = "={PROPTEST}", default-features = false, features = ["std"] }}
serde_json = "={SERDE_JSON}"

[workspace]
''')
        self.command([cargo, 'generate-lockfile'])
        self.command([cargo, 'fetch', '--locked'])
        self.command([cargo, 'test', '--locked', '--test', 'sequence'])
        self.register(
            'properties',
            ['python', 'scripts/formal_native.py', 'rust', '--', 'cargo', 'test', '--locked', '--test', 'sequence'],
            ['scripts/formal_native.py', 'scripts/formal_contract.py', 'Cargo.toml', 'Cargo.lock',
             'src/lib.rs', 'tests/sequence.rs', 'tests/support/mod.rs'],
            {'kind': 'generated', 'test_ids': ['repeated_insert'],
             'required_test_classes': {'repeated_insert': {'duplicate': 10, 'retry': 5}}},
            env=['CARGO_HOME', 'RUSTUP_HOME', 'RUSTUP_TOOLCHAIN', 'CARGO_TARGET_DIR', 'ProgramData',
                 'ProgramFiles', 'ProgramFiles(x86)', 'SystemDrive', 'LOCALAPPDATA', 'APPDATA'],
            tools=['cargo', 'rustc'], minimums={'cases': 50})
        item, _ = self.verify('passed')
        self.judged(item, 'repeated_insert', limit=8)

        # The inserted value is reported as new every time.
        undo = self.mutate('tests/sequence.rs', 'seen.insert(*key) == first', '(seen.insert(*key) || true) == first')
        item, _ = self.verify('failed')
        self.assertRegex(item['replay'], r'seed=41 minimal=\[(\d), \1\]')
        self.assertGreater(self.measured(item)['judge_ns'], 0)
        self.assertEqual(list(item['run']['workload']['test_cases']), ['repeated_insert'])
        undo()

        def discard(unless):
            """Inject a precondition that records its own discards: proptest exposes no reject count."""
            return self.mutate('tests/sequence.rs', 'meter.start();', f'''if !({unless}) {{
            meter.start();
            meter.reject();
            return Err(proptest::test_runner::TestCaseError::reject("injected precondition"));
        }}
        meter.start();''')

        undo = discard('keys.len() > 1')
        item, _ = self.verify('passed')
        self.assertGreater(self.measured(item)['rejected'], 0)
        undo()

        discard('keys.len() > limit')
        item, _ = self.verify('not_run')
        self.assertIn('실제 판정 0건', item['reason'])
        discarded = self.measured(item)
        self.assertGreater(discarded['rejected'], 0)
        self.assertEqual((discarded['cases'], discarded['setup_ns'], discarded['judge_ns']), (0, 0, 0))

    def test_node_fast_check(self):
        node = tool('node')
        self.copy(SCRIPTS / 'formal_native.py', 'scripts/formal_native.py')
        names = ('ledger.mjs', 'metering.mjs', 'ledger.test.mjs')
        for name in names:
            self.copy(NATIVE / name, f'tests/native/{name}')
        self.write('.gitignore', 'node_modules/\n')
        self.command([tool('npm'), 'install', '--prefix', str(self.root), '--save-exact', '--ignore-scripts',
                      '--no-audit', '--no-fund', f'fast-check@{FAST_CHECK}'])
        self.command([node, '--test', 'tests/native/ledger.test.mjs'])
        test = 'tests/native/ledger.test.mjs::accepts each key once'
        self.register(
            'properties',
            ['python', 'scripts/formal_native.py', 'node', '--', 'node', '--test', 'tests/native/ledger.test.mjs'],
            ['scripts/formal_native.py', 'scripts/formal_contract.py', 'package.json', 'package-lock.json',
             *(f'tests/native/{name}' for name in names)],
            {'kind': 'generated', 'test_ids': [test],
             'required_test_classes': {test: {'duplicate': 10, 'retry': 5}}},
            tools=['node'], minimums={'cases': 50})
        item, _ = self.verify('passed')
        self.judged(item, test, limit=8)

        undo = self.mutate('tests/native/ledger.mjs', 'this.#keys.add(key);', '')
        item, _ = self.verify('failed')
        self.assertRegex(item['replay'], r'seed=41 path=\S+ minimal=\[(\d),\1\]')
        self.assertGreater(self.measured(item)['judge_ns'], 0)
        undo()

        def discard(unless):
            """Inject a precondition; the example already reports fast-check's own skip count."""
            undo = self.mutate('tests/native/ledger.test.mjs', 'integer, property }', 'integer, pre, property }')
            self.mutate('tests/native/ledger.test.mjs', 'meter.start();', f'pre({unless});\n    meter.start();')
            return undo

        undo = discard('keys.length > 1')
        item, _ = self.verify('passed')
        self.assertGreater(self.measured(item)['rejected'], 0)
        undo()

        discard('keys.length > limit')
        item, _ = self.verify('not_run')
        self.assertIn('without a verdict', item['reason'])
        discarded = self.measured(item)
        self.assertGreater(discarded['rejected'], 0)
        self.assertEqual((discarded['cases'], discarded['setup_ns'], discarded['judge_ns']), (0, 0, 0))

    def test_tla_tlc(self):
        binary = java()
        self.env['JAVA'] = binary
        self.env['PATH'] = os.pathsep.join((str(Path(binary).parent), self.env['PATH']))
        self.env.setdefault('TLA2TOOLS', str(Path.home() / '.cache/tlaplus/v1.7.4/tla2tools.jar'))
        model, config = f'{DESIGN}/model/Refund.tla', f'{DESIGN}/model/Refund.cfg'
        self.copy(NATIVE / 'Refund.tla', model)
        self.copy(NATIVE / 'Refund.cfg', config)
        self.copy(NATIVE / 'tlc_check.py', 'tests/native/tlc_check.py')
        self.register(
            'formal', ['python', 'tests/native/tlc_check.py', model, config, '--reach', 'reply-lost=reply = "lost"'],
            ['tests/native/tlc_check.py'],
            {'kind': 'model', 'required_states': {'reply-lost': 1},
             'required_predicates': ['AtMostOnce', 'DoneMeansRefunded']}, env=['TLA2TOOLS', 'JAVA'], tools=['java'])
        item, _ = self.verify('passed')
        workload = item['run']['workload']
        # MaxSends = 3: the start, three states per attempt that ends in a lost reply, and one per delivery.
        self.assertEqual((workload['states'], workload['state_hits']), (13, {'reply-lost': 3}))
        self.assertIn('MaxSends = 3', workload['bounds'])
        self.assertEqual(workload['checked_predicates'], ['AtMostOnce', 'DoneMeansRefunded'])

        # Same graph and reach count, but a commented-out invariant is no longer checked.
        undo = self.mutate(config, 'AtMostOnce DoneMeansRefunded', r'DoneMeansRefunded \* AtMostOnce')
        item, log = self.verify('not_run')
        self.assertIn('No error has been found', log)
        self.assertIn('AtMostOnce', item['reason'])
        measured = item['run']['workload']
        self.assertEqual((measured['states'], measured['state_hits']), (13, {'reply-lost': 3}))
        self.assertEqual(measured['checked_predicates'], ['DoneMeansRefunded'])
        undo()

        undo = self.mutate(config, 'Dedupe = TRUE', 'Dedupe = FALSE')
        item, _ = self.verify('failed')
        self.assertIn('Invariant AtMostOnce is violated', item['replay'])
        self.assertRegex(item['replay'], r'reply = "lost"(?s:.)*refunds = 2')
        self.assertGreater(item['run']['workload']['states'], 1)
        undo()

        # TLC itself succeeds on a model in which no request is ever sent.
        undo = self.mutate(config, 'MaxSends = 3', 'MaxSends = 0')
        item, log = self.verify('not_run')
        self.assertIn('No error has been found', log)
        self.assertIn('state_hits.reply-lost', item['reason'])
        undo()

        manifest = f'{DESIGN}/manifest.json'
        for extra, reason in (('reply-lost=reply = \\"sent\\"', '이름 중복'), ('reply-sent', 'NAME=variable = value')):
            undo = self.mutate(manifest, '"--reach", ', f'"--reach", "{extra}", "--reach", ')
            item, _ = self.verify('not_run')
            self.assertIn(reason, item['reason'])
            undo()

        undo = self.mutate(config, 'AtMostOnce DoneMeansRefunded', 'Missing')
        item, _ = self.verify('not_run')
        self.assertIn('TLC 판정 없음', item['reason'])
        undo()

        self.env['TLA2TOOLS'] = str(self.temp / 'absent.jar')
        item, _ = self.verify('not_run')
        self.assertIn('tla2tools.jar 누락', item['reason'])


if __name__ == '__main__':
    unittest.main()
