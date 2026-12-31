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
        for source in (formal.MANIFEST_SCHEMA, PYTHON, NATIVE):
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
                     'scripts/formal_coverage.py', 'scripts/formal_manifest.py'):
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
