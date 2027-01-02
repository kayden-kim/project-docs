# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1", "markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Exercise design and implementation selection and current coverage in an isolated Git work tree."""

from contextlib import chdir, closing, redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import py_compile
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier, Lock
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
import formal
import formal_coverage
from test_formal_workspace import ci_checkout


SOURCE = Path(__file__).resolve().parent
A = 'verify-orders'
B = 'verify-balances'
CHECK = '''from pathlib import Path
from tempfile import NamedTemporaryFile
import os
import sys
from product import limit

name = sys.argv[1]
with NamedTemporaryFile('w', dir='.work', prefix='invocation-', delete=False) as log:
    print(name, file=log)
value = int(Path(f'config/{name}.txt').read_text())
print(value)
if value > limit:
    sys.exit(1)
Path(os.environ['FORMAL_WORKLOAD']).write_text('{"states": 1, "checked_predicates": ["Limit"]}')
'''


PROPERTY_CHECK = '''from pathlib import Path
from tempfile import NamedTemporaryFile
import sys
import unittest
from implementation import limit


class Limit(unittest.TestCase):
    def test_limit(self):
        name = sys.argv[1]
        with NamedTemporaryFile('w', dir='.work', prefix='invocation-', delete=False) as log:
            print(name, file=log)
        value = int(Path(f'config/{name}.txt').read_text())
        self.assertLessEqual(value, limit)
'''


