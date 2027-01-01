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
MODEL = 'tests/formal/order/manifest.json'
ENTRY = 'tests/formal/order/model/check.py'
BASE = 'tests/properties/orders/manifest.json'
EXTRA = 'tests/properties/orders/extended.json'
PYTHON = 'scripts/formal_python.py'
NATIVE = 'scripts/formal_native.py'


class GenerationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(chdir(tmp.name))
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') and k != 'FORMAL_CI_JOB_ID'}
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

    def test_extension_must_reuse_local_base_id_before_generation_or_observation(self):
        self.generate(BASE, '--add', 'limit', sys.executable, PYTHON, ENTRY)
        argv = (sys.executable, '-c', 'open("unexpected", "w").close()')
        self.generate(EXTRA, '--add', 'long', *argv)
        before = Path(EXTRA).read_bytes()
        policy = {'limit': {'kind': 'generated'}}
        rule = {'id': 'amount', 'description': 'amount', 'source': 'orders', 'scenarios': [], 'basis': 'contract',
                'coverage': 'none', 'note': 'no model', 'properties': {'coverage': 'direct', 'checks': ['limit']}}
        formal.INVENTORY.write_text(json.dumps({'revision': 'v1', 'check_policy': policy, 'rules': [rule]}))
        for options in ([], ['--check'], ['--observe'], ['--observe-partial']):
            with self.subTest(options=options):
                self.assertIn('long', self.generate(EXTRA, *options, expected=2))
                self.assertFalse(Path('unexpected').exists())
                self.assertEqual(Path(EXTRA).read_bytes(), before)
        Path(EXTRA).unlink()
        Path('limit.py').write_text('import unittest\nfrom rule import limit\nclass Limit(unittest.TestCase):\n'
                                    '    def test_limit(self): self.assertLessEqual(3, limit)\n')
        self.assertIn('cases', self.generate(EXTRA, '--observe', '--add', 'limit', sys.executable, PYTHON,
                                             'limit.py', expected=2))
        self.assertFalse(Path(EXTRA).exists())

    def test_suite_requires_every_file_even_without_observation(self):
        files = ('tests/a.py', 'tests/b.py')
        Path(files[0]).write_text('import unittest')
        args = ('--add', 'paired', sys.executable, PYTHON, '--no-reuse', '--suite', *files, '--', '--extended')
        self.assertIn(files[1], self.generate(BASE, *args, expected=2))
        self.assertFalse(Path(BASE).exists())
        Path(files[1]).write_text('import unittest')
        self.assertIn('--suite', self.generate(MODEL, *args, expected=2))
        self.generate(BASE, *args)
        self.assertEqual(set(formal.read(Path(BASE))['inputs']), {PYTHON, *files})

    def test_folder_suite_registers_only_the_modules_the_runner_will_execute(self):
        folder = Path('tests/payments')
        (folder / 'nested').mkdir(parents=True)
        for name in ('test_credit.py', 'test_debit.py', 'helper.py', 'nested/test_other.py'):
            (folder / name).write_text('import unittest')
        self.generate(BASE, '--add', 'payments', sys.executable, PYTHON, '--suite', folder.as_posix(),
                      '--modules', '2', '--tests', '5')
        self.assertEqual(set(formal.read(Path(BASE))['inputs']),
                         {PYTHON, 'tests/payments/test_credit.py', 'tests/payments/test_debit.py'})

    def test_no_reuse_keeps_entry_and_arguments_but_cannot_claim_complete_observation(self):
        args = ('--add', 'limit', sys.executable, PYTHON, '--no-reuse')
        self.generate(BASE, *args, expected=2)
        self.generate(BASE, *args, 'missing.py', expected=2)
        Path('model.py').write_text('import sys\nassert sys.argv[1:] == ["region"]\n')
        self.generate(MODEL, *args, 'model.py', 'region')
        self.assertIn('model.py', formal.read(Path(MODEL))['inputs'])
        self.assertIn('입력 관찰 불완전', self.generate(MODEL, '--observe', expected=2))
        self.invoke(formal.main)
        self.assertIn('입력 관찰 불완전', self.invoke(formal.main, '--plan'))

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
        base = measured['base_inputs']
        shared = {'groups': 2, 'group_percent': 100.0, 'commands': 2, 'command_percent': 100.0}
        private = {'groups': 1, 'group_percent': 50.0, 'commands': 1, 'command_percent': 50.0}
        self.assertEqual((base['groups'], base['commands']), (2, 2))
        self.assertEqual(base['owners'], {'rule.py': shared, 'order.txt': private, ENTRY: private})
        top = formal_bench.measure(Path.cwd(), [], top=1)['base_inputs']['top']
        self.assertEqual([(row['groups'], row['commands']) for row in top], [(2, 2)])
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

    def test_benchmark_attributes_only_matching_measured_checks_from_one_report(self):
        Path('refund.txt').write_text('1')
        for name in ('order', 'refund'):
            Path(f'tests/{name}.py').write_text(f'''import unittest
from pathlib import Path
from rule import limit
class Cases(unittest.TestCase):
    def test_amount(self):
        self.assertLessEqual(int(Path("{name}.txt").read_text()), limit)
''')
        self.generate(MODEL, '--observe', '--add', 'design', sys.executable, PYTHON, ENTRY)
        for name in ('order', 'refund'):
            self.generate(f'tests/properties/{name}/manifest.json', '--observe',
                          '--add', name, sys.executable, PYTHON, f'tests/{name}.py')
        self.invoke(formal.main, '--scope', 'properties')
        report = formal.OUTPUT / 'properties.json'
        first = Path('.work/first.json')
        first.write_bytes(report.read_bytes())
        ms = {check: item['run']['duration_ms'] for check, item in formal.read(first)['properties'].items()}
        written = {path: path.read_bytes() for path in Path('.work').rglob('*') if path.is_file()}

        def analyze(source):
            return formal_bench.measure(Path.cwd(), ['rule.py', 'order.txt', 'refund.txt'],
                                        report=source)['base_inputs']

        def cost(**counts):
            return dict(dict(measured=0, ms=None, reused=0, unmatched=0, excluded=0, absent=0), **counts)

        base = analyze(report)
        total = round(ms['order'] + ms['refund'], 3)
        self.assertEqual((base['cost']['measured_ms'], base['cost']['matched']), (total, {'checks': 2, 'ms': total}))
        self.assertEqual({key: row['duration_ms'] for key, row in base['cost']['checks'].items()}, ms)
        self.assertIsNone(base['cost']['checks']['order']['cases'])  # A fixed test is not a generated case.
        # The model also reads rule.py and order.txt, but an implementation batch never measured it.
        self.assertEqual(base['owners']['rule.py']['cost'], cost(measured=2, ms=total, absent=1))
        self.assertEqual(base['owners']['order.txt']['cost'], cost(measured=1, ms=ms['order'], absent=1))
        self.assertEqual(base['owners']['refund.txt']['cost'], cost(measured=1, ms=ms['refund']))
        self.assertEqual(written, {path: path.read_bytes() for path in Path('.work').rglob('*') if path.is_file()})

        Path('refund.txt').write_text('2')
        self.invoke(formal.main, '--scope', 'properties', '--changed')
        base = analyze(report)
        batch = base['cost']
        self.assertEqual((batch['executed'], batch['reused'], batch['excluded']), (1, 0, 1))
        self.assertEqual((batch['target'], batch['selection_percent'], batch['reuse_percent']), (None, 50, None))
        self.assertEqual(batch['elapsed_ms'], formal.read(report)['metrics']['elapsed_ms'])
        self.assertEqual(base['owners']['order.txt']['cost'], cost(excluded=1, absent=1))
        self.assertEqual(base['owners']['rule.py']['cost']['measured'], 1)
        # The older report still describes order, but refund has run again since.
        base = analyze(first)
        self.assertEqual(set(base['cost']['unmatched']), {'refund'})
        self.assertEqual(set(base['cost']['checks']), {'order'})
        self.assertEqual(base['cost']['matched'], {'checks': 1, 'ms': ms['order']})
        self.assertEqual(base['owners']['refund.txt']['cost'], cost(unmatched=1))
        Path('order.txt').write_text('2')
        base = analyze(first)
        self.assertEqual(set(base['cost']['unmatched']), {'order', 'refund'})
        self.assertEqual(base['cost']['checks'], {})
        self.assertEqual((base['cost']['measured_ms'], base['cost']['matched']), (total, {'checks': 0, 'ms': None}))

        self.invoke(formal.main)
        self.invoke(formal.main)
        base = analyze(formal.OUTPUT / 'formal.json')
        self.assertEqual((base['cost']['reused'], base['cost']['measured_ms']), (1, None))
        self.assertEqual((base['cost']['selection_percent'], base['cost']['reuse_percent']), (0, 100))
        self.assertEqual(base['owners']['order.txt']['cost'], cost(reused=1, absent=1))

        with self.assertRaisesRegex(ValueError, 'sample'):
            formal_bench.measure(Path.cwd(), [], sample=1, report=first)
        with self.assertRaisesRegex(ValueError, 'top'):
            formal_bench.measure(Path.cwd(), [], top=0)
        broken = formal.read(first)
        for change in ({'metrics': dict(broken['metrics'], executed=1)}, {'results': broken['properties']},
                       {'properties': {'order': {}}}):
            with self.subTest(change=list(change)):
                Path('.work/broken.json').write_text(json.dumps(dict(broken, **change)))
                with self.assertRaises(ValueError):
                    analyze('.work/broken.json')
        del broken['metrics']
        Path('.work/broken.json').write_text(json.dumps(broken))
        with self.assertRaisesRegex(ValueError, 'metrics'):
            analyze('.work/broken.json')

    def test_native_commands_preserve_arguments_and_infer_tools_without_execution(self):
        Path('tests/order test.mjs').write_text('')
        commands = {'node': ['python', NATIVE, 'node', '--', 'node', '--test', 'tests/order test.mjs'],
                    'rust': ['python', NATIVE, 'rust', '--', 'cargo', 'test', '--test', 'orders'],
                    'go': ['python', NATIVE, 'go', '--', 'go', 'test', './...'],
                    'xml': ['python', NATIVE, 'junit', '--', 'pytest', '--junitxml={report}']}
        Path('export.json').write_text(json.dumps(commands))
        args = (BASE, '--commands', 'export.json', '--input', 'tests')
        self.generate(*args)
        data = formal.read(Path(BASE))
        self.assertEqual(data['commands'], commands)
        self.assertEqual(set(data['tools']), {'node', 'cargo', 'pytest', 'go'})
        self.assertEqual(set(data['inputs']), {'tests', NATIVE})
        self.generate(*args, '--check')
        self.assertFalse(Path('.work').exists())

    @unittest.skipUnless(shutil.which('node'), 'node 없음')
    def test_native_observation_adds_inputs_but_never_enables_reuse(self):
        # This project has only an implementation check, not a model awaiting a manifest.
        shutil.rmtree(Path(MODEL).parent)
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
        identity = ('v1', formal.file_hash(formal.INVENTORY))
        self.assertEqual(formal.current_results(*identity)['properties'], {})
        self.assertEqual(formal.current_results(*identity, explicit=True)['properties']['limit']['status'], 'passed')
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
        path, = (formal.OUTPUT / 'diagnostics').glob('*/counterexamples.json')
        item = formal.read(path)['counterexamples']['limit']
        self.assertEqual(item['status'], 'failed')
        self.assertIn('node --test amount.mjs', item['replay'])
        self.assertIn('ignored.txt', item['reason'])
        self.assertEqual(formal.file_hash(Path(item['evidence'])), item['run']['log_hash'])

    @unittest.skipUnless(shutil.which('node'), 'node 없음')
    def test_changed_selection_needs_reviewed_native_mode_and_live_module_evidence(self):
        shutil.rmtree(Path(MODEL).parent)
        Path('limit.mjs').write_text('export const limit = 4;')
        Path('amount.test.mjs').write_text('''
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import {limit} from './limit.mjs';
test('amount', () => {
    writeFileSync(process.env.FORMAL_READS,
                  JSON.stringify({files:['limit.mjs','amount.test.mjs'],complete:true}));
    assert.ok(limit >= 3);
});
''')
        rule = {'id': 'amount', 'description': 'amount', 'source': 'orders', 'scenarios': [], 'basis': 'contract',
                'coverage': 'not_applicable', 'note': 'implementation', 'properties': {'coverage': 'direct', 'checks': ['limit']}}
        policy = {'kind': 'test'}
        catalog = {'revision': 'v1', 'rules': [rule], 'check_policy': {'limit': policy}}
        formal.INVENTORY.write_text(json.dumps(catalog))
        os.environ['FORMAL_NATIVE_INPUTS'] = 'node'
        self.generate(BASE, '--env', 'FORMAL_NATIVE_INPUTS', '--input', 'limit.mjs',
                      '--add', 'limit', sys.executable, NATIVE, 'node', '--', 'node', '--test', 'amount.test.mjs')
        args = ('--scope', 'properties', '--changed')
        self.invoke(formal.main, *args)
        self.assertIn('입력 관찰 불완전', self.invoke(formal.main, *args, '--plan'))
        policy['native_inputs'] = 'rust'
        formal.INVENTORY.write_text(json.dumps(catalog))
        self.assertIn('native_inputs', self.invoke(formal.main, *args, '--plan', expected=2))
        policy['native_inputs'] = 'node'
        formal.INVENTORY.write_text(json.dumps(catalog))
        self.invoke(formal.main, *args)
        self.assertIn('변경 없음', self.invoke(formal.main, *args))
        self.invoke(formal.main, '--scope', 'required')
        receipt = formal.read(formal.OUTPUT / 'properties.json')
        self.assertEqual(receipt['properties']['limit']['run']['origin'], 'executed')
        Path('limit.mjs').write_text('export const limit = 2;')
        self.invoke(formal.main, *args, expected=1)
        self.assertEqual(formal.read(formal.OUTPUT / 'properties.json')['properties']['limit']['status'], 'failed')

    def test_observation_respects_the_timeout_without_publishing_a_manifest(self):
        rule = {'id': 'amount', 'description': 'amount', 'source': 'orders', 'scenarios': [], 'basis': 'contract',
                'coverage': 'direct', 'checks': ['limit']}
        formal.INVENTORY.write_text(json.dumps({'revision': 'v1', 'rules': [rule],
                                                'check_policy': {'limit': {'kind': 'model', 'timeout_seconds': 1}}}))
        output = self.generate(MODEL, '--observe', '--add', 'limit', sys.executable, '-c',
                               'import threading; threading.Event().wait(30)', expected=2)
        self.assertIn('제한 시간', output)
        self.assertFalse(Path(MODEL).exists())

    def test_generation_refuses_a_second_owner_even_before_the_folder_exists(self):
        self.generate(MODEL, '--add', 'limit', sys.executable, PYTHON, ENTRY)
        for path, check in (('.agents/skills/verify-order/manifest.json', 'other'),
                            ('.agents/skills/verify-other/manifest.json', 'limit'),
                            ('tests/formal/order/model/manifest.json', 'other'),
                            ('tests/formal/manifest.json', 'other'),
                            ('tests/formal/-wrong/manifest.json', 'other')):
            with self.subTest(path=path):
                self.generate(path, '--add', check, 'tool', expected=2)
                self.assertFalse(Path(path).exists())
        self.generate('.agents/skills/verify-other/manifest.json', '--add', 'other', 'tool')
        self.assertIn('verify-other', self.generate('tests/formal/other/manifest.json',
                                                   '--add', 'third', 'tool', expected=2))
        self.assertFalse(Path('tests/formal/other').exists())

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
Path(os.environ['FORMAL_WORKLOAD']).write_text('{"proofs":1,"checked_predicates":["Limit"]}')
""")
        self.assertIn('required_predicates', self.generate(*args, expected=2))
        self.assertFalse(Path(MODEL).exists())
        data['check_policy']['limit']['required_predicates'] = ['Limit']
        formal.INVENTORY.write_text(json.dumps(data))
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
