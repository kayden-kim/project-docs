# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Exercise generated v1 manifests in isolated work trees, including the actual adapters."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
import formal
import formal_bench
import formal_manifest


ROOT = Path(__file__).resolve().parents[1]
MODEL = '.agents/skills/verify-order/manifest.json'
ENTRY = '.agents/skills/verify-order/check.py'
BASE = 'tests/properties/orders/manifest.json'
EXTRA = 'tests/properties/orders/extended.json'
PYTHON = 'scripts/formal_python.py'
NATIVE = 'scripts/formal_native.py'


class GenerationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(chdir(tmp.name))
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(PYTHONUTF8='1', LIMIT='4')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        subprocess.run(['git', 'init', '-q'], check=True)
        for source in (formal.MANIFEST_SCHEMA, PYTHON, NATIVE, 'scripts/formal_contract.py'):
            path = Path(source)
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, path)
        Path('.gitignore').write_text('/.work/\nignored.txt\n')
        Path('rule.py').write_text('limit = 4\n')
        Path('order.txt').write_text('3')
        Path(ENTRY).parent.mkdir(parents=True)
        Path(ENTRY).write_text('from rule import limit\nfrom pathlib import Path\n'
                               'assert int(Path("order.txt").read_text()) <= limit\n')

    def invoke(self, entry, *argv, expected=0):
        output = StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            code = entry(argv)
        self.assertEqual(code, expected, output.getvalue())
        return output.getvalue()

    def generate(self, *args, expected=0):
        return self.invoke(formal_manifest.main, *args, expected=expected)

    def test_model_observation_is_opt_in_and_separate_from_evidence(self):
        args = (MODEL, '--add', 'limit', sys.executable, PYTHON, ENTRY)
        self.generate(*args)
        self.assertEqual(formal.read(Path(MODEL))['inputs'], [PYTHON])
        self.assertFalse(Path('.work').exists())
        original = Path(MODEL).read_bytes()
        self.generate(MODEL, '--check', '--observe', expected=1)
        self.assertEqual(Path(MODEL).read_bytes(), original)
        self.assertFalse(any(Path('.work/tmp').glob('*')))
        self.generate(MODEL, '--observe')
        self.assertEqual(set(formal.read(Path(MODEL))['inputs']), {PYTHON, 'rule.py', 'order.txt'})
        self.assertFalse(formal.OUTPUT.exists())
        self.invoke(formal.main, '--jobs', '2')
        receipt = (formal.OUTPUT / 'formal.json').read_bytes()
        self.generate(MODEL, '--check', '--observe')
        self.assertEqual((formal.OUTPUT / 'formal.json').read_bytes(), receipt)
        self.assertIn('재사용', self.invoke(formal.main, '--plan'))
        Path('rule.py').write_text('limit = 1\n')
        self.assertIn('rule.py', self.invoke(formal.main, '--plan'))

    def test_commands_export_and_extension_inherit_actual_base_inputs(self):
        Path('tests').mkdir()
        Path('tests/limit.py').write_text('''import os, sys, unittest
from pathlib import Path
from rule import limit
class Cases(unittest.TestCase):
    def test_amount(self):
        self.assertEqual(limit, int(os.environ['LIMIT']))
        self.assertLessEqual(int(Path(sys.argv[1]).read_text()), limit)
''')
        Path('more.txt').write_text('4')
        Path('export.json').write_text(json.dumps({'order/limit': [sys.executable, PYTHON, 'tests/limit.py', 'order.txt']}))
        error = self.generate('--require-inventory', BASE, '--observe', '--env', 'LIMIT', '--commands',
                              'export.json', expected=2)
        self.assertIn('formal-coverage.json', error)
        self.assertFalse(Path(BASE).exists())
        self.generate(BASE, '--observe', '--env', 'LIMIT', '--commands', 'export.json')
        data = formal.read(Path(BASE))
        self.assertEqual(set(data['inputs']), {PYTHON, 'tests/limit.py', 'order.txt', 'rule.py'})
        self.assertEqual(data['env'], ['LIMIT'])
        self.assertNotIn('"4"', Path(BASE).read_text())
        self.generate(EXTRA, '--observe', '--add', 'order/limit', sys.executable, PYTHON, 'tests/limit.py', 'more.txt')
        self.assertEqual(formal.read(Path(EXTRA))['inputs'], ['more.txt'])
        for scope in ('properties', 'properties-extended'):
            self.invoke(formal.main, '--scope', scope, '--jobs', '2')
            receipt = formal.read(formal.OUTPUT / f'{scope}.json')
            self.assertEqual(receipt['properties']['order/limit']['status'], 'passed')
        self.generate(EXTRA, '--check', '--observe')

    def test_import_does_not_silently_remove_existing_checks(self):
        self.generate(MODEL, '--input', 'order.txt', '--tool', 'python', '--env', 'LIMIT',
                      '--add', 'first', sys.executable, PYTHON, ENTRY)
        self.generate(MODEL, '--add', 'second', sys.executable, PYTHON, ENTRY, 'long')
        path = Path(MODEL)
        before = path.read_bytes()
        data = formal.read(path)
        self.assertEqual(list(data['commands']), ['first', 'second'])
        self.assertIn('order.txt', data['inputs'])
        self.assertEqual((data['env'], data['tools']), (['LIMIT'], ['python']))
        Path('export.json').write_text(json.dumps({'first': data['commands']['first']}))
        self.generate(MODEL, '--commands', 'export.json', expected=2)
        self.assertEqual(path.read_bytes(), before)
        Path('export.json').write_text(json.dumps(dict(reversed(data['commands'].items()))))
        self.generate(MODEL, '--check', '--commands', 'export.json', expected=1)
        self.assertEqual(path.read_bytes(), before)

    def test_benchmark_counts_shared_and_private_owners_without_running_commands(self):
        self.generate(MODEL, '--input', 'rule.py', '--add', 'design', sys.executable, PYTHON, ENTRY)
        self.generate(BASE, '--input', 'rule.py', '--input', 'order.txt', '--add', 'impl',
                      sys.executable, '-c', 'open("unexpected", "w").close()')
        Path('ignored.txt').write_text('not an input')
        measured = formal_bench.measure(Path.cwd(), ['rule.py', 'order.txt', ENTRY])
        self.assertEqual(measured['base_inputs'], {'groups': 2, 'commands': 2, 'owners': {
            'rule.py': {'groups': 2, 'commands': 2}, 'order.txt': {'groups': 1, 'commands': 1},
            ENTRY: {'groups': 1, 'commands': 1}}})
        self.assertFalse(Path('unexpected').exists())
        self.assertFalse(formal.OUTPUT.exists())
        self.assertEqual(measured['initial']['hashed_bytes'], measured['repeat']['hashed_bytes'])
        self.assertEqual(measured['initial']['files'], measured['initial']['hashed_files'])
        sample = formal_bench.measure(Path.cwd(), [], 2)
        for run in ('initial', 'repeat'):
            self.assertEqual(sample[run]['files'], measured[run]['files'])
            self.assertEqual(sample[run]['hashed_files'], 2)
            self.assertLess(sample[run]['hashed_bytes'], measured[run]['hashed_bytes'])
        with self.assertRaisesRegex(ValueError, 'sample'):
            formal_bench.measure(Path.cwd(), [], 0)
        with self.assertRaisesRegex(ValueError, 'ignored.txt'):
            formal_bench.measure(Path.cwd(), ['ignored.txt'])

    def test_native_commands_preserve_arguments_and_infer_tools_without_execution(self):
        Path('tests').mkdir()
        Path('tests/order test.mjs').write_text('')
        commands = {'node': ['python', NATIVE, 'node', '--', 'node', '--test', 'tests/order test.mjs'],
                    'rust': ['python', NATIVE, 'rust', '--', 'cargo', 'test', '--test', 'orders'],
                    'xml': ['python', NATIVE, 'junit', '--', 'pytest', '--junitxml={report}']}
        Path('export.json').write_text(json.dumps(commands))
        args = (BASE, '--commands', 'export.json', '--input', 'tests')
        self.generate(*args)
        data = formal.read(Path(BASE))
        self.assertEqual(data['commands'], commands)
        self.assertEqual(set(data['tools']), {'node', 'cargo', 'pytest'})
        self.assertEqual(set(data['inputs']), {'tests', NATIVE})
        self.generate(*args, '--check')
        self.assertFalse(Path('.work').exists())

    @unittest.skipUnless(shutil.which('node'), 'node 없음')
    def test_native_observation_adds_inputs_but_never_enables_reuse(self):
        # This project has only an implementation check, not a model awaiting a manifest.
        shutil.rmtree(Path(ENTRY).parent)
        Path('amount.mjs').write_text('''
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, writeFileSync} from 'node:fs';
import {join} from 'node:path';
test('amount', () => {
    const amount = Number(readFileSync('order.txt', 'utf8'));
    let cases = 0;
    for (let n = 0; n < amount; n++) { assert.equal(n + amount - n, amount); cases++; }
    writeFileSync(join(process.env.FORMAL_PARTS, 'amount.json'), JSON.stringify({
        files: ['order.txt'], workload: {cases, class_hits: {zero: 1}}
    }));
});
''')
        policy = {'kind': 'generated', 'test_ids': ['amount.mjs::amount'], 'required_classes': {'zero': 1}}
        rule = {'id': 'amount', 'description': 'amount', 'source': 'orders', 'scenarios': [], 'basis': 'contract',
                'coverage': 'not_applicable', 'note': 'implementation', 'properties': {'coverage': 'direct', 'checks': ['limit']}}
        formal.INVENTORY.write_text(json.dumps({'revision': 'v1', 'rules': [rule], 'check_policy': {'limit': policy},
                                                'minimums': {'limit': {'cases': 3}}}))
        self.generate(BASE, '--add', 'limit', sys.executable, NATIVE, 'node', '--', 'node', '--test', 'amount.mjs')
        before = Path(BASE).read_bytes()
        self.assertIn('입력 관찰 불완전', self.generate(BASE, '--observe', expected=2))
        self.assertIn('order.txt', self.invoke(formal.main, '--scope', 'properties', expected=2))
        self.generate(BASE, '--observe-partial', '--check', expected=1)
        self.assertEqual(Path(BASE).read_bytes(), before)
        self.assertIn('일부 입력', self.generate(BASE, '--observe-partial'))
        self.assertIn('order.txt', formal.read(Path(BASE))['inputs'])
        self.invoke(formal.main, '--scope', 'properties')
        run = formal.read(formal.OUTPUT / 'properties.json')['properties']['limit']['run']
        self.assertEqual(run['workload'], {'cases': 3, 'class_hits': {'zero': 1}})
        self.assertFalse(run['observed'])
        self.assertEqual(formal.current_results('v1')['properties'], {})
        self.assertEqual(formal.current_results('v1', explicit=True)['properties']['limit']['status'], 'passed')
        Path('order.txt').write_text('2')
        self.assertIn('cases', self.invoke(formal.main, '--scope', 'properties', expected=2))
        self.generate(BASE, '--observe-partial', expected=2)
        Path('order.txt').write_text('3')
        Path('ignored.txt').write_text('4')
        Path('amount.mjs').write_text(Path('amount.mjs').read_text().replace('order.txt', 'ignored.txt'))
        self.assertIn('ignored.txt', self.generate(BASE, '--observe-partial', expected=2))
        Path('amount.mjs').write_text(Path('amount.mjs').read_text().replace('    }));', '    })); assert.fail();'))
        message = self.invoke(formal.main, '--scope', 'properties', expected=2)
        self.assertIn('미등록 입력', message)
        self.assertIn('테스트 1개 실패', message)
        self.assertFalse((formal.OUTPUT / 'properties.json').exists())

    def test_invalid_inputs_and_ambiguous_checks_leave_no_manifest(self):
        self.generate(MODEL, '--add', 'limit', sys.executable, PYTHON, ENTRY)
        Path('export.json').write_text('{"a":["p"],"a":["q"]}')
        for args in [('--commands', 'export.json'), ('--add', 'limit', 'p'),
                     ('--input', 'missing', '--add', 'other', 'p'),
                     ('--input', '../outside', '--add', 'other', 'p'),
                     ('--add', 'other', 'python', PYTHON, 'missing.py'),
                     ('--add', 'other', 'p', '--check'),
                     ('--add', 'other', 'python', NATIVE, 'node')]:
            with self.subTest(args=args):
                self.generate(BASE, *args, expected=2)
                self.assertFalse(Path(BASE).exists())
        self.generate(EXTRA, '--add', 'extended', 'p', expected=2)
        self.generate('../manifest.json', '--add', 'x', 'p', expected=2)
        self.generate('tests/properties/not-a-manifest.json', '--add', 'x', 'p', expected=2)
        self.generate(BASE, '--add', 'another', 'p')
        self.generate('tests/properties/common/manifest.json', '--add', 'duplicate', 'p', expected=2)

    def test_incomplete_failed_or_ignored_reads_never_update_a_manifest(self):
        self.generate(MODEL, '--add', 'limit', sys.executable, PYTHON, ENTRY)
        before = Path(MODEL).read_bytes()
        Path('ignored.txt').write_text('4')
        for body in ('raise SystemExit(1)', 'import subprocess, sys; subprocess.run([sys.executable, "-V"])',
                     'open("ignored.txt").read()'):
            with self.subTest(body=body):
                Path(ENTRY).write_text(body)
                self.generate(MODEL, '--observe', expected=2)
                self.assertFalse(any(Path('.work/tmp').glob('*')))
                self.assertEqual(Path(MODEL).read_bytes(), before)
                self.assertFalse(formal.OUTPUT.exists())

    def test_observation_requires_proof_evidence_even_when_the_command_exits_cleanly(self):
        data = {'revision': 'v1', 'rules': [{'id': 'amount', 'description': 'amount', 'source': 'orders',
                                             'scenarios': [], 'basis': 'contract', 'coverage': 'direct',
                                             'checks': ['limit']}], 'check_policy': {'limit': {'kind': 'proof'}}}
        formal.INVENTORY.write_text(json.dumps(data))
        args = (MODEL, '--observe', '--add', 'limit', sys.executable, PYTHON, ENTRY)
        self.assertIn('proofs', self.generate(*args, expected=2))
        self.assertFalse(Path(MODEL).exists())
        with Path(ENTRY).open('a') as out:
            out.write("""import os
Path(os.environ['FORMAL_WORKLOAD']).write_text('{"proofs":1}')
""")
        self.generate(*args)
        self.assertIn('order.txt', formal.read(Path(MODEL))['inputs'])

    def test_observation_rejects_zero_generated_cases_without_publishing_manifest(self):
        Path('test_limit.py').write_text('''import os, unittest
from pathlib import Path
class Limits(unittest.TestCase):
    def test_limit(self):
        Path(os.environ['FORMAL_WORKLOAD']).write_text('{"cases":0}')
''')
        message = self.generate(BASE, '--observe', '--add', 'limit', sys.executable, PYTHON, 'test_limit.py', expected=2)
        self.assertIn('cases', message)
        self.assertFalse(Path(BASE).exists())

    def test_just_generation_check_and_extended_execution(self):
        for file in ('justfile', 'scripts/formal.py', 'scripts/formal_workspace.py',
                     'scripts/formal_manifest.py'):
            shutil.copyfile(ROOT / file, file)
        Path('test_orders.py').write_text('''import sys, unittest
from pathlib import Path
from rule import limit
class Orders(unittest.TestCase):
    def test_limit(self):
        amount = int(Path('order.txt').read_text())
        self.assertLessEqual(amount + int(sys.argv[1] == 'long'), limit)
''')
        for path in (BASE, EXTRA):
            args = ['just', 'formal-manifest', path, '--observe', '--add', 'orders/check', 'python', PYTHON,
                    'test_orders.py', 'long' if path == EXTRA else 'short']
            subprocess.run(args, check=True)
            subprocess.run(['just', 'formal-manifest', path, '--check'], check=True)
        subprocess.run(['just', 'properties-extended', '--jobs', '2', '--serial', 'orders/check'], check=True)
        receipt = formal.read(formal.OUTPUT / 'properties-extended.json')
        self.assertEqual(receipt['properties']['orders/check']['status'], 'passed')


if __name__ == '__main__':
    unittest.main()