class ManifestTest(unittest.TestCase):
    def test_copyable_template_and_minimal_manifest_use_the_same_contract(self):
        validator = formal.manifest_validator()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / 'manifest.json'
            shutil.copyfile(formal.MANIFEST_SCHEMA.with_name('formal-manifest.template.json'), path)
            example = formal.manifest(folder, validator)
            self.assertIn('cancel/retry/RefundOnce', example['commands'])
            minimal = {'schema_version': 1, 'inputs': [], 'commands': {'check': ['verify']}}
            path.write_text(json.dumps(minimal), encoding='utf-8')
            self.assertEqual(formal.manifest(folder, validator), minimal)

    def test_rejects_other_formats_before_resolving_tools(self):
        validator = formal.manifest_validator()
        base = {'schema_version': 1, 'inputs': ['src/orders'], 'commands': {'check': ['verify']}}
        invalid = [
            {key: value for key, value in base.items() if key != missing} for missing in base
        ] + [dict(base, **change) for change in (
            {'schema_version': 2}, {'schema_version': '1'}, {'schema_version': True}, {'extra': []},
            {'inputs': 'src'}, {'inputs': ['../outside']}, {'inputs': ['C:/outside']}, {'inputs': ['']},
            {'commands': {}}, {'commands': {'': ['verify']}}, {'commands': {'check': 'verify --all'}},
            {'commands': {'check': []}}, {'commands': {'check': ['verify', 1]}},
            {'commands': {'check': ['verify', ' ']}}, {'env': {'TOKEN': 'value'}},
            {'env': ['TOKEN=value']}, {'tools': [None]}, {'tools': ['tool ']},
        )]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / 'manifest.json'
            for data in invalid:
                with self.subTest(data=data), self.assertRaisesRegex(ValueError, 'manifest.json'):
                    path.write_text(json.dumps(data), encoding='utf-8')
                    formal.manifest(folder, validator)
            path.write_text('{"schema_version":1,"inputs":[],"commands":{"check":["a"],"check":["b"]}}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '중복 키'):
                formal.manifest(folder, validator)


class FormalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')
                    and k not in ('FORMAL_CI_JOB_ID', 'FORMAL_GUARD_SHA256', 'FORMAL_SCENARIO_RUN', 'FORMAL_MUTATION_RUN')}
        self.env.update(PYTHONUTF8='1', FORMAL_REGION='us')
        self.cmd('git', 'init', '-q')
        (self.root / 'scripts').mkdir()
        schema = self.root / formal.MANIFEST_SCHEMA
        schema.parent.mkdir(parents=True)
        shutil.copyfile(SOURCE.parent / formal.MANIFEST_SCHEMA, schema)
        for file in ('formal.py', 'formal_workspace.py', 'formal_contract.py', 'formal_coverage.py', 'formal_python.py',
                     'formal_guard.py', 'formal_mutations.py', 'formal_verify.py', 'docs_check.py'):
            shutil.copyfile(SOURCE / file, self.root / 'scripts' / file)
        self.put('product.py', 'from rules import limit')
        self.put('rules.py', 'limit = 4')
        self.put('.gitignore', '/.work/\n')
        self.put('README.md', 'Overview')
        self.put('docs/specs/limits.md', """| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1 | 한도 내 허용 |
""")
        self.put('formal-coverage.json', {'revision': 'v1', 'check_policy': {
            k: {'kind': 'model', 'required_predicates': ['Limit']} for k in (A, B)}, 'rules': [
            {'id': 'limit', 'source': 'rules', 'scenarios': ['limits.md:SCN-1'], 'description': 'limit',
             'coverage': 'direct', 'checks': [A, B]}]})
        for group in (A, B):
            self.put(f'config/{group}.txt', '3')
            self.put(self.file(group, 'coverage.json'), {'sync_commit': 'base'})
            self.put(self.file(group, 'check.py'), CHECK)
            self.put(self.file(group, 'manifest.json'), {
                'schema_version': 1,
                'inputs': [f'config/{group}.txt', 'product.py', 'rules.py', 'scripts/formal_python.py'],
                'env': ['FORMAL_REGION'] if group == A else [],
                'commands': {group: [sys.executable, 'scripts/formal_python.py', self.file(group, 'check.py'), group]},
            })

    def file(self, group, name):
        return f'tests/formal/{group.removeprefix("verify-")}/{name}'

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')

    def cmd(self, *argv, expected=0):
        proc = subprocess.run(argv, env=self.env, cwd=self.root, capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        return proc.stdout + proc.stderr

    def invoke(self, entry, argv, expected):
        output = StringIO()
        with chdir(self.root), patch.dict(os.environ, self.env, clear=True), redirect_stdout(output), redirect_stderr(output):
            status = entry(argv)
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def formal(self, *argv, expected=0):
        return self.invoke(formal.main, argv, expected)

    def coverage(self, *argv, expected=0):
        return self.invoke(formal_coverage.main, ('--current', *argv), expected)

    def runs(self, *names):
        # Parallel appends to a shared file can overwrite one another on Windows.
        records = list((self.root / '.work').glob('invocation-*'))
        self.assertCountEqual((path.read_text().strip() for path in records), names)
        for path in records:
            path.unlink()

    def test_moving_a_model_preserves_its_id_but_not_its_old_pass(self):
        source = self.root / '.agents/skills' / A
        destination = self.root / 'tests/formal/orders'
        source.parent.mkdir(parents=True)
        destination.rename(source)
        self.put(source / 'SKILL.md', 'Review orders')
        manifest = formal.read(source / 'manifest.json')
        manifest['commands'][A][2] = f'.agents/skills/{A}/check.py'
        self.put(source / 'manifest.json', manifest)
        self.formal('--skill', A)
        self.runs(A)
        self.formal()
        self.runs(B)
        self.coverage('--strict')

        destination.mkdir()
        for file in ('manifest.json', 'coverage.json', 'check.py'):
            (source / file).rename(destination / file)
        manifest['commands'][A][2] = self.file(A, 'check.py')
        self.put(destination / 'manifest.json', manifest)
        self.coverage('--strict', expected=1)
        self.assertEqual(formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)['missing_results'], [A])
        self.formal()
        self.runs(A)
        self.coverage('--strict')
        (source / 'SKILL.md').unlink()
        self.formal()
        self.runs()
        self.put(source / 'SKILL.md', 'Read the model first')
        self.put(source / 'references/steps.md', 'Check the callers')
        self.formal()
        self.runs()
        manifest['inputs'].append(f'.agents/skills/{A}/references/steps.md')
        self.put(destination / 'manifest.json', manifest)
        self.formal()
        self.runs(A)
        self.put(source / 'references/steps.md', 'Check persisted state')
        self.formal()
        self.runs(A)

    def test_tool_caches_do_not_declare_models_or_hide_incomplete_ones(self):
        self.put('tests/formal/__pycache__/helpers.cpython-313.pyc', 'cache')
        self.put('tests/formal/.pytest_cache/v/cache/nodeids', '[]')
        self.formal('--plan')
        self.put('tests/formal/__pycache__/manifest.json', '{}')
        self.assertIn('__pycache__', self.formal('--plan', expected=2))
        self.runs()

    def test_duplicate_or_incomplete_design_cannot_hide_behind_selection(self):
        self.put(f'.agents/skills/{A}/SKILL.md', 'Read the model')
        self.put(f'.agents/skills/{A}/coverage.json', {'sync_commit': 'base'})
        self.assertIn(A, self.formal('--subsystem', 'balances', '--plan', expected=2))
        self.coverage('--strict', expected=2)
        self.runs()
        shutil.rmtree(self.root / '.agents')
        self.put('tests/formal/refunds/proofs/check.py', CHECK)
        self.assertIn('manifest.json', self.formal('--subsystem', 'balances', '--plan', expected=2))
        self.runs()

    def test_only_changed_inputs_run_and_selection_does_not_clear_other_changes(self):
        self.formal('--plan')
        self.assertFalse((self.root / '.work').exists())
        self.formal()
        self.runs(A, B)
        self.put('README.md', 'More information')
        self.put(self.file(A, 'coverage.json'), {'sync_commit': 'reviewed'})
        self.formal()
        self.runs()
        self.put(f'config/{A}.txt', '2')
        self.assertIn(f'config/{A}.txt', self.formal('--plan'))
        self.runs()
        self.formal('--subsystem', 'balances')
        self.runs(B)
        self.formal()
        self.runs(A)
        self.put(self.file(B, 'check.py'), CHECK + '\nprint(limit)')
        self.formal()
        self.runs(B)
        scratch = self.root / '.work' / 'another-command'
        scratch.mkdir()
        self.env.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
        self.formal()
        self.runs()
        self.env['FORMAL_REGION'] = 'eu'
        self.formal()
        self.runs(A)
        self.put('rules.py', 'limit = 5')
        self.formal()
        self.runs(A, B)
        self.formal('--fresh')
        self.runs(A, B)
        self.formal('--skill', 'verify-unknown', expected=2)
        self.assertEqual(json.loads((self.root / self.file(A, 'coverage.json')).read_text()), {'sync_commit': 'reviewed'})

    def test_unknown_changes_and_missing_manifest_never_silently_skip(self):
        self.formal()
        self.runs(A, B)
        path = self.root / 'new_entry.py'
        self.put(path, 'from product import limit')
        self.assertIn('미분류 new_entry.py', self.formal())
        self.runs(A, B)
        path.rename(self.root / 'moved.py')
        self.formal()
        self.runs(A, B)
        (self.root / 'moved.py').unlink()
        self.formal()
        self.runs(A, B)
        (self.root / self.file(A, 'manifest.json')).unlink()
        self.assertIn('manifest.json', self.formal(expected=2))
        self.runs(B)
        self.coverage(expected=2)

    def test_declaring_an_unclassified_file_reruns_the_others_only_if_it_also_changed(self):
        manifest = self.root / self.file(A, 'manifest.json')
        data = json.loads(manifest.read_text(encoding='utf-8'))
        for name, edited, expected in (('same.py', False, (A,)), ('edited.py', True, (A, B))):
            with self.subTest(name=name):
                self.put(name, 'before')
                self.formal()
                self.runs(A, B)
                data['inputs'].append(name)
                self.put(manifest, data)
                if edited:
                    self.put(name, 'after')
                self.formal()
                self.runs(*expected)

    def test_a_record_of_another_runner_version_is_rerun(self):
        self.formal()
        self.runs(A, B)
        path = self.root / f'.work/reports/formal/{A}/last.json'
        record = json.loads(path.read_text(encoding='utf-8'))['record']
        record['inputs'].update({'실행기': 'older', '미분류 경로': 'one digest for all'})
        self.put(path, {'record': record, 'digest': formal.digest(record)})
        self.assertIn(f'실행 {A}: 실행기', self.formal())
        self.runs(A)

    def test_schema_change_invalidates_every_skill_even_if_one_declares_it(self):
        path = self.root / self.file(A, 'manifest.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['inputs'].append(formal.MANIFEST_SCHEMA.as_posix())
        self.put(path, data)
        self.formal()
        self.runs(A, B)
        self.coverage('--strict')
        schema = self.root / formal.MANIFEST_SCHEMA
        definition = json.loads(schema.read_text(encoding='utf-8'))
        definition['properties']['inputs']['minItems'] = 1
        self.put(schema, definition)
        self.coverage('--strict', expected=1)
        summary = self.root / '.work/reports/formal-coverage/summary.json'
        self.assertCountEqual(json.loads(summary.read_bytes())['missing_results'], [A, B])
        self.formal()
        self.runs(A, B)

    def test_incompatible_version_blocks_execution_and_cached_coverage(self):
        self.formal()
        self.runs(A, B)
        path = self.root / self.file(A, 'manifest.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['schema_version'] = 2
        self.put(path, data)
        self.assertIn('schema_version', self.formal('--plan', expected=2))
        self.coverage('--strict', expected=2)
        self.runs()
        self.formal(expected=2)
        self.runs(B)

    def test_undeclared_runtime_input_fails_even_when_owned_by_another_skill(self):
        self.put(self.file(A, 'check.py'), CHECK + f"\nPath('config/{B}.txt').read_text()")
        self.assertIn(f'config/{B}.txt', self.formal(expected=2))
        self.runs(A, B)
        self.formal(expected=2)
        self.runs(A)
        self.coverage('--strict', expected=1)

    def test_invalid_traces_keep_parallel_failures_only_as_diagnostics(self):
        for name, other in ((A, B), (B, A)):
            self.put(f'config/{name}.txt', '9')
            self.put(self.file(name, 'check.py'), CHECK.replace('print(value)', f'''
Path("config/{other}.txt").read_text()
print(name, value, limit)'''))
        self.formal('--jobs', '2', expected=2)
        self.runs(A, B)
        root = self.root / formal.OUTPUT
        self.assertFalse((root / 'formal.json').exists())
        path, = (root / 'diagnostics').glob('*/counterexamples.json')
        report = formal.read(path)
        self.assertEqual(report['inventory_hash'], formal.file_hash(self.root / formal.INVENTORY))
        self.assertEqual(set(report['counterexamples']), {A, B})
        for name in (A, B):
            self.assertFalse((root / name / 'last.json').exists())
            item = report['counterexamples'][name]
            self.assertEqual((item['status'], item['run']['origin']), ('failed', 'diagnostic'))
            self.assertIn('미등록 입력', item['reason'])
            self.assertEqual(item['run']['id'], path.parent.name)
            self.put(self.file(name, 'check.py'), CHECK)
            self.put(f'config/{name}.txt', '3')
        self.invoke(formal_coverage.main, ['--results', str(path)], 2)
        self.coverage('--strict', expected=1)
        self.assertFalse(formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)['results'])
        self.formal()
        self.runs(A, B)
        for name, item in report['counterexamples'].items():
            log = self.root / item['evidence']
            self.assertEqual(formal.file_hash(log), item['run']['log_hash'])
            self.assertIn(f'{name} 9 4', log.read_text())

    def test_changed_input_during_a_counterexample_cannot_publish_evidence(self):
        self.put(f'config/{A}.txt', '9')
        self.put(self.file(A, 'check.py'), CHECK.replace('print(value)', f'Path("config/{A}.txt").write_text("3")'))
        self.formal('--skill', A, expected=2)
        root = self.root / formal.OUTPUT
        path, = (root / 'diagnostics').glob('*/counterexamples.json')
        report = formal.read(path)
        self.assertIn('입력이 바뀌었습니다', report['errors']['recheck'])
        self.assertEqual(report['counterexamples'][A]['status'], 'failed')
        self.assertFalse((root / 'formal.json').exists())
        self.assertFalse((root / A / 'last.json').exists())

    def test_unobserved_execution_and_damaged_evidence_are_not_reused(self):
        path = self.root / self.file(A, 'manifest.json')
        data = json.loads(path.read_text())
        data['commands'][A] = [sys.executable, '-c', 'print(42)']
        self.put(path, data)
        self.assertIn('결과 수집 오류', self.formal('--jobs', '2', expected=2))
        self.assertIn(f'실행 {A}', self.formal('--plan'))
        self.coverage('--strict', expected=1)
        self.put(f'.work/reports/formal/{B}/1.log', 'broken')
        self.formal(expected=2)
        self.runs(B, B)
        self.put(f'.work/reports/formal/{B}/last.json', '{')
        self.formal(expected=2)
        self.runs(B)

    def test_directory_queries_rerun_only_the_model_that_lists_inputs(self):
        self.formal()
        self.runs(A, B)
        for query in ('os.listdir("config")', '[entry.name for entry in os.scandir("config")]'):
            with self.subTest(query=query):
                self.put(self.file(A, 'check.py'), CHECK + f'\nassert name + ".txt" in {query}\n')
                self.formal()
                self.runs(A)
                self.assertIn('입력 관찰 불완전', self.formal())
                self.runs(A)
                self.coverage('--strict', expected=1)
                self.invoke(formal_coverage.main, ('--strict', '--results', '.work/reports/formal/formal.json'), 0)

    def test_no_reuse_rechecks_existence_and_still_rejects_undeclared_reads(self):
        self.property_suite()
        path = 'tests/properties/manifest.json'
        data = formal.read(self.root / path)
        data['commands']['orders/limit'].insert(2, '--no-reuse')
        self.put(path, data)
        source = 'tests/properties/check.py'
        self.put(source, PROPERTY_CHECK + '        self.assertTrue(Path("README.md").exists())\n')
        self.formal('--scope', 'properties')
        self.runs('native')
        # README is not a declared or unclassified input. The command must still run.
        (self.root / 'README.md').unlink()
        self.formal('--scope', 'properties', '--changed', expected=1)
        self.runs('native')
        self.put(source, PROPERTY_CHECK + '        Path("rules.py").read_text()\n')
        self.assertIn('미등록 입력: rules.py', self.formal('--scope', 'properties', expected=2))

    def test_timestamp_valid_bytecode_cannot_hide_a_changed_limit(self):
        self.property_suite()
        self.put('.gitignore', '/.work/\n__pycache__/\n')
        self.put(self.file(A, 'check.py'), CHECK.replace('print(value)', 'print(f"requested={value} limit={limit}")'))
        for name in ('rules', 'implementation'):
            source = self.root / f'{name}.py'
            cache = self.root / '__pycache__' / f'{name}.{sys.implementation.cache_tag}.pyc'
            stamp = source.stat().st_mtime_ns
            py_compile.compile(str(source), cfile=str(cache), doraise=True, optimize=0,
                               invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
            source.write_text('limit = 2', encoding='utf-8')  # same length as cached limit = 4
            os.utime(source, ns=(stamp, stamp))
        self.formal('--jobs', '2', expected=1)
        self.formal('--scope', 'properties', expected=1)
        self.coverage('--strict', expected=1)
        summary = formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)
        for axis in (summary, summary['properties']):
            self.assertEqual(axis['rules']['limit']['status'], 'failed')
        model = summary['results'][A]
        native = summary['properties']['results']['orders/limit']
        self.assertIn('requested=3 limit=2', (self.root / model['evidence']).read_text())
        self.assertIn('3 not less than or equal to 2', (self.root / native['evidence']).read_text())
        self.runs(A, B, 'native')

    def test_mid_run_catalog_edit_invalidates_receipt_even_with_identical_policy(self):
        self.put(self.file(A, 'check.py'), CHECK + """
with Path('formal-coverage.json').open('a') as output:
    output.write(' ')
""")
        self.assertIn('입력이 바뀌었습니다', self.formal(expected=2))
        self.assertFalse((self.root / formal.OUTPUT / 'formal.json').exists())

    def test_mid_run_edit_invalidates_results(self):
        self.put(self.file(A, 'check.py'), CHECK + "\nPath('rules.py').write_text('limit = 8')")
        self.assertIn('입력이 바뀌었습니다', self.formal(expected=2))
        self.coverage('--strict', expected=1)
        self.runs(A, B)
        self.formal()
        self.runs(A, B)

    def test_coverage_distinguishes_stale_evidence_and_counterexamples_without_running(self):
        self.formal()
        self.runs(A, B)
        self.coverage('--strict')
        summary = self.root / '.work/reports/formal-coverage/summary.json'
        original = summary.read_bytes()
        self.coverage('--check', '--strict')
        self.put(f'config/{A}.txt', '9')
        self.coverage('--check', expected=1)
        self.assertEqual(summary.read_bytes(), original)
        self.coverage('--strict', expected=1)
        self.assertEqual(json.loads(summary.read_bytes())['missing_results'], [A])
        self.runs()
        self.formal(expected=1)
        self.runs(A)
        self.coverage('--strict', expected=1)
        self.assertEqual(json.loads(summary.read_bytes())['rules']['limit']['status'], 'failed')
        self.formal(expected=1)
        self.runs(A)
        self.put(f'config/{A}.txt', '3')
        self.formal()
        self.runs(A)
        self.coverage('--strict')

    def test_forced_failure_supersedes_a_pass_for_identical_inputs(self):
        self.put(self.file(A, 'check.py'), CHECK + "\nif Path('.work/interrupt').exists(): sys.exit(2)")
        self.formal()
        self.runs(A, B)
        self.put('.work/interrupt', '')
        self.formal('--skill', A, expected=2)
        self.runs(A)
        self.coverage('--strict', expected=1)
        (self.root / '.work/interrupt').unlink()
        self.formal()
        self.runs(A)

    def property_suite(self):
        key = 'orders/limit'
        self.put('implementation.py', 'limit = 4')
        self.put('tests/properties/check.py', PROPERTY_CHECK)
        self.put('config/native.txt', '3')
        self.put('config/extended.txt', '5')
        for profile, name in [('manifest', 'native'), ('extended', 'extended')]:
            self.put(f'tests/properties/{profile}.json', {
                'schema_version': 1,
                'inputs': ['implementation.py', f'config/{name}.txt', 'scripts/formal_python.py', 'tests/properties/check.py'],
                'commands': {key: [sys.executable, 'scripts/formal_python.py', 'tests/properties/check.py', name]},
            })
        data = json.loads((self.root / 'formal-coverage.json').read_bytes())
        data['rules'][0]['properties'] = {'coverage': 'direct', 'checks': [key]}
        data['check_policy'][key] = {'kind': 'test'}
        self.put('formal-coverage.json', data)

    def test_native_changes_do_not_recheck_models_or_borrow_their_verdicts(self):
        self.property_suite()
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        self.cmd('just', 'formal')
        self.runs(A, B)
        self.cmd('just', 'formal-coverage', '--current', '--strict', expected=1)
        self.cmd('just', 'properties')
        self.cmd('just', 'properties')
        self.runs('native', 'native')
        extra = self.root / 'tests/properties/extended.json'
        extended = json.loads(extra.read_bytes())
        self.put('tests/properties/long.txt', '5')
        extended['inputs'].append('tests/properties/long.txt')
        self.put(extra, extended)
        self.cmd('just', 'formal-coverage', '--current', '--strict')
        self.put('tests/properties/long.txt', '6')
        self.cmd('just', 'formal-coverage', '--current', '--strict')
        self.cmd('just', 'properties-extended', expected=1)
        self.runs('extended')
        self.cmd('just', 'formal-coverage', '--current', '--strict')
        self.put('implementation.py', 'limit = 2')
        self.cmd('just', 'formal')
        self.runs()
        self.cmd('just', 'formal-coverage', '--current', '--strict', expected=1)
        self.cmd('just', 'properties', expected=1)
        self.runs('native')
        self.cmd('just', 'formal-coverage', '--current', '--strict', expected=1)
        summary = json.loads((self.root / '.work/reports/formal-coverage/summary.json').read_bytes())
        self.assertEqual(summary['rules']['limit']['status'], 'passed')
        self.assertEqual(summary['properties']['rules']['limit']['status'], 'failed')
        self.put('implementation.py', 'limit = 4')
        self.cmd('just', 'properties')
        self.put('config/' + A + '.txt', '5')
        self.cmd('just', 'formal', expected=1)
        self.runs('native', A)
        self.cmd('just', 'formal-coverage', '--current', '--strict', expected=1)
        summary = json.loads((self.root / '.work/reports/formal-coverage/summary.json').read_bytes())
        self.assertEqual(summary['properties']['rules']['limit']['status'], 'passed')
        self.assertEqual(summary['rules']['limit']['status'], 'failed')

    def test_extended_requires_both_manifests_and_runs_only_extended_commands(self):
        self.property_suite()
        base = self.root / 'tests/properties/manifest.json'
        extra = base.with_name('extended.json')
        original = base.read_bytes()
        base.unlink()
        self.formal('--scope', 'properties-extended', expected=2)
        base.write_bytes(original)
        extra_data = json.loads(extra.read_bytes())
        extra.unlink()
        self.formal('--scope', 'properties-extended', expected=2)
        self.runs()
        extra_data['inputs'] = ['config/extended.txt']
        self.put(extra, extra_data)
        self.put('config/extended.txt', '2')
        self.formal('--scope', 'properties-extended')
        self.runs('extended')

    def test_adopted_extension_cannot_borrow_another_groups_policy_or_skip_measurement(self):
        self.property_suite()
        path = 'tests/properties/extended.json'
        extra = formal.read(self.root / path)
        argv = extra['commands']['orders/limit']
        self.put('config/extended.txt', '3')
        other = formal.read(self.root / 'tests/properties/manifest.json')
        other['commands'] = {'other/limit': [*argv[:-1], 'native', 'other']}
        self.put('tests/properties/other/manifest.json', other)
        data = formal.read(self.root / formal.INVENTORY)
        data['rules'][0]['properties']['checks'].append('other/limit')
        data['check_policy'].update({'orders/limit': {'kind': 'generated'}, 'other/limit': {'kind': 'test'}})
        self.put(formal.INVENTORY, data)
        args = ('--scope', 'properties-extended')
        for key in ('orders/limit-long', 'other/limit'):
            with self.subTest(key=key):
                self.put(path, dict(extra, commands={key: argv}))
                self.assertIn(key, self.formal(*args, '--plan', expected=2))
                self.assertIn(key, self.formal(*args, expected=2))
                self.runs()
        self.put(path, extra)
        self.assertIn('cases', self.formal(*args, expected=2))
        self.runs('extended')

    def test_folder_suite_cannot_keep_a_pass_after_gaining_an_unregistered_module(self):
        passing = 'import unittest\nclass Rule(unittest.TestCase):\n    def test_rule(self):\n        pass\n'
        modules = ['tests/suite/test_a.py', 'tests/suite/test_b.py']
        for module in modules:
            self.put(module, passing)
        key = 'orders/limit'
        command = [sys.executable, 'scripts/formal_python.py', '--suite', 'tests/suite', '--modules', '2', '--tests', '2']
        manifest = {'schema_version': 1, 'commands': {key: command},
                    'inputs': ['scripts/formal_python.py', 'scripts/formal_contract.py', *modules]}
        self.put('tests/properties/manifest.json', manifest)
        data = formal.read(self.root / formal.INVENTORY)
        data['rules'][0]['properties'] = {'coverage': 'direct', 'checks': [key]}
        data['check_policy'][key] = {'kind': 'test'}
        self.put(formal.INVENTORY, data)
        self.formal('--scope', 'properties')
        self.assertIn('변경 없음', self.formal('--scope', 'properties', '--changed'))
        # Classified by another group, so no unclassified change reruns this check.
        added = 'tests/suite/test_c.py'
        self.put(added, passing)
        design = formal.read(self.root / self.file(A, 'manifest.json'))
        design['inputs'].append(added)
        self.put(self.file(A, 'manifest.json'), design)
        self.assertIn(added, self.formal('--scope', 'properties', '--changed', expected=2))
        manifest['inputs'].append(added)
        self.put('tests/properties/manifest.json', manifest)
        self.formal('--scope', 'properties', '--changed', expected=2)
        item = formal.read(self.root / formal.OUTPUT / 'properties.json')['properties'][key]
        self.assertEqual(item['status'], 'not_run')
        command[5], command[7] = '3', '3'
        self.put('tests/properties/manifest.json', manifest)
        self.formal('--scope', 'properties')

    def test_missing_and_duplicate_property_commands_cannot_pass(self):
        self.formal('--scope', 'properties', expected=2)
        self.property_suite()
        path = self.root / 'tests/properties/manifest.json'
        data = json.loads(path.read_bytes())
        data['commands']['duplicate'] = data['commands']['orders/limit']
        self.put(path, data)
        self.formal('--scope', 'properties', expected=2)
        self.coverage(expected=2)
        self.runs()

    def test_runner_binds_batches_to_the_actual_checkout_and_ci_attempt(self):
        ci = ci_checkout(self.root, self.env)
        self.formal()
        receipt = self.root / formal.OUTPUT / 'formal.json'
        self.assertEqual(formal.read(receipt)['ci'], ci)
        self.coverage('--strict')
        self.env['FORMAL_CI_JOB_ID'] = 'next-attempt'
        self.assertIn('CI 작업', self.coverage('--strict', expected=2))
        self.formal()
        self.coverage('--strict')
        self.assertEqual(formal.read(receipt)['ci']['job_id'], 'next-attempt')

    def test_receipts_preserve_revision_and_distinguish_execution_reuse_and_previous(self):
        self.formal()
        first = formal.read(self.root / '.work/reports/formal/formal.json')['results'][A]
        self.assertEqual(first['run']['origin'], 'executed')
        self.assertEqual(first['run']['revision'], 'v1')
        self.assertEqual(first['run']['log_hash'], formal.file_hash(self.root / first['evidence']))
        self.formal()
        self.coverage('--strict')
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        reused = formal.read(summary)['results'][A]['run']
        self.assertEqual(reused, {**first['run'], 'origin': 'reused'})
        self.formal('--skill', B)
        self.coverage()
        run = formal.read(summary)['results']
        self.assertEqual(run[A]['run']['origin'], 'previous')
        self.assertEqual(run[B]['run']['origin'], 'executed')
        self.assertNotEqual(run[B]['run']['id'], first['run']['id'])
        inventory = formal.read(self.root / 'formal-coverage.json')
        self.put('formal-coverage.json', dict(inventory, revision='v2'))
        self.coverage('--strict', expected=1)
        self.assertCountEqual(formal.read(summary)['missing_results'], [A, B])
        self.runs(A, B, B)
        self.formal()
        self.runs()
        self.coverage('--strict')
        adopted = formal.read(summary)['results'][A]['run']
        self.assertEqual(adopted, dict(first['run'], origin='reused', revision='v2', source_revision='v1'))
        self.invoke(formal_coverage.main, ('--results', '.work/reports/formal/formal.json', '--strict'), 0)
        self.put('.work/stale.json', {'revision': 'v1', 'results': {A: first}})
        self.invoke(formal_coverage.main, ('--results', '.work/stale.json'), 2)
        self.formal('--fresh')
        self.runs(A, B)
        self.coverage('--strict')
        self.assertNotIn('source_revision', formal.read(summary)['results'][A]['run'])

    def test_catalog_change_only_rechecks_the_affected_command_within_a_model(self):
        self.property_suite()
        path = self.file(A, 'manifest.json')
        manifest = formal.read(self.root / path)
        manifest['commands']['retry'] = [*manifest['commands'][A], 'retry']
        self.put(path, manifest)
        data = formal.read(self.root / formal.INVENTORY)
        data['rules'].append({'id': 'retry', 'source': 'orders', 'scenarios': ['limits.md:SCN-1'],
                              'description': 'retry once', 'coverage': 'direct', 'checks': ['retry']})
        data['check_policy']['retry'] = {'kind': 'model'}
        self.put(formal.INVENTORY, data)
        self.formal()
        self.formal('--scope', 'properties')
        self.runs(A, A, B, 'native')
        receipt = self.root / formal.OUTPUT / 'formal.json'
        original = formal.read(receipt)['results']
        data['revision'] = 'v2'
        data['rules'][1]['description'] = 'retry after commit'
        self.put(formal.INVENTORY, data)
        self.assertIn('retry', self.formal('--plan'))
        self.formal('--jobs', '2')
        self.runs(A)
        batch = formal.read(receipt)
        self.assertEqual((batch['metrics']['executed'], batch['metrics']['reused']), (1, 2))
        for key in (A, B):
            self.assertEqual(batch['results'][key]['run'],
                             dict(original[key]['run'], origin='reused', revision='v2', source_revision='v1'))
        retry = batch['results']['retry']
        self.assertEqual((retry['run']['origin'], retry['evidence']), ('executed', original['retry']['evidence']))
        self.assertNotEqual(retry['run']['input_hash'], original['retry']['run']['input_hash'])
        self.assertIn('변경 없음', self.formal('--scope', 'properties', '--changed'))
        self.coverage('--strict', expected=1)
        self.formal('--scope', 'properties')
        self.coverage('--strict')
        self.formal()
        self.runs('native')
        data['rules'][1]['description'] = 'retry twice'
        self.put(formal.INVENTORY, data)
        self.coverage('--strict', expected=1)
        stale = formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)
        self.assertCountEqual(stale['missing_results'], [A, B, 'retry'])
        self.assertEqual(stale['properties']['missing_results'], ['orders/limit'])
        self.formal()
        self.runs(A)
        self.coverage('--strict', expected=1)
        self.formal('--scope', 'properties')
        self.runs('native')
        self.coverage('--strict')
        self.put(f'config/{A}.txt', '2')
        self.formal()
        self.runs(A, A)

    def test_adopted_inventory_is_required_even_for_plans_and_extended_runs(self):
        self.property_suite()
        for scope in ('formal', 'properties', 'properties-extended'):
            self.formal('--scope', scope, '--require-inventory', '--plan')
        (self.root / formal.INVENTORY).unlink()
        for scope in ('formal', 'properties', 'properties-extended'):
            for options in (['--plan'], []):
                with self.subTest(scope=scope, options=options):
                    message = self.formal('--scope', scope, '--require-inventory', *options, expected=2)
                    self.assertIn('formal-coverage.json', message)
        self.runs()

    def test_risk_state_and_class_hits_are_required_independently_of_totals(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        key = 'orders/limit'
        data['check_policy'][A]['required_states'] = {'at_limit': 1}
        data['check_policy'][key] = {'kind': 'generated', 'required_classes': {'at_limit': 1}}
        self.put(formal.INVENTORY, data)
        self.assertIn('state_hits.at_limit', self.formal(expected=2))
        self.put(self.file(A, 'check.py'), CHECK + '''
import json
Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps(
    {'states': 1, 'state_hits': {'at_limit': int(value == limit)}, 'checked_predicates': ['Limit']}))
''')
        self.put('tests/properties/check.py', PROPERTY_CHECK + '''
        import os, json
        hits = 0
        for amount in range(1, value + 1):
            self.assertLessEqual(amount, limit)
            hits += amount == limit
        Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps(
            {'cases': value, 'class_hits': {'at_limit': hits}}))
''')
        self.assertIn('state_hits.at_limit', self.formal(expected=2))
        self.assertIn('class_hits.at_limit', self.formal('--scope', 'properties', expected=2))
        self.coverage('--strict', expected=1)
        self.put(f'config/{A}.txt', '4')
        self.put('config/native.txt', '4')
        self.formal()
        self.formal('--scope', 'properties')
        self.coverage('--strict')
        data['check_policy'][key]['required_classes']['at_limit'] = 2
        self.put(formal.INVENTORY, data)
        self.assertIn('class_hits.at_limit', self.formal('--scope', 'properties', '--changed', expected=2))
        self.put('config/native.txt', '5')
        self.formal('--scope', 'properties', expected=1)
        self.assertEqual(formal.read(self.root / formal.OUTPUT / 'properties.json')['properties'][key]['status'], 'failed')

    def test_group_selection_shared_changes_and_unknown_inputs(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        self.put('implementation.py', 'limit = 4')
        self.put('tests/properties/check.py', PROPERTY_CHECK)
        for key in ('orders', 'inventory'):
            self.put(f'config/{key}.txt', '2')
            self.put(f'tests/properties/{key}/manifest.json', {
                'schema_version': 1,
                'inputs': ['scripts/formal_python.py', 'implementation.py', 'tests/properties/check.py', f'config/{key}.txt'],
                'commands': {key: [sys.executable, 'scripts/formal_python.py', 'tests/properties/check.py', key]}})
        data = formal.read(self.root / 'formal-coverage.json')
        data['rules'][0]['properties'] = {'coverage': 'direct', 'checks': ['orders', 'inventory']}
        data['check_policy'].update({key: {'kind': 'test', 'test_ids': ['Limit.test_limit']}
                                     for key in ('orders', 'inventory')})
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        self.put('formal-coverage.json', data)
        self.cmd('just', 'properties', '--changed', '--plan', '--jobs', '2', '--serial', 'inventory')
        self.cmd('just', 'properties', '--subsystem', 'inventory', '--plan')
        self.assertFalse((self.root / '.work').exists())
        # Compare runs in one environment: just's uvx prepends a different tool directory to PATH.
        self.formal()
        self.runs(A, B)
        self.formal('--scope', 'properties', '--changed')
        self.runs('orders', 'inventory')
        self.coverage('--strict')
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        summary.rename(self.root / '.work/baseline.json')
        self.assertIn('변경 없음', self.formal('--scope', 'properties', '--changed'))
        self.runs()
        receipt = self.root / '.work/reports/formal/properties.json'
        self.assertEqual(formal.read(receipt)['selection'], {'mode': 'no_changes', 'groups': []})
        self.coverage('--strict', expected=1)
        self.assertEqual(formal.read(summary)['properties']['rules']['limit']['status'], 'not_run')
        self.formal('--scope', 'properties', '--subsystem', 'inventory')
        self.runs('inventory')
        self.assertEqual(set(formal.read(receipt)['properties']), {'inventory'})
        self.coverage('--strict', expected=1)
        self.assertEqual(formal.read(summary)['properties']['missing_results'], ['orders'])
        self.coverage('--guard', '.work/baseline.json', expected=1)
        self.assertIn('orders=previous', formal.read(summary)['regressions'][0])
        self.put('config/orders.txt', '9')
        self.formal('--scope', 'properties', '--changed', expected=1)
        self.runs('orders')
        self.assertEqual(formal.read(receipt)['properties']['orders']['status'], 'failed')
        self.formal('--scope', 'properties', '--changed', expected=1)
        self.runs('orders')
        self.put('implementation.py', 'limit = 10')
        self.formal('--scope', 'properties', '--changed')
        self.runs('orders', 'inventory')
        self.put('new_entry.py', 'from implementation import limit')
        self.formal('--scope', 'properties', '--changed')
        self.runs('orders', 'inventory')
        self.formal('--scope', 'properties', '--subsystem', 'unknown', expected=2)
        self.formal('--scope', 'properties-extended', '--subsystem', 'orders', expected=2)
        self.runs()

    def test_unregistered_property_file_blocks_selection_until_owned(self):
        self.property_suite()
        self.formal('--scope', 'properties')
        self.runs('native')
        orphan = 'tests/properties/orders/retry.py'
        self.put(orphan, 'from implementation import limit')
        for args in (('--changed', '--plan'), ('--changed',), ()):
            self.assertIn(orphan, self.formal('--scope', 'properties', *args, expected=2))
        self.assertIn(orphan, self.coverage('--strict', expected=2))
        self.runs()
        path = self.root / 'tests/properties/manifest.json'
        data = formal.read(path)
        data['inputs'].append('tests/properties/orders')
        self.put(path, data)
        self.formal('--scope', 'properties', '--changed')
        self.runs('native')
        self.assertIn('변경 없음', self.formal('--scope', 'properties', '--changed'))

    def test_catalog_catches_disappearing_groups_outside_the_property_folder(self):
        self.property_suite()
        path = 'tests/properties/refunds/manifest.json'
        key = 'refunds/retry'
        self.put('tests/refund.py', PROPERTY_CHECK)
        self.put(path, {'schema_version': 1, 'inputs': ['tests/refund.py', 'implementation.py',
                                                       'scripts/formal_python.py', 'config/native.txt'],
                        'commands': {key: [sys.executable, 'scripts/formal_python.py', 'tests/refund.py', 'native']}})
        args = ('--scope', 'properties')
        self.assertIn(f"미등록 ['{key}']", self.formal(*args, '--plan', expected=2))
        data = formal.read(self.root / formal.INVENTORY)
        data['rules'][0]['boundaries'] = [
            {'id': 'retry', 'description': 'retry', 'coverage': 'none', 'note': '구현만 검사',
             'properties': {'coverage': 'direct', 'checks': [key]}}]
        data['check_policy'][key] = {'kind': 'test'}
        self.put(formal.INVENTORY, data)
        self.formal(*args)
        self.runs('native', 'native')
        (self.root / path).unlink()
        for options in (('--changed', '--plan'), ('--subsystem', 'refunds'), ()):
            self.assertIn(f"누락 ['{key}']", self.formal(*args, *options, expected=2))
        self.assertIn(key, self.coverage('--strict', expected=2))
        self.runs()
        self.formal()
        self.runs(A, B)
        shutil.rmtree((self.root / self.file(B, 'manifest.json')).parent)
        self.assertIn(f"누락 ['{B}']", self.formal('--plan', expected=2))
        self.runs()

    def test_protecting_multiple_fixed_tests_requires_ids_before_they_can_pass(self):
        self.property_suite()
        key = 'orders/limit'
        source = 'tests/properties/check.py'
        self.put(source, PROPERTY_CHECK + '''
    def test_edge(self):
        self.assertEqual(limit, 4)
''')
        self.formal('--scope', 'properties')
        data = formal.read(self.root / formal.INVENTORY)
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        self.put(formal.INVENTORY, data)
        self.runs('native')
        self.assertIn('test_ids', self.formal('--scope', 'properties', '--changed', expected=2))
        self.assertIn('test_ids', self.formal('--scope', 'required', expected=2))
        self.runs()
        data['check_policy'][key]['test_ids'] = ['Limit.test_limit', 'Limit.test_edge']
        data['rules'][0]['properties']['bindings'] = {key: ['Limit.test_limit', 'Limit.test_edge']}
        self.put(formal.INVENTORY, data)
        self.put('config/native.txt', '5')
        self.formal('--scope', 'properties', expected=1)
        self.put('config/native.txt', '3')
        self.formal('--scope', 'required')
        self.coverage('--strict')
        self.put(source, PROPERTY_CHECK)
        self.assertIn('Limit.test_edge', self.formal('--scope', 'required', expected=2))
        self.coverage('--strict', expected=1)

    def test_expected_method_ids_cannot_be_replaced_by_equal_counts(self):
        self.property_suite()
        key = 'orders/limit'
        policy = formal.read(self.root / formal.INVENTORY)
        policy['protection'] = {'rules': ['limit'], 'scenarios': []}
        self.put(formal.INVENTORY, policy)
        self.assertIn('test_ids', self.formal('--scope', 'properties', expected=2))
        policy['check_policy'][key]['test_ids'] = ['Limit.test_limit']
        self.put(formal.INVENTORY, policy)
        self.formal()
        self.formal('--scope', 'properties')
        self.coverage('--strict')
        self.put('tests/properties/check.py', PROPERTY_CHECK.replace('test_limit', 'test_other'))
        self.formal('--scope', 'properties', '--changed', expected=2)
        item = formal.read(self.root / formal.OUTPUT / 'properties.json')['properties'][key]
        self.assertEqual((item['status'], item['executed'], item['test_ids']), ('not_run', 1, ['Limit.test_other']))
        self.assertIn('Limit.test_limit', item['reason'])
        self.coverage('--strict', expected=1)
        self.put('config/native.txt', '9')
        self.formal('--scope', 'properties', expected=1)
        self.assertEqual(formal.read(self.root / formal.OUTPUT / 'properties.json')['properties'][key]['status'], 'failed')

    def test_check_kind_change_invalidates_reuse_and_demands_its_own_evidence(self):
        self.formal()
        self.runs(A, B)
        data = formal.read(self.root / formal.INVENTORY)
        data['check_policy'][A] = {'kind': 'proof'}
        self.put(formal.INVENTORY, data)
        self.coverage('--strict', expected=1)
        self.assertIn('required_predicates', self.formal('--plan', expected=2))
        self.assertIn('required_predicates', self.formal(expected=2))
        self.runs()
        data['check_policy'][A]['required_predicates'] = ['Limit']
        self.put(formal.INVENTORY, data)
        self.assertIn('proofs', self.formal(expected=2))
        self.runs(A)
        self.put(self.file(A, 'check.py'), CHECK.replace('"states"', '"proofs"'))
        self.formal()
        self.runs(A)
        self.coverage('--strict')
        self.put(self.file(A, 'check.py'), CHECK.split('Path(os.environ')[0])
        self.assertIn('proofs', self.formal(expected=2))
        data['check_policy'][A] = {'kind': 'model'}
        self.put(formal.INVENTORY, data)
        self.assertIn('states', self.formal(expected=2))

    def test_generated_cases_are_not_method_counts_and_under_budget_never_passes(self):
        self.property_suite()
        source = 'tests/properties/check.py'
        key = 'orders/limit'
        path = self.root / formal.OUTPUT / 'properties.json'
        policy = formal.read(self.root / formal.INVENTORY)
        policy['check_policy'][key] = {'kind': 'generated'}
        self.put(formal.INVENTORY, policy)
        self.assertIn('cases', self.formal('--scope', 'properties', expected=2))
        write_cases = '\nimport os\nPath(os.environ["FORMAL_WORKLOAD"]).write_text(\'{"cases":%d}\')\n'
        self.put(source, PROPERTY_CHECK + write_cases % 0)
        self.formal('--scope', 'properties', expected=2)
        result = formal.read(path)['properties'][key]
        self.assertEqual((result['status'], result['executed'], result['run']['workload']['cases']), ('not_run', 1, 0))
        self.assertIn('cases', result['reason'])
        self.formal('--scope', 'properties', '--changed', expected=2)
        self.put(source, PROPERTY_CHECK + write_cases % 3)
        self.formal('--scope', 'properties')
        policy['minimums'] = {key: {'cases': 4}}
        self.put(formal.INVENTORY, policy)
        self.assertIn('최소 조건 미달', self.formal('--scope', 'properties', '--changed', expected=2))
        self.put(source, PROPERTY_CHECK)
        self.assertIn('필수 통계 누락', self.formal('--scope', 'properties', expected=2))
        self.put(source, PROPERTY_CHECK + write_cases % 4)
        self.formal('--scope', 'properties')
        self.formal()
        self.coverage('--strict')
        self.put(source, PROPERTY_CHECK + write_cases % 0)
        self.formal('--scope', 'properties-extended', expected=1)
        extended = formal.read(path.with_name('properties-extended.json'))
        self.assertEqual(extended['properties'][key]['status'], 'failed')
        self.put('config/extended.txt', '3')
        self.formal('--scope', 'properties-extended', expected=2)
        self.assertEqual(formal.read(path.with_name('properties-extended.json'))['properties'][key]['status'], 'not_run')

    def test_reach_floors_require_real_work_even_when_limits_are_high(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        key = 'orders/limit'
        data['check_policy'][key] = {'kind': 'generated', 'test_ids': ['Limit.test_limit']}
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        data['minimums'] = {A: {'depth': 3}, key: {'max_sequence': 3}}
        self.put(formal.INVENTORY, data)
        self.put(self.file(A, 'check.py'), CHECK + '''
Path(os.environ['FORMAL_WORKLOAD']).write_text(
    '{"states": 5, "depth_limit": 10, "depth": 2, "checked_predicates": ["Limit"]}')
''')
        self.put('tests/properties/check.py', PROPERTY_CHECK + '''
        import os
        Path(os.environ['FORMAL_WORKLOAD']).write_text('{"cases": 30, "sequence_limit": 8}')
''')
        self.assertIn('depth: 최소 조건 미달', self.formal(expected=2))
        self.assertIn('max_sequence: 필수 통계 누락', self.formal('--scope', 'properties', expected=2))
        for receipt, axis, check in (('formal', 'results', A), ('properties', 'properties', key)):
            item = formal.read(self.root / formal.OUTPUT / f'{receipt}.json')[axis][check]
            self.assertEqual(item['status'], 'not_run')

    def test_generated_method_without_judgments_is_not_covered_by_sibling(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        key = 'orders/limit'
        data['minimums'] = {key: {'cases': 3}}
        data['check_policy'][key] = {'kind': 'generated', 'test_ids': ['Limits.test_normal', 'Limits.test_edge']}
        self.put(formal.INVENTORY, data)
        self.put('tests/properties/check.py', '''import json, os, unittest
from pathlib import Path
from implementation import limit

class Limits(unittest.TestCase):
    counts = {}

    def check_amounts(self, amounts):
        for amount in amounts:
            self.assertLessEqual(amount, limit)
            key = "Limits." + self._testMethodName
            self.counts[key] = self.counts.get(key, 0) + 1

    def test_normal(self):
        self.check_amounts(range(1, limit))

    def test_edge(self):
        self.check_amounts(range(limit, int(Path("config/native.txt").read_text()) + 1))

    @classmethod
    def tearDownClass(cls):
        Path(os.environ["FORMAL_WORKLOAD"]).write_text(json.dumps({
            "cases": sum(cls.counts.values()), "test_cases": cls.counts}))
''')
        self.assertIn('test_cases', self.formal('--scope', 'properties', expected=2))
        receipt = self.root / formal.OUTPUT / 'properties.json'
        failed = formal.read(receipt)['properties'][key]
        self.assertEqual((failed['status'], failed['executed'], failed['run']['workload']['cases']), ('not_run', 2, 3))
        self.put('config/native.txt', '4')
        self.formal('--scope', 'properties')
        passed = formal.read(receipt)['properties'][key]
        self.assertEqual(passed['run']['workload']['test_cases'], {'Limits.test_normal': 3, 'Limits.test_edge': 1})
        self.formal()
        self.coverage('--strict')

    def test_a_sibling_cannot_supply_the_missing_requester_or_its_expected_effect(self):
        key = 'schedule/refresh'
        source = 'tests/properties/check.py'
        self.put('tests/properties/manifest.json', {
            'schema_version': 1, 'inputs': ['implementation.py', 'config/native.txt', 'scripts/formal_python.py', source],
            'commands': {key: [sys.executable, 'scripts/formal_python.py', source]}})
        data = formal.read(self.root / formal.INVENTORY)
        data['rules'].append({'id': 'refresh', 'description': 'Manual refresh preserves the next scheduled run',
                              'source': 'implementation:refresh', 'basis': 'contract', 'scenarios': [],
                              'coverage': 'not_applicable', 'note': 'implementation only',
                              'properties': {'coverage': 'direct', 'checks': [key]}})
        data['check_policy'][key] = {
            'kind': 'generated', 'test_ids': ['Refresh.test_pending', 'Refresh.test_due'],
            'required_classes': {'user': 1}, 'required_test_classes': {'Refresh.test_pending': {'user': 1}}}
        self.put(formal.INVENTORY, data)
        self.put('implementation.py', 'def refresh(by, remaining): return remaining if by == "user" else 10')
        self.put(source, '''import json, os, unittest
from pathlib import Path
from implementation import refresh

class Refresh(unittest.TestCase):
    counts, hits = {}, {}

    def check_refresh(self, remaining, requesters):
        name = "Refresh." + self._testMethodName
        self.hits[name] = {"user": 0}
        self.counts[name] = 0
        for delay in remaining:
            for by in requesters:
                after = refresh(by, delay)
                if by == "user":
                    self.assertEqual(after, delay, "manual-refresh-shifted-deadline")
                else:
                    self.assertEqual(after, 10)
                self.counts[name] += 1
                self.hits[name]["user"] += by == "user"

    def test_due(self):
        self.check_refresh([0], ["timer", "user"])

    def test_pending(self):
        self.check_refresh(range(1, 4), Path("config/native.txt").read_text().split())

    @classmethod
    def tearDownClass(cls):
        Path(os.environ["FORMAL_WORKLOAD"]).write_text(json.dumps({
            "cases": sum(cls.counts.values()), "test_cases": cls.counts, "test_class_hits": cls.hits,
            "class_hits": {"user": sum(row["user"] for row in cls.hits.values())}}))
''')
        self.put('config/native.txt', 'timer')
        receipt = self.root / formal.OUTPUT / 'properties.json'
        self.assertIn('test_class_hits', self.formal('--scope', 'properties', expected=2))
        missed = formal.read(receipt)['properties'][key]
        self.assertEqual(missed['status'], 'not_run')
        self.assertEqual(missed['run']['workload']['class_hits'], {'user': 1})
        self.put('config/native.txt', 'timer user')
        self.formal('--scope', 'properties')
        self.assertEqual(formal.read(receipt)['properties'][key]['status'], 'passed')
        # Keep the generator and oracle fixed. Break only manual refresh while a timer is pending.
        self.put('implementation.py', 'def refresh(by, remaining): return 0 if by == "user" and not remaining else 10')
        self.formal('--scope', 'properties', expected=1)
        failed = formal.read(receipt)['properties'][key]
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('manual-refresh-shifted-deadline', (self.root / failed['evidence']).read_text(encoding='utf-8'))

    def test_invalid_measurements_preserve_the_observed_counterexample(self):
        self.put(self.file(A, 'check.py'), CHECK.replace('if value > limit:', '''
Path(os.environ['FORMAL_WORKLOAD']).write_text('{"states":-1}')
if value > limit:'''))
        self.put(f'config/{A}.txt', '9')
        self.formal(expected=1)
        self.coverage('--strict', expected=1)
        result = formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)['results'][A]
        self.assertEqual((result['status'], result['executed']), ('failed', 1))
        self.assertIn('통계 수집 오류', result['reason'])
        self.assertIn('states', result['reason'])
        self.assertNotIn('workload', result['run'])
        self.assertIn('9', (self.root / result['evidence']).read_text())
        self.runs(A, B)
        self.formal(expected=1)
        self.runs(A)

    def test_reporting_edits_only_rerun_checks_using_the_reporter(self):
        path = self.root / self.file(A, 'manifest.json')
        data = formal.read(path)
        data['inputs'].append('scripts/formal_coverage.py')
        self.put(path, data)
        self.formal()
        self.runs(A, B)
        self.put('scripts/formal_coverage.py', 'print("new output")')
        self.formal()
        self.runs(A)
        self.put('scripts/formal_guard.py', 'print("new guard")')
        self.formal()
        self.runs()

    def test_model_limit_changes_invalidate_only_the_affected_group(self):
        self.put(self.file(A, 'check.py'), CHECK + '''
import os
Path(os.environ['FORMAL_WORKLOAD']).write_text(
    '{"states": 3, "depth": 2, "depth_limit": 12, "checked_predicates": ["Limit"]}')
''')
        data = formal.read(self.root / formal.INVENTORY)
        data['minimums'] = {A: {'depth_limit': 12}}
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        data['rules'][0]['properties'] = {'coverage': 'not_applicable', 'note': '모델 한도 확인'}
        self.put(formal.INVENTORY, data)
        self.formal()
        self.runs(A, B)
        self.coverage('--strict')
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        summary.rename(self.root / '.work/before.json')
        data['minimums'][A]['depth_limit'] = 6
        self.put(formal.INVENTORY, data)
        self.formal()
        self.runs(A)
        self.coverage('--strict', '--guard', '.work/before.json', expected=1)
        self.assertIn('depth_limit', formal.read(summary)['regressions'][0])
        data['minimums'][A]['depth_limit'] = 13
        self.put(formal.INVENTORY, data)
        self.coverage('--strict', expected=1)
        self.assertIn('depth_limit', self.formal(expected=2))
        self.runs(A)
        self.coverage('--strict', expected=1)
        data['minimums'] = {'unlinked': {'cases': 2}}
        self.put(formal.INVENTORY, data)
        self.formal('--plan', expected=2)
        self.runs()

    def test_skipped_subtest_cannot_hide_a_real_counterexample(self):
        self.property_suite()
        self.put('tests/properties/check.py', PROPERTY_CHECK + '''
        with self.subTest(action="unavailable"):
            self.skipTest("not supported")
        with self.subTest(action="repeat"):
            self.assertLess(limit, value)
''')
        self.formal('--scope', 'properties', expected=1)
        result = formal.read(self.root / formal.OUTPUT / 'properties.json')['properties']['orders/limit']
        self.assertEqual((result['status'], result['executed']), ('failed', 1))
        self.assertIn('하위 사례', result['reason'])

    def test_unittest_zero_skip_and_tool_errors_do_not_count_as_counterexamples(self):
        self.property_suite()
        for body, counts in [('pass', (0, 0, 0)),
                             (PROPERTY_CHECK.replace('def test_limit', '@unittest.skip("later")\n    def test_limit'), (1, 0, 1)),
                             ('raise RuntimeError("load error")', (0, 0, 0))]:
            with self.subTest(body=body):
                self.put('tests/properties/check.py', body)
                self.formal('--scope', 'properties', expected=2)
                item = formal.read(self.root / '.work/reports/formal/properties.json')['properties']['orders/limit']
                self.assertEqual(item['status'], 'not_run')
                self.assertEqual(tuple(item[k] for k in ('collected', 'executed', 'skipped')), counts)
                self.assertTrue(item['reason'])

    def test_incomplete_observation_is_per_check_and_explicit_receipts_can_be_combined(self):
        self.property_suite()
        self.put('tests/properties/child.py', PROPERTY_CHECK + '''
import subprocess
subprocess.run([sys.executable, '-V'], check=True)
''')
        path = 'tests/properties/manifest.json'
        data = formal.read(self.root / path)
        data['inputs'].append('tests/properties/child.py')
        data['commands']['orders/child'] = [sys.executable, 'scripts/formal_python.py', 'tests/properties/child.py', 'native']
        self.put(path, data)
        data = formal.read(self.root / 'formal-coverage.json')
        data['rules'][0]['properties']['checks'].append('orders/child')
        data['check_policy']['orders/child'] = {'kind': 'test'}
        self.put('formal-coverage.json', data)
        self.formal()
        self.formal('--scope', 'properties')
        self.coverage('--strict', expected=1)
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        self.assertEqual(formal.read(summary)['properties']['missing_results'], ['orders/child'])
        args = ('--strict', '--results', '.work/reports/formal/formal.json',
                '--results', '.work/reports/formal/properties.json')
        self.invoke(formal_coverage.main, args, 0)
        items = formal.read(summary)['properties']['results']
        self.assertFalse(items['orders/child']['run']['observed'])
        self.assertTrue(items['orders/limit']['run']['observed'])
        self.invoke(formal_coverage.main, (*args, *args[-2:]), 2)

    def test_receipts_cannot_be_relabelled_with_a_different_catalog_at_the_same_revision(self):
        self.formal()
        self.runs(A, B)
        inventory = self.root / formal.INVENTORY
        receipt = formal.OUTPUT / 'formal.json'
        original = formal.read(self.root / receipt)
        self.assertEqual(original['inventory_hash'], formal.file_hash(inventory))
        copy = '.work/catalog.json'
        self.put(copy, formal.read(inventory))
        args = (copy, '--results', str(receipt), '--strict')
        self.invoke(formal_coverage.main, args, 0)
        other = formal.read(inventory)
        other['rules'][0]['description'] = 'two independent limits'
        self.put(copy, other)
        self.assertIn('inventory_hash', self.invoke(formal_coverage.main, args, 2))
        self.put('.work/relabelled.json', dict(original, inventory_hash=formal.file_hash(self.root / copy)))
        self.assertIn('집계 목록', self.invoke(formal_coverage.main, (copy, '--results', '.work/relabelled.json'), 2))
        self.put(formal.INVENTORY, other)
        self.assertIn('inventory_hash', self.invoke(formal_coverage.main, ('--results', str(receipt)), 2))
        self.coverage('--strict', expected=1)
        self.runs()

    def test_explicit_results_must_match_latest_request_inputs_and_log(self):
        self.property_suite()
        self.formal('--scope', 'properties')
        path = self.root / formal.OUTPUT / 'properties.json'
        original = formal.read(path)
        args = ('--results', '.work/copy.json')
        self.put(args[1], original)
        self.invoke(formal_coverage.main, args, 0)
        self.put('implementation.py', 'limit = 5')
        self.invoke(formal_coverage.main, args, 2)
        self.put('implementation.py', 'limit = 4')
        self.formal('--scope', 'properties', '--changed')
        self.invoke(formal_coverage.main, args, 2)
        self.formal('--scope', 'properties')
        self.invoke(formal_coverage.main, args, 2)
        current = formal.read(path)
        self.put(args[1], current)
        self.invoke(formal_coverage.main, args, 0)
        item = current['properties']['orders/limit']
        item['run']['input_hash'] = '0' * 64
        self.put(args[1], current)
        self.invoke(formal_coverage.main, args, 2)
        self.put(args[1], formal.read(path))
        self.put(item['evidence'], 'changed')
        self.invoke(formal_coverage.main, args, 2)

    def test_full_selection_must_match_the_original_even_when_changed_ran_every_check(self):
        self.property_suite()
        self.formal()
        self.formal('--scope', 'properties', '--changed')
        receipt = formal.OUTPUT / 'properties.json'
        args = ('--complete', '--results', str(formal.OUTPUT / 'formal.json'), '--results', '.work/copy.json')
        batch = formal.read(self.root / receipt)
        self.assertEqual(set(batch['properties']), {'orders/limit'})
        batch['selection']['mode'] = 'all'
        self.put(args[-1], batch)
        self.assertIn('selection', self.invoke(formal_coverage.main, args, 2))
        self.formal('--scope', 'properties')
        batch = formal.read(self.root / receipt)
        self.put(args[-1], batch)
        self.invoke(formal_coverage.main, args, 0)
        batch['selection']['groups'] = ['properties/other']
        self.put(args[-1], batch)
        self.assertIn('selection', self.invoke(formal_coverage.main, args, 2))

    def scenario_results(self, tag, *names):
        self.env['FORMAL_SCENARIO_RUN'] = 'acceptance-2'
        self.put('.work/suite.log', '\n'.join(f'{name}: passed' for name in names))
        case = {'scenarios': [tag], 'status': 'passed', 'evidence': '.work/suite.log',
                'log_hash': hashlib.sha256((self.root / '.work/suite.log').read_bytes()).hexdigest()}
        self.put('.work/tests.json', {'revision': 'v1', 'run_id': 'acceptance-2', 'tests': dict.fromkeys(names, case)})

    def test_preflight_rejects_invalid_mutations_before_either_axis_starts(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        key = 'orders/limit'
        data['check_policy'][key]['test_ids'] = ['Limit.test_limit']
        spec = dict(target='limit', axis='properties', check=key, expected='wrong-limit', description='raise limit')
        data.update(protection=dict(rules=[], scenarios=[], mutations=['raise']), mutations={'raise': spec})
        for change, message in (({'target': 'limit/missing'}, '목록에 없는 대상'),
                                ({'check': A}, '연결한 검사'), ({'unit_check': key}, 'generated')):
            self.put(formal.INVENTORY, dict(data, mutations={'raise': dict(spec, **change)}))
            with self.subTest(change=change):
                self.assertIn(message, self.formal('--scope', 'required', expected=2))
                self.assertIn(message, self.formal('--scope', 'properties', '--plan', expected=2))
                self.runs()

        self.put(formal.INVENTORY, data)
        self.invoke(formal_coverage.main, ('--output', '.work/before.json'), 0)
        self.env['FORMAL_GUARD_SHA256'] = formal.file_hash(self.root / '.work/before.json')
        verify = (sys.executable, 'scripts/formal_verify.py', '--guard', '.work/before.json')
        self.assertIn('--mutation-target', self.cmd(*verify, expected=2))
        for change, message in (({'test_ids': ['Other.test_limit']}, '필수 검출 시험·명제 변경'),
                                ({'kind': 'generated'}, '검사 종류 변경')):
            policy = dict(data['check_policy'], **{key: dict(data['check_policy'][key], **change)})
            self.put(formal.INVENTORY, dict(data, check_policy=policy))
            self.assertIn(message, self.cmd(*verify, '--mutation-target', 'inject', expected=2))
            self.runs()

    def test_completion_runs_both_axes_and_enforces_the_pinned_baseline(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        # A split CI job creates both receipts in the same environment as the collection recipe.
        with (self.root / 'justfile').open('a', encoding='utf-8') as recipes:
            recipes.write('\nrequired:\n    @{{formal_python}} scripts/formal.py --scope required'
                          f' --jobs 2 --serial {A} --serial orders/limit\n')
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        tag = 'limits.md:SCN-1'
        data['protection'] = {'rules': ['limit'], 'scenarios': [tag]}
        data['check_policy']['orders/limit']['test_ids'] = ['Limit.test_limit']
        self.put(formal.INVENTORY, data)
        self.scenario_results(tag, 'a', 'b')
        self.cmd('just', 'formal-coverage', '--scenario-results', '.work/tests.json')
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        summary.rename(self.root / '.work/before.json')
        self.assertIn('--guard', self.cmd('just', 'formal-verify', expected=2))
        self.runs()
        settings = f'formal_evidence=--guard .work/before.json --jobs 2 --serial {A} --serial orders/limit'
        guard = ('--complete', '--guard', '.work/before.json')
        self.assertIn('FORMAL_GUARD_SHA256', self.invoke(formal_coverage.main, guard, 2))
        for invalid in ('', 'BAD', 'b' * 64):
            self.env['FORMAL_GUARD_SHA256'] = invalid
            self.invoke(formal_coverage.main, guard, 2)
        self.env['FORMAL_GUARD_SHA256'] = hashlib.sha256((self.root / '.work/before.json').read_bytes()).hexdigest()
        self.assertIn('--scenario-target', self.cmd('just', settings, 'formal-verify', expected=2))
        self.runs()
        self.cmd('just', 'required')
        self.cmd('just', 'formal-coverage', *guard, expected=1)
        for axis, check in (('formal', A), ('properties', 'orders/limit')):
            batch = formal.read(self.root / formal.OUTPUT / f'{axis}.json')
            self.assertEqual(batch['metrics']['serial'], [check])
        self.assertIn('not_reported', ' '.join(formal.read(summary)['regressions']))
        blocked = summary.read_bytes()
        fixed = formal.read(summary)['properties']['results']['orders/limit']
        self.assertEqual(set(fixed['test_ns']), {'Limit.test_limit'})
        self.assertLessEqual(fixed['run']['spawn_ms'], fixed['run']['duration_ms'])
        self.runs(A, B, 'native')
        collect = ('formal-coverage', *guard, '--scenario-results', '.work/tests.json')
        self.cmd('just', *collect)
        # The next green submission must not destroy the guard-only record. A copied archive counts once.
        history = ('--guard-history', '.work')
        copy = self.root / '.work/downloads/guard-blocks' / f'{hashlib.sha256(blocked).hexdigest()}.json'
        copy.parent.mkdir(parents=True)
        copy.write_bytes(blocked)
        evidence = json.loads(self.invoke(formal_coverage.main, history, 0))
        self.assertEqual(evidence['blocked_submissions'], 1)
        self.assertEqual(evidence['reports'][0]['regressions'], json.loads(blocked)['regressions'])
        copy.unlink()
        retained = json.loads(self.invoke(formal_coverage.main, history, 0))
        self.assertEqual(retained['blocked_submissions'], 1)
        self.assertEqual(retained['reports'][0]['guard_hash'], self.env['FORMAL_GUARD_SHA256'])
        copy.write_bytes(blocked + b' ')
        self.assertIn('지문 불일치', self.invoke(formal_coverage.main, history, 2))
        copy.unlink()
        self.assertEqual(formal.read(summary)['scenarios'][tag]['test_status'], 'passed')
        self.assertEqual(formal.read(summary)['guard_hash'], self.env['FORMAL_GUARD_SHA256'])
        self.env['FORMAL_SCENARIO_RUN'] = 'another-attempt'
        self.assertIn('FORMAL_SCENARIO_RUN', self.cmd('just', *collect, expected=2))
        self.scenario_results(tag, 'a')
        self.cmd('just', *collect, expected=1)
        self.assertIn('사라졌습니다: b', ' '.join(formal.read(summary)['regressions']))
        self.runs()
        del data['protection']
        self.put(formal.INVENTORY, data)
        self.assertIn('protection.rules', self.cmd('just', settings, 'formal-verify', expected=2))
        self.assertIn('--guard', self.cmd('just', 'formal-coverage', '--complete', expected=2))
        self.assertIn('--guard', self.cmd('just', 'formal-verify', expected=2))
        self.runs()
        self.put('implementation.py', 'limit = 2')
        self.cmd('just', 'required', expected=1)
        self.runs('native')
        self.assertEqual(formal.read(self.root / formal.OUTPUT / 'properties.json')
                         ['properties']['orders/limit']['status'], 'failed')

    def test_completion_and_archived_trend_accept_unprotected_tests_without_run_id(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        with (self.root / 'justfile').open('a', encoding='utf-8') as recipes:
            recipes.write('\nacceptance output:\n    @{{formal_python}} -B acceptance.py {{output}}\n')
        self.put('acceptance.py', '''import json, sys
from pathlib import Path
from product import limit
case = dict(scenarios=['limits.md:SCN-1'], status='passed' if limit == 4 else 'failed', evidence='limit check')
Path(sys.argv[1]).write_text(json.dumps(dict(revision='v1', tests={'limit': case})))
''')
        rows = []
        for number in (1, 2):
            self.put(f'config/{A}.txt', str(number))
            self.cmd('just', 'formal_evidence=--scenario-target acceptance', 'formal-verify')
            saved = self.root / '.work' / str(number)
            shutil.copytree(self.root / '.work/reports', saved)
            rows.append(dict(report=f'{number}/formal/formal.json', product='shop', environment='local', completion=True))
        self.put('.work/runs.json', rows)
        trend = (sys.executable, str(SOURCE / 'formal_bench.py'), '--trend', '.work/runs.json')
        self.assertEqual(len(json.loads(self.cmd(*trend))['runs']), 2)
        summary = saved / 'formal-coverage/summary.json'
        original = formal.read(summary)
        self.assertIsNone(original['scenario_run'])
        self.put('.work/tests.json', dict(revision='v1', run_id='stale', tests=original['test_results']))
        self.env['FORMAL_SCENARIO_RUN'] = 'new'
        self.assertIn('FORMAL_SCENARIO_RUN', self.invoke(
            formal_coverage.main, ('--complete', '--scenario-results', '.work/tests.json'), 2))
        receipt = saved / 'formal/completion.json'
        for update in (dict(scenario_run='stale'), dict(protection=dict(original['protection'], scenarios=['limits.md:SCN-1']))):
            self.put(summary, dict(original, **update))
            self.put(receipt, dict(formal.read(receipt), summary_hash=formal.file_hash(summary)))
            self.assertIn('run_id', self.cmd(*trend, expected=2))
        for tests in (None, {}, ['limit'], {'limit': None},
                      {'limit': {'status': 'passed'}, 'edge': {'status': 'failed'}}):
            self.put(summary, dict(original, test_results=tests))
            self.put(receipt, dict(formal.read(receipt), summary_hash=formal.file_hash(summary)))
            with self.subTest(tests=tests):
                self.assertIn('일반 시험 통과 근거', self.cmd(*trend, expected=2))

    def test_completion_reuses_design_but_requires_fresh_mutation_results_and_logs(self):
        data = formal.read(self.root / formal.INVENTORY)
        data['mutations'] = {'lower': {'axis': 'design', 'target': 'limit', 'check': A,
                                       'description': 'lower limit', 'expected': 'limit-exceeded'}}
        data['protection'] = {'rules': [], 'scenarios': [], 'mutations': ['lower']}
        self.put(formal.INVENTORY, data)
        self.formal('--scope', 'required')
        self.coverage()
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        baseline = formal.read(summary)['results'][A]['run']
        before = summary.rename(self.root / '.work/before.json')
        self.env['FORMAL_GUARD_SHA256'] = formal.file_hash(before)
        args = ('--complete', '--guard', '.work/before.json', '--mutations', '.work/defects.json')

        def produce(run_id):
            header = dict(run_id=run_id, execution_id=run_id + '-trial', mutation='lower', round=1, check=A,
                          mutant_hash=hashlib.sha256(b'limit = 2').hexdigest(),
                          failure='limit-exceeded', failed_id='Limit')
            log = f'.work/{run_id}.log'
            self.put(log, json.dumps(header) + '\nlimit-exceeded')
            row = dict(check=A, execution_id=header['execution_id'], mutant_hash=header['mutant_hash'],
                       baseline_run=baseline['id'], baseline_input_hash=baseline['input_hash'],
                       status='failed', failure=header['failure'], failed_id=header['failed_id'],
                       evidence=log, log_hash=formal.file_hash(self.root / log))
            self.put('.work/defects.json', dict(revision='v1', run_id=run_id, mutations={'lower': row}))

        produce('first')
        self.assertIn('FORMAL_MUTATION_RUN', self.invoke(formal_coverage.main, args, 2))
        self.env['FORMAL_MUTATION_RUN'] = 'first'
        self.invoke(formal_coverage.main, args, 0)
        self.formal('--scope', 'required')
        self.runs(A, B)
        self.env['FORMAL_MUTATION_RUN'] = 'second'
        self.assertIn('FORMAL_MUTATION_RUN', self.invoke(formal_coverage.main, args, 2))
        # Relabelling only the JSON must not make the old trace current.
        old = formal.read(self.root / '.work/defects.json')
        self.put('.work/defects.json', dict(old, run_id='second'))
        self.assertIn('로그의 실행 정보', self.invoke(formal_coverage.main, args, 2))
        produce('second')
        self.invoke(formal_coverage.main, args, 0)
        current = formal.read(summary)
        self.assertEqual(current['results'][A]['run'], dict(baseline, origin='reused'))
        self.assertEqual(current['mutation_run'], 'second')
        self.assertEqual(current['mutations']['items']['lower']['verdict'], 'detected')

    def test_completion_requires_review_and_cannot_skip_missing_axes(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        self.cmd('just', 'formal-verify')
        self.runs(A, B)
        spec = self.root / 'docs/specs/limits.md'
        spec.write_text(spec.read_text(encoding='utf-8') + '| SCN-2 | FR-1 | 거절 |\n', encoding='utf-8')
        self.assertIn('미검토: limits.md:SCN-2', self.cmd('just', 'formal-verify', expected=1))
        self.property_suite()
        (self.root / 'tests/properties/manifest.json').unlink()
        self.cmd('just', 'formal-verify', expected=2)
        self.put(formal.INVENTORY, {'revision': 'v1', 'rules': [], 'check_policy': {}})
        self.assertIn('필수 검사가 없습니다', self.cmd('just', 'formal-verify', expected=2))
        (self.root / formal.INVENTORY).unlink()
        self.assertIn('formal-coverage.json', self.cmd('just', 'formal-verify', expected=2))

    def test_guard_suggests_review_for_edited_check_bodies_not_unclassified_files(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        data['check_policy']['orders/limit']['test_ids'] = ['Limit.test_limit']
        self.put(formal.INVENTORY, data)
        self.formal('--scope', 'required')
        self.coverage('--strict')
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        before = self.root / '.work/before.json'
        summary.rename(before)
        self.put(self.file(A, 'check.py'), CHECK.replace('if value > limit:', 'if not value <= limit:'))
        self.put('tests/properties/check.py', PROPERTY_CHECK.replace('self.assertLessEqual(value, limit)',
                                                                     'self.assertTrue(value <= limit)'))
        self.put('unclassified.txt', 'all groups rerun')
        self.formal('--scope', 'required')
        output = self.coverage('--strict', '--guard', str(before))
        self.assertIn('보호 규칙 재검토 후보 limit', output)
        result = formal.read(summary)
        self.assertEqual(set(result['review_candidates']), {A, 'orders/limit'})
        self.assertEqual(result['review_candidates'][A]['basis'], 'sources_hash')
        self.assertEqual(result['review_changes'], {})

    def test_review_inputs_pin_only_registered_check_files_not_product_or_environment_changes(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        key = 'orders/limit'
        policy = data['check_policy'][key]
        policy.update(test_ids=['Limit.test_limit'], review_inputs=['product.py'])
        self.put(formal.INVENTORY, data)
        self.assertIn('review_inputs', self.formal('--scope', 'properties', '--plan', expected=2))
        policy['review_inputs'] = ['tests/properties/check.py']
        data['check_policy'][A]['review_inputs'] = [self.file(A, 'check.py')]
        self.put(formal.INVENTORY, data)
        self.formal('--scope', 'required')
        self.coverage('--strict')
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        before = summary.rename(self.root / '.work/before.json')
        self.put('implementation.py', 'limit = 5')
        self.formal('--scope', 'required')
        self.coverage('--strict', '--guard', str(before))
        self.assertEqual(formal.read(summary)['review_changes'], {})
        self.put('tests/properties/check.py', PROPERTY_CHECK.replace('self.assertLessEqual(value, limit)',
                                                                     'self.assertTrue(value <= limit)'))
        self.formal('--scope', 'required')
        output = self.coverage('--strict', '--guard', str(before), expected=1)
        self.assertIn('필수 검토 입력 orders/limit', output)
        guarded = formal.read(summary)
        self.assertEqual(guarded['protection_effect'], {'normal_checks_passed': True, 'blocked_only_by_guard': True})
        change = guarded['review_changes']['limit']
        self.assertEqual(change['inputs'], [key])
        self.assertEqual(change['status'], 'missing')
        data['rule_reviews'] = {'limit': {'change_hash': change['change_hash'],
                                           'design': {A: '상한과 같은 값 허용', B: '상한 초과 거부'},
                                           'properties': {key: '등호를 포함한 비교식 유지'}}}
        self.put(formal.INVENTORY, data)
        self.formal('--scope', 'required')
        self.coverage('--strict', '--guard', str(before))
        self.assertEqual(formal.read(summary)['review_changes']['limit']['status'], 'reviewed')

    def test_guard_requires_review_of_changed_meaning_even_with_a_separate_scenario_baseline(self):
        self.property_suite()
        data = formal.read(self.root / formal.INVENTORY)
        data['protection'] = {'rules': ['limit'], 'scenarios': []}
        data['check_policy']['orders/limit']['test_ids'] = ['Limit.test_limit']
        self.put(formal.INVENTORY, data)
        self.coverage()
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        before = self.root / '.work/before.json'
        summary.rename(before)
        spec = self.root / 'docs/specs/limits.md'
        self.put(spec, spec.read_text(encoding='utf-8').replace('한도 내 허용', '한도 미만만 허용'))
        self.formal('--scope', 'required')
        args = ('--strict', '--guard', str(before))
        self.assertIn('changed limits.md:SCN-1', self.coverage(*args, expected=1))
        self.assertEqual(formal.read(summary)['scenario_changes'], {
            'limits.md:SCN-1': {'change': 'changed', 'rules': ['limit'],
                                'design': sorted([A, B]), 'properties': ['orders/limit']}})
        other = self.root / '.work/reviewed.json'
        summary.rename(other)
        # Comparing the new text to itself must not override the independent guard.
        self.coverage(*args, '--scenario-baseline', str(other), expected=1)
        result = formal.read(summary)
        self.assertEqual(result['scenario_changes'], {})
        change = result['review_changes']['limit']
        self.assertEqual(change['status'], 'missing')
        self.assertEqual(change['scenarios'], ['limits.md:SCN-1'])
        data['rule_reviews'] = {'limit': {
            'change_hash': change['change_hash'],
            'design': {A: '경계 전이와 거절 조건 대조', B: '거절 시 잔액 보존 확인'},
            'properties': {'orders/limit': '한도 바로 아래·동일·초과 입력의 기대 결과 대조'}}}
        self.put(formal.INVENTORY, data)
        self.formal('--scope', 'required')
        self.env['FORMAL_GUARD_SHA256'] = hashlib.sha256(before.read_bytes()).hexdigest()
        self.invoke(formal_coverage.main, ('--complete', '--guard', str(before)), 0)
        self.assertEqual(formal.read(summary)['review_changes']['limit']['status'], 'reviewed')
        old = formal.read(before)
        old['check_policy'][A]['required_predicates'] = ['Limit', 'Overflow']
        self.put(before, old)
        self.coverage(*args, '--scenario-baseline', str(other), expected=1)
        result = formal.read(summary)
        self.assertEqual(result['scenario_changes'], {})
        self.assertIn('Overflow', ' '.join(result['regressions']))

    def test_guard_is_separate_from_strict_and_rejects_dropped_required_tests(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        self.property_suite()
        tag = 'limits.md:SCN-1'
        data = formal.read(self.root / 'formal-coverage.json')
        data['protection'] = {'rules': ['limit'], 'scenarios': [tag]}
        data['check_policy']['orders/limit']['test_ids'] = ['Limit.test_limit']
        self.put('formal-coverage.json', data)
        self.cmd('just', 'formal')
        self.cmd('just', 'properties')
        tests = '.work/tests.json'
        self.scenario_results(tag, 'a', 'b')
        args = ('formal-coverage', '--current', '--strict', '--scenario-results', tests)
        self.cmd('just', *args)
        before = '.work/before.json'
        summary = self.root / formal_coverage.DEFAULT_OUTPUT
        summary.rename(self.root / before)
        self.cmd('just', *args, '--guard', before)
        self.scenario_results(tag, 'a')
        self.cmd('just', *args)
        self.cmd('just', *args, '--guard', before, expected=1)
        guarded = formal.read(summary)
        self.assertIn(tag, guarded['regressions'][0])
        self.assertTrue(guarded['protection_effect']['blocked_only_by_guard'])
        self.coverage('--guard', before, expected=1)
        # The loss still matters, but not as an extra catch if another test failed too.
        suite = formal.read(self.root / tests)
        self.put('.work/suite.log', 'a: failed')
        suite['tests']['a'].update(status='failed', log_hash=formal.file_hash(self.root / '.work/suite.log'))
        self.put(tests, suite)
        self.coverage('--strict', '--scenario-results', tests, '--guard', before, expected=1)
        self.assertFalse(formal.read(summary)['protection_effect']['blocked_only_by_guard'])
        self.coverage('--guard', 'formal-coverage.json', expected=2)

    def test_timeout_stops_workers_and_keeps_partial_output_out_of_passes(self):
        data = formal.read(self.root / formal.INVENTORY)
        data['check_policy'][A]['timeout_seconds'] = 3
        self.put(formal.INVENTORY, data)
        # Only the grandchild owns this lock. Killing the adapter alone would leave it held.
        child = '''import sqlite3, threading
db = sqlite3.connect(".work/worker.db")
db.execute("BEGIN IMMEDIATE")
print("checkpoint", flush=True)
threading.Event().wait(30)
'''
        self.put(self.file(A, 'check.py'), CHECK + f'''
import subprocess
subprocess.run([sys.executable, "-c", {child!r}])
''')
        self.assertIn('제한 시간', self.formal('--jobs', '2', expected=2))
        batch = formal.read(self.root / formal.OUTPUT / 'formal.json')
        item = batch['results'][A]
        self.assertEqual(batch['results'][B]['status'], 'passed')
        self.assertEqual(item['status'], 'not_run')
        self.assertFalse(item['run']['observed'])
        self.assertNotIn('workload', item['run'])
        log = (self.root / item['evidence']).read_text(encoding='utf-8')
        self.assertIn('checkpoint', log)
        self.assertIn('{"states": 1, "checked_predicates": ["Limit"]}', log)
        with closing(sqlite3.connect(self.root / '.work/worker.db', timeout=1)) as db:
            db.execute('BEGIN IMMEDIATE')
        self.assertIn(f'실행 {A}', self.formal('--plan'))
        self.invoke(formal_coverage.main, ('--strict', '--results', '.work/reports/formal/formal.json'), 1)

    def test_required_uses_one_boundary_but_rechecks_changes_after_implementation(self):
        self.property_suite()
        self.formal('--scope', 'required')
        before = formal.read(self.root / formal.OUTPUT / 'properties.json')['metrics']
        self.assertTrue(before['shared_snapshot'])
        self.assertLess(before['hashed_files'], before['recheck_hashed_files'])
        # The previous scope listed and read them: present here, but not a cost of this stage.
        cost = before['input_cost']
        self.assertEqual((cost['collect']['list_ms'], cost['collect']['unclassified']['files']), (0, 0))
        self.assertEqual(cost['collect']['other']['files'], before['hashed_files'])
        self.assertGreater(cost['unclassified']['files'], 0)
        self.assertEqual(cost['recheck']['unclassified']['files'], cost['unclassified']['files'])
        self.assertIsNone(cost['unclassified']['changed'])
        self.coverage('--strict')
        self.put('tests/properties/check.py', PROPERTY_CHECK + '        Path("implementation.py").write_text("limit = 0")\n')
        self.assertIn('입력이 바뀌었습니다', self.formal('--scope', 'required', expected=2))
        self.assertFalse((self.root / formal.OUTPUT / 'properties.json').exists())
        self.coverage('--strict', expected=1)

    def test_bounded_parallel_checks_have_isolated_output_and_ordered_barriers(self):
        # One manifest can contain several independent checks and a shared-resource check.
        path = self.file(B, 'manifest.json')
        manifest = formal.read(self.root / path)
        command = manifest['commands'][B]
        checks = ['one', 'two', 'three', 'four', 'exclusive']
        manifest['commands'] = {key: [*command, key] for key in checks}
        self.put(path, manifest)
        self.put(self.file(B, 'check.py'), '''
import os, sys
from pathlib import Path
from product import limit
scratch = Path(os.environ['TEMP']) / 'state'
scratch.write_text(sys.argv[2])
print(scratch.read_text())
if int(Path(f'config/{sys.argv[1]}.txt').read_text()) > limit:
    sys.exit(1)
Path(os.environ['FORMAL_WORKLOAD']).write_text('{"states": 1}')
''')
        inventory = formal.read(self.root / 'formal-coverage.json')
        inventory['rules'][0]['checks'] = [*checks, A]
        inventory['check_policy'] = {key: {'kind': 'model'} for key in [*checks, A]}
        self.put('formal-coverage.json', inventory)
        args = ('--jobs', '2', '--serial', 'exclusive')
        self.formal(*args, '--plan')
        self.assertFalse((self.root / '.work').exists())
        rendezvous = Barrier(2, timeout=10)
        lock, active, finished, folders = Lock(), set(), set(), set()
        launch = formal.invoke_command

        def coordinated(argv, env, scope, check, tmp, stream, policy):
            with lock:
                if check == 'exclusive':
                    self.assertEqual(finished, set(checks[:-1]))
                    self.assertFalse(active)
                if check == A:
                    self.assertIn('exclusive', finished)
                self.assertNotIn(tmp, folders)
                folders.add(tmp)
                active.add(check)
                self.assertLessEqual(len(active), 2)
            if check in checks[:-1]:
                rendezvous.wait()
            result = launch(argv, env, scope, check, tmp, stream, policy)
            with lock:
                active.remove(check)
                finished.add(check)
            return result

        with patch.object(formal, 'invoke_command', coordinated):
            self.formal(*args, '--scope', 'required')
        receipt = self.root / formal.OUTPUT / 'formal.json'
        batch = formal.read(receipt)
        self.assertEqual(list(batch['results']), [*checks, A])
        self.assertEqual(batch['metrics']['jobs'], 2)
        times = batch['metrics']['timeline']
        self.assertEqual(set(times), {*checks, A})
        for left, right in (('one', 'two'), ('three', 'four')):
            self.assertLess(max(times[k]['start_ms'] for k in (left, right)),
                            min(times[k]['end_ms'] for k in (left, right)))
        self.assertLessEqual(max(times[k]['end_ms'] for k in checks[:-1]), times['exclusive']['start_ms'])
        self.assertLessEqual(times['exclusive']['end_ms'], times[A]['start_ms'])
        self.assertLessEqual(times[A]['end_ms'], batch['metrics']['execute_ms'])
        for key in checks:
            log = self.root / batch['results'][key]['evidence']
            self.assertEqual(log.read_text().splitlines()[-1], key)
        self.assertTrue(all(not path.exists() for path in folders))
        self.runs(A)
        self.formal(*args)
        reused = formal.read(receipt)['metrics']
        self.assertEqual(reused['reused'], 6)
        self.assertEqual(reused['timeline'], {})
        self.coverage('--strict')
        self.put(f'config/{B}.txt', '6')
        self.formal(*args, expected=1)
        self.runs()
        batch = formal.read(receipt)
        self.assertEqual(batch['results'][A]['run']['origin'], 'reused')
        self.assertTrue(all(batch['results'][key]['status'] == 'failed' for key in checks))
        self.put(self.file(B, 'check.py'), (self.root / self.file(B, 'check.py')).read_text() +
                 "\nif sys.argv[2] == 'one': Path('rules.py').write_text('limit = 12')\n")
        self.put(f'config/{B}.txt', '3')
        self.assertIn('입력이 바뀌었습니다', self.formal(*args, expected=2))
        self.assertFalse(receipt.exists())
        self.coverage('--strict', expected=1)

    def test_bad_parallel_selection_cannot_start_checks(self):
        for count in ('0', '-1', '33', 'two'):
            with self.subTest(count=count), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                formal.main(['--jobs', count])
            self.assertEqual(error.exception.code, 2)
        self.formal('--jobs', '2', '--serial', 'missing', expected=2)
        for check in ('missing', A):
            self.assertIn('--serial', self.formal('--scope', 'required', '--serial', A, '--serial', check, expected=2))
        self.runs()

    def test_measurements_separate_new_work_from_reused_results(self):
        self.put(self.file(A, 'check.py'), CHECK + '''
import os
Path(os.environ['FORMAL_WORKLOAD']).write_text(
    '{"states": 8, "depth": 3, "bounds": "limit=4", "checked_predicates": ["Limit"]}')
''')
        receipt = self.root / '.work/reports/formal/formal.json'
        self.formal()
        first = formal.read(receipt)
        stats = first['metrics']
        self.assertEqual((stats['executed'], stats['reused'], stats['reuse_percent']), (2, 0, 0))
        self.assertIsNone(stats['target'])
        self.assertEqual(stats['selection_percent'], 100)
        self.assertGreaterEqual(stats['elapsed_ms'], stats['execute_ms'])
        self.assertGreater(stats['hashed_bytes'], 0)
        self.assertGreaterEqual(stats['files'], stats['hashed_files'])
        for phase in ('collect_ms', 'plan_ms', 'execute_ms', 'recheck_ms'):
            self.assertGreaterEqual(stats[phase], 0)
        run = first['results'][A]['run']
        self.assertEqual(run['workload'], {'states': 8, 'depth': 3, 'bounds': 'limit=4', 'checked_predicates': ['Limit']})
        self.assertGreaterEqual(run['duration_ms'], 0)
        self.formal('--plan')
        self.assertEqual(formal.read(receipt), first)
        self.formal()
        stats = formal.read(receipt)['metrics']
        self.assertEqual((stats['executed'], stats['reused'], stats['reuse_percent']), (0, 2, 100))
        self.assertEqual(stats['selection_percent'], 0)
        self.assertGreaterEqual(stats['elapsed_ms'], stats['collect_ms'])
        self.assertEqual((stats['execute_ms'], stats['recheck_ms']), (0, 0))
        self.put(f'config/{B}.txt', '2')
        self.formal()
        second = formal.read(receipt)
        stats = second['metrics']
        self.assertEqual((stats['executed'], stats['reused'], stats['reuse_percent']), (1, 1, 50))
        self.assertEqual(stats['selection_percent'], 50)
        self.assertEqual(second['results'][A]['run'], dict(run, origin='reused'))
        self.assertIn(f'config/{B}.txt', stats['reasons'][B])
        self.coverage('--strict')
        self.put('entry.py', 'from product import limit')
        self.formal()
        self.assertEqual(formal.read(receipt)['metrics']['unclassified_changes'], ['entry.py'])
        self.runs(A, B, B, A, B)
        self.formal('--skill', A)
        stats = formal.read(receipt)['metrics']
        self.assertEqual((stats['target'], stats['selection_percent']), (A, 100))
        self.runs(A)

    def input_cost(self):
        """The receipt's input cost, after checking that the two sources add up to what each stage read."""
        metrics = formal.read(self.root / formal.OUTPUT / 'formal.json')['metrics']
        cost = metrics['input_cost']
        for stage, prefix in (('collect', ''), ('recheck', 'recheck_')):
            if cost[stage] is None:
                continue
            for field in ('files', 'bytes'):
                self.assertEqual(cost[stage]['unclassified'][field] + cost[stage]['other'][field],
                                 metrics[f'{prefix}hashed_{field}'])
        return cost, cost['unclassified'], {row['path']: row for row in cost['unclassified']['paths']}

    def test_unclassified_cost_is_attributed_to_paths_changes_and_reruns(self):
        for name, text in (('src/declared.py', 'd'), ('src/caller.py', 'four'), ('src/gone.py', 'x')):
            self.put(name, text)
        manifest = self.root / self.file(A, 'manifest.json')
        data = formal.read(manifest)
        data['inputs'].append('src/declared.py')
        self.put(manifest, data)

        self.formal()
        cost, summary, rows = self.input_cost()
        # Nothing to compare with yet is unknown, not "no change".
        self.assertEqual((summary['changed'], summary['rerun'], rows['src']['changed']), (None, None, None))
        self.assertEqual((rows['src']['files'], rows['src']['bytes'], rows['src']['registered']), (2, 5, 1))
        for stage in ('collect', 'recheck'):
            self.assertEqual((cost[stage]['unclassified']['files'], cost[stage]['unclassified']['bytes']),
                             (summary['files'], summary['bytes']))

        self.formal()
        cost, summary, rows = self.input_cost()
        self.assertIsNone(cost['recheck'])
        self.assertEqual(summary['changed'], {'added': 0, 'modified': 0, 'removed': 0})
        self.assertEqual(summary['rerun'], {'checks': 0, 'check_ms': 0})
        self.assertEqual((rows['src']['files'], rows['src']['changed'], rows['src']['recheck_work_ms']), (2, 0, None))

        self.put('src/caller.py', 'changed')
        self.put('lib/new.py', 'n')
        (self.root / 'src/gone.py').unlink()
        output = self.formal('--plan')
        self.assertIn('추가 1 · 수정 1 · 삭제 1', output)
        self.assertIn('통과 검사 2개', output)
        self.formal()
        _, summary, rows = self.input_cost()
        self.assertEqual(summary['changed'], {'added': 1, 'modified': 1, 'removed': 1})
        self.assertEqual(list(rows)[:2], ['src', 'lib'])  # Most changed directory first.
        self.assertEqual((rows['src']['files'], rows['src']['changed']), (1, 2))
        self.assertEqual((rows['lib']['files'], rows['lib']['changed'], rows['lib']['registered']), (1, 1, 0))
        results = formal.read(self.root / formal.OUTPUT / 'formal.json')['results']
        self.assertEqual(summary['rerun'], {
            'checks': 2, 'check_ms': round(sum(item['run']['duration_ms'] for item in results.values()), 3)})

        # A declared change or an earlier failure reruns a check whatever the unclassified files do.
        self.put('src/caller.py', 'again')
        self.put(f'config/{A}.txt', '9')
        self.formal(expected=1)
        self.assertEqual(self.input_cost()[1]['rerun']['checks'], 1)
        self.put('src/caller.py', 'once more')
        self.formal(expected=1)
        self.assertEqual(self.input_cost()[1]['rerun']['checks'], 1)

    def test_bounded_path_breakdown_keeps_totals_and_the_changed_directory(self):
        for index in range(12):
            self.put(f'many/{index:02}/file', 'ab')
        self.formal()
        self.put('many/zz/last', 'c')
        self.formal()
        cost, summary, rows = self.input_cost()
        omitted = summary['omitted']
        self.assertEqual((len(rows), next(iter(rows)), omitted['changed']), (10, 'many/zz', 0))
        self.assertGreater(omitted['paths'], 0)
        for field in ('files', 'bytes'):
            self.assertEqual(sum(row[field] for row in rows.values()) + omitted[field],
                             cost['collect']['unclassified'][field])

    def test_bulk_recheck_catches_rewritten_and_new_unclassified_files(self):
        for i in range(40):
            self.put(f'callers/{i}', 'old')
        for edit in ('''entry = Path('callers/17')
before = entry.stat()
entry.write_text('new')
os.utime(entry, ns=(before.st_atime_ns, before.st_mtime_ns))
''', "Path('callers/extra').write_text('new')"):
            with self.subTest(edit=edit):
                self.put(self.file(A, 'check.py'), CHECK + edit)
                self.assertIn('입력이 바뀌었습니다', self.formal('--skill', A, expected=2))
                self.assertFalse((self.root / formal.OUTPUT / 'formal.json').exists())
                self.assertFalse((self.root / formal.OUTPUT / A / 'last.json').exists())

    def test_shared_inputs_are_stored_once_and_damage_invalidates_reuse(self):
        self.property_suite()
        self.put('unknown.txt', 'alpha')
        self.formal()
        self.runs(A, B)
        folder = self.root / formal.OUTPUT
        refs = [formal.read(folder / name / 'last.json')['record']['inputs']['미분류 경로'] for name in (A, B)]
        self.assertEqual(refs[0], refs[1])
        shared = folder / 'inputs' / f'{refs[0]}.json'
        self.assertEqual(list(shared.parent.iterdir()), [shared])
        self.assertIn('unknown.txt', formal.read(shared))
        self.assertNotIn('implementation.py', formal.read(shared))
        stats = formal.read(folder / 'formal.json')['metrics']
        self.assertLess(stats['hashed_files'], stats['files'])
        for damage in ('corrupt', 'missing'):
            if damage == 'corrupt':
                shared.write_bytes(b'{}')
            else:
                shared.unlink()
            self.assertIn('공통 입력 지문', self.formal('--plan'))
            self.coverage(expected=0)
            self.assertCountEqual(formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)['missing_results'], [A, B])
            self.formal()
            self.runs(A, B)
            self.assertIn('unknown.txt', formal.read(shared))
        self.formal()
        self.runs()

    def test_isolated_defect_is_detected_without_replacing_normal_results(self):
        self.property_suite()
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        data = formal.read(self.root / 'formal-coverage.json')
        data['mutations'] = {'lower-limit': {
            'axis': 'properties', 'target': 'limit', 'check': 'orders/limit',
            'description': '한도를 2로 잘못 내림', 'expected': 'amount-within-limit'}}
        self.put('formal-coverage.json', data)
        check = PROPERTY_CHECK.replace('self.assertLessEqual(value, limit)',
                                       'self.assertLessEqual(value, limit, "amount-within-limit")')
        self.put('tests/properties/check.py', check)
        self.cmd('just', 'formal')
        self.cmd('just', 'properties')
        normal = formal.read(self.root / formal.OUTPUT / 'properties.json')['properties']['orders/limit']
        self.put('.work/mutant/implementation.py', 'limit = 2')
        self.put('.work/mutant/check.py', check + 'unittest.main(argv=sys.argv[:1])')
        log = self.cmd(sys.executable, '.work/mutant/check.py', 'native', expected=1)
        self.assertIn('AssertionError', log)
        self.assertIn('amount-within-limit', log)
        self.put('.work/mutant/failed.log', log)
        self.put('.work/mutations.json', {'revision': 'v1', 'mutations': {'lower-limit': {
            'check': 'orders/limit', 'baseline_run': normal['run']['id'],
            'baseline_input_hash': normal['run']['input_hash'], 'status': 'failed',
            'failure': 'amount-within-limit', 'evidence': '.work/mutant/failed.log'}}})
        self.cmd('just', 'formal-coverage', '--results', '.work/reports/formal/formal.json',
                 '--results', '.work/reports/formal/properties.json', '--mutations', '.work/mutations.json', '--strict')
        summary = formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)
        self.assertEqual(summary['mutations']['items']['lower-limit']['verdict'], 'detected')
        self.assertEqual(summary['properties']['results']['orders/limit'], normal)
        self.assertEqual(summary['properties']['rules']['limit']['status'], 'passed')
        self.cmd('just', 'formal-coverage', '--current', '--strict')
        summary = formal.read(self.root / formal_coverage.DEFAULT_OUTPUT)
        self.assertEqual(summary['mutations']['summary']['properties']['not_run'], 1)

    def test_just_targets_forward_selection_and_reporting_options(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        self.cmd('just', 'formal', '--plan', '--jobs', '2', '--serial', A)
        self.runs()
        self.cmd('just', 'formal', '--subsystem', 'orders')
        self.runs(A)
        self.cmd('just', 'formal')
        self.runs(B)
        tests = '.work/tests.json'
        self.put(tests, {'revision': 'v1', 'tests': {
            'order': {'scenarios': ['limits.md:SCN-1'], 'status': 'failed', 'evidence': 'ci/log'}}})
        args = ('--current', '--strict', '--require-reviewed', '--scenario-results', tests)
        self.cmd('just', 'formal-coverage', *args, expected=1)
        self.cmd('just', 'formal-coverage', *args, '--check', expected=1)
        summary = self.root / '.work/reports/formal-coverage/summary.json'
        entry = json.loads(summary.read_bytes())['scenarios']['limits.md:SCN-1']
        self.assertEqual(entry['test_status'], 'failed')
        self.assertEqual(entry['rules']['limit']['design']['status'], 'passed')
        summary.rename(self.root / '.work/before.json')
        self.cmd('just', 'formal-coverage', '--current', '--strict', '--scenario-baseline', '.work/before.json')
        self.assertEqual(json.loads(summary.read_bytes())['scenario_changes'], {})
        self.runs()


if __name__ == '__main__':
    unittest.main()
