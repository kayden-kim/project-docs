# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Exercise skill selection and current coverage in an isolated Git work tree."""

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
import formal_coverage


SOURCE = Path(__file__).resolve().parent
A = 'verify-orders'
B = 'verify-balances'
CHECK = '''from pathlib import Path
import sys
from product import limit

name = sys.argv[1]
with Path('.work/runs').open('a') as log:
    print(name, file=log)
value = int(Path(f'config/{name}.txt').read_text())
print(value)
if value > limit:
    sys.exit(1)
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
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.env.update(PYTHONUTF8='1', FORMAL_REGION='us')
        self.cmd('git', 'init', '-q')
        (self.root / 'scripts').mkdir()
        schema = self.root / formal.MANIFEST_SCHEMA
        schema.parent.mkdir(parents=True)
        shutil.copyfile(SOURCE.parent / formal.MANIFEST_SCHEMA, schema)
        for file in ('formal.py', 'formal_coverage.py', 'formal_python.py'):
            shutil.copyfile(SOURCE / file, self.root / 'scripts' / file)
        self.put('product.py', 'from rules import limit')
        self.put('rules.py', 'limit = 4')
        self.put('.gitignore', '/.work/\n')
        self.put('README.md', 'Overview')
        self.put('formal-coverage.json', {'revision': 'v1', 'rules': [
            {'id': 'limit', 'source': 'rules', 'basis': 'SCN-1', 'description': 'limit',
             'coverage': 'direct', 'checks': [A, B]}]})
        for skill in (A, B):
            self.put(f'config/{skill}.txt', '3')
            self.put(self.file(skill, 'SKILL.md'), '# ' + skill)
            self.put(self.file(skill, 'coverage.json'), {'sync_commit': 'base'})
            self.put(self.file(skill, 'check.py'), CHECK)
            self.put(self.file(skill, 'manifest.json'), {
                'schema_version': 1,
                'inputs': [f'config/{skill}.txt', 'product.py', 'rules.py', 'scripts/formal_python.py'],
                'env': ['FORMAL_REGION'] if skill == A else [],
                'commands': {skill: [sys.executable, 'scripts/formal_python.py', self.file(skill, 'check.py'), skill]},
            })

    def file(self, skill, name):
        return f'.agents/skills/{skill}/{name}'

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
        path = self.root / '.work/runs'
        self.assertCountEqual(path.read_text().splitlines() if path.exists() else [], names)
        path.unlink(missing_ok=True)

    def test_only_changed_inputs_run_and_single_skill_does_not_clear_other_changes(self):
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
        self.formal('--skill', B)
        self.runs(B)
        self.formal()
        self.runs(A)
        self.put(self.file(B, 'check.py'), CHECK + '\nprint(limit)')
        self.formal()
        self.runs(B)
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

    def test_unobserved_execution_and_damaged_evidence_are_not_reused(self):
        path = self.root / self.file(A, 'manifest.json')
        data = json.loads(path.read_text())
        data['commands'][A] = [sys.executable, '-c', 'print(42)']
        self.put(path, data)
        self.formal()
        self.assertIn(f'실행 {A}', self.formal('--plan'))
        self.coverage('--strict', expected=1)
        self.put(f'.work/reports/formal/{B}/1.log', 'broken')
        self.formal()
        self.runs(B, B)
        self.put(f'.work/reports/formal/{B}/last.json', '{')
        self.formal()
        self.runs(B)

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
        self.formal('--skill', A, expected=1)
        self.runs(A)
        self.coverage('--strict', expected=1)
        (self.root / '.work/interrupt').unlink()
        self.formal()
        self.runs(A)

    def test_just_targets_forward_selection_and_reporting_options(self):
        shutil.copyfile(SOURCE.parent / 'justfile', self.root / 'justfile')
        self.cmd('just', 'formal', '--plan')
        self.runs()
        self.cmd('just', 'formal', '--skill', A)
        self.runs(A)
        self.cmd('just', 'formal')
        self.runs(B)
        self.cmd('just', 'formal-coverage', '--current', '--strict')
        self.cmd('just', 'formal-coverage', '--current', '--check')
        self.runs()


if __name__ == '__main__':
    unittest.main()
