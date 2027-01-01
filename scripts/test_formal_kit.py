# /// script
# requires-python = ">=3.11"
# ///
"""Install from real commits into disposable products, never from a dirty template checkout."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from formal_guard import parse_evidence
from test_formal_workspace import ci_checkout


ROOT = Path(__file__).resolve().parents[1]
KIT = 'scripts/formal_kit.py'
LOCK = 'formal-kit.lock.json'
PRODUCT = '''set windows-shell := ["cmd.exe", "/D", "/C"]
formal_inventory := '--require-inventory'
formal_evidence := ''
import 'formal-kit.just'

verify: formal-kit-check formal-verify
'''


class KitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = ROOT / '.work/tmp'
        work.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work, prefix='kit-')
        cls.addClassCleanup(tmp.cleanup)
        cls.source = Path(tmp.name).resolve() / 'template clone'
        cls.source.mkdir()
        cls.env = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_') and key not in ('PYTHONPATH', 'FORMAL_CI_JOB_ID')}
        cls.env.update(PYTHONUTF8='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        subprocess.run(['git', 'init', '-q'], cwd=cls.source, env=cls.env, check=True)
        sources = [*ROOT.glob('scripts/formal*.py'), ROOT / 'scripts/docs_check.py', ROOT / 'justfile',
                   ROOT / 'docs/templates/formal-manifest.v1.schema.json', ROOT / 'tests/native/tlc_check.py']
        names = []
        for path in sources:
            relative = path.relative_to(ROOT)
            (cls.source / relative.parent).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, cls.source / relative)
            names.append(relative.as_posix())

        def snapshot():
            subprocess.run(['git', 'update-index', '--add', '--', *names], cwd=cls.source, env=cls.env, check=True)
            return ci_checkout(cls.source, cls.env.copy())['commit']

        cls.first = snapshot()
        runner = cls.source / 'scripts/formal.py'
        with runner.open('ab') as stream:
            stream.write(b'\n# next release\n')
        cls.second = snapshot()
        runner.write_text('raise RuntimeError("dirty tree")', encoding='utf-8')

    def setUp(self):
        self.env = self.env.copy()
        self.env.pop('FORMAL_GUARD_SHA256', None)
        tmp = tempfile.TemporaryDirectory(dir=self.source.parent, prefix='product ')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.run(['git', 'init', '-q'], cwd=self.root, env=self.env, check=True)
        self.write('.gitignore', '/.work/\n')
        self.write('justfile', PRODUCT.partition('verify:')[0])

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding='utf-8', newline='\n')
        return path

    def command(self, *args, code=0):
        proc = subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stdout + proc.stderr

    def kit(self, *args, code=0):
        return self.command(sys.executable, '-B', self.source / KIT, *args, code=code)

    def install(self, *features, commit=None, code=0):
        return self.kit('install', self.root, '--commit', commit or self.first, '--features', *features, code=code)

    def test_cost_tools_work_without_installing_the_runner(self):
        self.install('effort', 'history')
        self.write('intervals.json', [dict(rule='refund', change='retry', actor='worker', kind='agent',
                                           activity='review', start='2026-01-01T00:00Z', end='2026-01-01T00:02Z')])
        report = self.command(sys.executable, '-B', 'scripts/formal_effort.py', 'intervals.json', '--rule', 'refund')
        self.assertEqual(json.loads(report)['changes']['retry']['agent']['actor_seconds'], 120)
        self.write('history.json', dict(repository='.', sides={}, defects={}, rounds=0, runs=[]))
        error = self.command(sys.executable, '-B', 'scripts/formal_history.py', 'history.json', code=2)
        self.assertIn('rounds', error)

    def test_pinned_product_verifies_without_template_or_global_imports(self):
        self.write('justfile', PRODUCT)
        self.write('tests/properties/manifest.json', {
            'schema_version': 1, 'inputs': ['scripts/formal_python.py', 'balance.py'],
            'commands': {'refund': ['python', 'scripts/formal_python.py', 'balance.py']}})
        self.write('balance.py', '''import unittest
class Refund(unittest.TestCase):
    def test_once(self):
        self.assertEqual(10 - 3, 7)
''')
        self.write('docs/specs/orders.md', '''| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1 | 환불한 금액을 뺀다 |
''')
        self.write('formal-coverage.json', {
            'revision': 'v1', 'check_policy': {'refund': {'kind': 'test'}},
            'rules': [{'id': 'balance', 'source': 'orders', 'description': 'refund',
                       'scenarios': ['orders.md:SCN-1'], 'coverage': 'not_applicable', 'note': 'no model',
                       'properties': {'coverage': 'direct', 'checks': ['refund']}}]})
        features = ('properties', 'formal-verify', 'formal-impact', 'python')
        self.install(*features)
        self.command('just', 'verify')
        self.command('just', 'formal_evidence=--jobs 2', 'formal-verify')
        receipt = self.root / '.work/reports/formal/completion.json'
        self.assertEqual(json.loads(receipt.read_bytes())['jobs'], 2)
        self.assertIn('refund', self.command('just', 'formal-impact', '--rule', 'balance', '--json'))
        report = self.root / '.work/reports/formal-coverage/summary.json'
        self.assertEqual(json.loads(report.read_bytes())['properties']['results']['refund']['status'], 'passed')
        self.assertFalse((self.root / 'scripts/formal_native.py').exists())
        self.assertEqual((self.root / 'justfile').read_text(encoding='utf-8'), PRODUCT)
        self.kit('check', '--source', self.source, '--commit', self.first, '--features', *features)
        self.write('scripts/formal_python.py', 'raise RuntimeError("drift")')
        self.assertIn('scripts/formal_python.py', self.command('just', 'verify', code=1))

    def wire(self, verify='verify: formal-kit-check formal-verify', evidence="''",
             inventory="'--require-inventory'", extra=''):
        self.write('justfile', f'''set windows-shell := ["cmd.exe", "/D", "/C"]
formal_inventory := {inventory}
formal_evidence := {evidence}
import 'formal-kit.just'

{verify}
{extra}''')

    def rules(self, design=True, **protection):
        row = {'id': 'r', 'source': 's', 'description': 'd', 'scenarios': [], 'basis': 'b',
               'properties': {'coverage': 'direct', 'checks': ['unit']},
               **({'coverage': 'direct', 'checks': ['model']} if design
                  else {'coverage': 'not_applicable', 'note': 'n'})}
        policy = {'unit': {'kind': 'test'}, **({'model': {'kind': 'model'}} if design else {})}
        data = {'revision': 'v1', 'rules': [row], 'check_policy': policy,
                'protection': {'rules': [], 'scenarios': [], **protection}}
        if mutations := protection.get('mutations'):
            policy['unit']['test_ids'] = ['Refund.test_once']
            data['mutations'] = {name: {'axis': 'properties', 'target': 'r', 'check': 'unit',
                                        'description': 'remove duplicate check', 'expected': 'double-refund'}
                                 for name in mutations}
        self.write('formal-coverage.json', data)

    def test_completion_wiring_is_checked_without_running_the_product(self):
        self.install('properties', 'formal-verify')
        self.wire()
        self.assertIn('formal-coverage.json', self.kit('check', code=1))
        self.write('formal-coverage.json', {'revision': 'v1', 'rules': [], 'check_policy': {}})
        self.assertIn('필수 검사가 없습니다', self.kit('check', code=1))
        self.rules()
        self.assertIn('formal 기능', self.kit('check', code=1))
        self.rules(design=False)  # An unused axis needs no recipe.
        self.kit('check')

        self.install('formal', 'properties', 'formal-verify')
        self.rules()
        self.command('just', 'formal-kit-check')
        self.assertFalse((self.root / 'scripts/__pycache__').exists())
        self.wire('alias verify := ci\nci: lint formal-verify\nlint: formal-kit-check')
        self.kit('check')
        for verify in ('verify: formal-verify formal-kit-check', 'verify: formal-verify && formal-kit-check',
                       'verify: formal-kit-check', 'verify:\n    just formal-kit-check\n    just formal-verify'):
            with self.subTest(verify=verify):
                self.wire(verify)
                self.assertIn('의존 관계', self.kit('check', code=1))
        self.wire(inventory="''")
        self.assertIn('formal_inventory', self.kit('check', code=1))
        self.wire(evidence="'--jobs 32 --serial model --serial unit'")
        self.kit('check')
        for serial in ('--serial missing', '--serial unit --serial unit', '--serial @file'):
            self.wire(evidence=f"'{serial}'")
            self.assertIn('--serial', self.kit('check', code=1))
        for evidence in ("'--guard'", "'--guard --guard'", "'--results a.json'", "'--guard a.json --guard b.json'",
                         "'--jobs 0'", "'--jobs 33'", "'--jobs 1 --jobs 2'", "'--help'",
                         "'--guard a.json & echo ran > marker'", '`echo ran > marker`'):
            with self.subTest(evidence=evidence):
                self.wire(evidence=evidence)
                self.assertIn('formal_evidence', self.kit('check', code=1))
        self.assertFalse((self.root / 'marker').exists())
        for name, override in (('formal-verify', 'set allow-duplicate-recipes\nformal-verify:\n    @echo ok'),
                               ('_formal-verify',
                                'set allow-duplicate-recipes\n_formal-verify value:\n    @echo ok'),
                               ('formal_python', "set allow-duplicate-variables\nformal_python := 'echo'")):
            with self.subTest(override=name):
                self.wire(extra=override)
                self.assertIn(f'덮어썼습니다: {name}', self.kit('check', code=1))
        self.write('formal-coverage.json', '{}')
        self.wire()
        self.kit('check', code=2)

    def test_completion_options_have_one_grammar(self):
        parsed = parse_evidence('--jobs 32 --guard .work/before.json --scenario-target _accept '
                                '--mutation-target mutate-1 ')
        self.assertEqual((parsed.jobs, parsed.guard, parsed.scenario_target, parsed.mutation_target),
                         (32, '.work/before.json', '_accept', 'mutate-1'))
        for value in ('--jobs 0', '--jobs 33', '--jobs 04', '--jobs +4', '--jobs', '--jobs 1 --jobs 1',
                      '--guard a --guard a', '--scenario-target a --scenario-target b',
                      '--mutation-target a --mutation-target b', '--guard', '--guard -x', '--guard=-x',
                      '--guard a:b', '--guard a\\b', '--guard %PATH%', '--scenario-target 1x',
                      '--mutation-target a.b', '--job 2', '--results a.json', '--evidence-env', 'extra', '--',
                      '-h', '--help'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_evidence(value)

    def test_runtime_refuses_hostile_or_malformed_options_before_running_anything(self):
        self.install('formal', 'properties', 'formal-verify')
        self.wire(extra='cli *args:\n    @{{formal_python}} scripts/formal_verify.py {{args}}')
        for value in ('--guard a.json & echo ran > marker', '--guard a.json; echo ran > marker',
                      '--guard a.json | echo ran > marker', '--guard "a.json" & echo ran > marker',
                      '--guard $(echo ran > marker)', '--guard `echo ran > marker`', '--guard %COMSPEC%',
                      '--scenario-target x&&echo>marker', '--jobs 1\necho ran > marker',
                      '--jobs 1 --jobs 2', '--unknown x', '--help'):
            with self.subTest(value=value):
                self.assertIn('formal_evidence', self.command('just', f'formal_evidence={value}',
                                                              'formal-verify', code=2))
        for args in (('--jobs', '1', '--jobs', '2'), ('--guard', 'a', '--guard', 'b'), ('--job', '2'),
                     ('--jobs', '33'), ('--scenario-target', 'a.b'), ('--evidence-env', '--jobs', '2')):
            with self.subTest(args=args):
                self.command('just', 'cli', *args, code=2)
        self.assertIn('--mutation-target', self.command('just', 'cli', '--help'))
        self.assertFalse((self.root / 'marker').exists())
        self.assertFalse((self.root / '.work').exists())

    def test_protection_requires_its_guard_and_producers(self):
        self.install('formal', 'properties', 'formal-verify')
        guard = "'--guard .work/before.json'"  # Provisioned with the evidence; need not exist yet.
        self.rules(rules=['r'])
        self.wire()
        self.assertIn('--guard', self.kit('check', code=1))
        self.wire(evidence=guard)
        self.assertIn('FORMAL_GUARD_SHA256', self.kit('check', code=1))
        self.env['FORMAL_GUARD_SHA256'] = 'a' * 64
        self.kit('check')
        # The pinned policy lives outside the proposed product changes.
        self.rules()
        self.wire()
        self.assertIn('--guard', self.command('just', 'formal-kit-check', code=1))
        self.wire(evidence=guard)
        self.kit('check')

        self.rules(scenarios=['orders.md:SCN-1'], mutations=['m'])
        output = self.kit('check', code=1)
        self.assertIn('--scenario-target', output)
        self.assertIn('--mutation-target', output)
        evidence = "'--guard .work/before.json --scenario-target accept --mutation-target mutate'"
        self.wire(evidence=evidence, extra='accept:\n    @echo no-output-argument')
        output = self.kit('check', code=1)
        self.assertIn('결과 경로 인수 하나를 받는 타깃이어야 합니다: accept', output)
        self.assertIn('타깃이 없습니다: mutate', output)
        self.wire(evidence=evidence, extra='alias accept := collect\ncollect out:\n    @echo {{out}}\n'
                                           'mutate out mode="full":\n    @echo {{out}} {{mode}}')
        self.kit('check')

    def files(self):
        return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in self.root.rglob('*')
                if path.is_file() and '.git' not in path.relative_to(self.root).parts}

    def diagnose(self, status, code):
        before = self.files()
        output = self.kit('diagnose', self.root, code=code)
        self.assertIn(f'상태: {status}:', output)
        self.assertEqual(self.files(), before)  # No install, product run or bytecode.
        return output

    def test_diagnosis_asks_nothing_of_a_product_with_ordinary_tests(self):
        self.write('justfile', 'verify:\n    echo ran > marker\n')
        output = self.diagnose('not-adopted', 0)
        self.assertNotIn(' install ', output)
        # A pin from the trusted job means the list was adopted; deleting it is not a return to the minimum.
        self.env['FORMAL_GUARD_SHA256'] = 'a' * 64
        self.assertIn('formal-coverage.json', self.diagnose('misconfigured', 1))

    def test_diagnosis_derives_the_minimum_setup_from_the_rule_list(self):
        self.rules(design=False)
        self.wire('verify:\n    echo ran > marker')
        self.write('justfile', (self.root / 'justfile').read_text(encoding='utf-8').replace(
            "import 'formal-kit.just'", ''))
        output = self.diagnose('not-installed', 1)
        self.assertIn('--features formal-verify properties\n', output)
        self.assertIn("formal_evidence := ''", output)

        self.rules(rules=['r'], scenarios=['orders.md:SCN-1'], mutations=['m'])
        output = self.diagnose('not-installed', 1)
        self.assertIn('--features formal formal-verify properties\n', output)
        self.assertIn("formal_evidence := '--guard <", output)
        self.assertIn('--scenario-target <', output)
        self.assertIn('--mutation-target <', output)

        self.rules()
        data = json.loads((self.root / 'formal-coverage.json').read_bytes())
        data['check_policy']['unit']['native_inputs'] = 'node'
        self.write('formal-coverage.json', data)
        self.assertIn('--features formal formal-verify native properties\n', self.diagnose('not-installed', 1))
        self.write('formal-coverage.json', '{}')
        self.kit('diagnose', self.root, code=2)

    def test_diagnosis_distinguishes_configured_policy_from_absent_or_stale_evidence(self):
        self.write('justfile', 'verify:\n    echo ran > marker\n')
        self.rules(rules=['r'])
        path = self.root / 'formal-coverage.json'
        data = json.loads(path.read_bytes())
        data['rules'].append({'id': 'unreviewed', 'description': 'retry', 'coverage': 'none',
                              'source': 'orders', 'scenarios': [], 'basis': 'contract', 'note': 'no model'})
        self.write('formal-coverage.json', data)
        output = self.diagnose('not-installed', 1)
        for note in ('보호: 규칙 1개', '설계 규칙: 미분류 0개 · 대응 없음 1개', '구현 규칙: 미분류 1개',
                     'model · required_predicates 누락', 'unit · test_ids 누락', '집계 보고서 없음'):
            self.assertIn(note, output)
        report = '.work/reports/formal-coverage/summary.json'
        self.write(report, {'inventory_hash': 'f' * 64})
        self.assertIn('일치하는 보고서 없음', self.diagnose('not-installed', 1))
        self.write(report, '{')
        self.assertIn('읽을 수 없음', self.diagnose('not-installed', 1))
        self.write(report, {'revision': 'v1', 'inventory_hash': hashlib.sha256(path.read_bytes()).hexdigest(),
                            'rules': {'r': {'status': 'failed'}}, 'properties': {'rules': {'r': {'status': 'passed'}}},
                            'scenario_execution': {'tests': {'not_reported': 3}, 'linked_without_checks': ['t']}})
        output = self.diagnose('not-installed', 1)
        self.assertIn('설계 규칙 통과 근거 없음 1개', output)
        self.assertNotIn('구현 규칙 통과 근거 없음', output)
        self.assertIn('규칙만 연결 1개 · 일반 시험 미제출 3개', output)

    def test_diagnosis_offers_protection_candidates_only_from_the_matching_summary(self):
        self.write('justfile', 'verify:\n    echo ran > marker\n')

        def rule(name, design, code, **extra):
            def mapped(checks):
                return ({'coverage': 'direct', 'checks': checks} if checks
                        else {'coverage': 'none', 'note': 'n'})
            return {'id': name, 'source': 's', 'description': 'd', 'scenarios': [], 'basis': 'b',
                    **mapped(design), 'properties': mapped(code), **extra}

        policy = {'theorem': {'kind': 'proof'}, 'lemma': {'kind': 'proof', 'required_predicates': ['L']},
                  'quick': {'kind': 'test'}, 'suite': {'kind': 'test'},
                  'random': {'kind': 'generated', 'test_ids': ['t.one', 't.two'],
                             'required_test_classes': {'t.one': {'retry': 1}}}}
        inventory = self.write('formal-coverage.json', {
            'revision': 'v1', 'check_policy': policy, 'protection': {'rules': ['paid'], 'scenarios': []},
            'rules': [rule('paid', ['theorem'], ['random'],
                           boundaries=[{'id': 'lost', 'description': 'd', 'coverage': 'none', 'note': 'n'}]),
                      rule('stock', ['lemma'], ['quick', 'suite']),
                      rule('ship', [], ['quick', 'suite'])]})

        def result(duration, origin='executed', collected=1, **workload):
            return {'collected': collected, 'run': {'origin': origin, 'duration_ms': duration, 'workload': workload}}

        summary = {'revision': 'v1', 'inventory_hash': hashlib.sha256(inventory.read_bytes()).hexdigest(),
                   'results': {'theorem': result(5, checked_predicates=['Safe'])},
                   'properties': {'results': {
                       'quick': result(1000, collected=2),
                       'suite': result(9000, collected=3),
                       'random': result(20, test_class_hits={'t.two': {'timeout': 4}})}}}
        report = '.work/reports/formal-coverage/summary.json'
        self.write(report, summary)
        output = self.diagnose('not-installed', 1)
        self.assertIn('theorem · required_predicates 누락 (proof; 설계 paid; 보호 규칙 paid; 보고된 명제: Safe)', output)
        self.assertIn('random · bindings 누락 (generated; 구현 paid; 보호 규칙 paid)', output)
        self.assertNotIn('lemma · ', output)
        self.assertIn('     - 설계 paid/lost(none) · 보호 규칙의 대응 없는 행\n'
                      '     - 구현 paid/lost(unclassified) · 보호 규칙의 대응 없는 행', output)
        self.assertIn('suite (test) · 규칙 2개 · 시험 3개 · 9.0s: test_ids 지정', output)
        self.assertIn('보호 전 대응 필요: 설계 ship(none)', output)
        self.assertLess(output.index('suite (test)'), output.index('quick (test)'))
        self.assertIn('random: required_test_classes 없는 시험 t.two [보고된 분류: timeout]', output)

        # Carried-over or malformed observations are not candidates; inventory-derived blockers remain.
        summary['results']['theorem'] = result(5, checked_predicates='Safe')
        summary['properties']['results']['suite'] = result(9000, origin='previous', collected=3)
        summary['properties']['results']['random'] = {'collected': 1}
        self.write(report, summary)
        output = self.diagnose('not-installed', 1)
        self.assertNotIn('보고된', output)
        self.assertNotIn('9.0s', output)
        self.write(report, summary | {'inventory_hash': 'f' * 64})
        output = self.diagnose('not-installed', 1)
        self.assertNotIn('1.0s', output)
        self.assertIn('theorem · required_predicates 누락 (proof; 설계 paid; 보호 규칙 paid)\n', output)
        self.assertIn('설계 paid/lost(none)', output)

    def preflight(self, code, *args):
        before = self.files()
        output = self.kit('diagnose', self.root, '--json', *args, code=code)
        self.assertEqual(self.files(), before)
        return json.loads(output)

    def test_impossible_policy_fails_preflight_of_a_configured_product_with_every_id(self):
        self.install('formal', 'formal-verify')
        self.wire()
        names = [f'theorem-{index}' for index in range(7)]
        self.write('formal-coverage.json', {
            'revision': 'v1', 'check_policy': {name: {'kind': 'proof'} for name in names},
            'rules': [{'id': 'r', 'source': 's', 'description': 'd', 'scenarios': [], 'basis': 'b',
                       'coverage': 'direct', 'checks': names}]})
        self.kit('check')  # Wiring alone is complete.
        output = self.diagnose('blocked', 1)
        self.assertIn('     - 외 2개', output)
        report = self.preflight(1)
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual([(entry['check'], entry['missing'], entry['rows']) for entry in report['blockers']],
                         [(name, 'required_predicates', [{'axis': 'formal', 'id': 'r'}]) for name in names])

    def test_baseline_blocks_protected_narrowing_and_only_reports_the_rest(self):
        self.write('justfile', 'verify:\n    echo ran > marker\n')
        tag = 'orders.md:SCN-1'

        def row(name, checks, **extra):
            mapped = ({'coverage': 'direct', 'checks': checks} if checks else {'coverage': 'none', 'note': 'n'})
            return {'id': name, 'source': 's', 'description': 'd', 'scenarios': [], 'basis': 'b',
                    'coverage': 'not_applicable', 'note': 'n', 'properties': mapped, **extra}

        paid = row('paid', ['random'], boundaries=[{
            'id': 'lost', 'description': 'd', 'coverage': 'not_applicable', 'note': 'n',
            'properties': {'coverage': 'direct', 'checks': ['random'], 'bindings': {'random': ['t.two']}}}])
        paid['properties']['bindings'] = {'random': ['t.one']}
        old = {'revision': 'v1', 'protection': {'rules': ['paid'], 'scenarios': []},
               'check_policy': {'random': {'kind': 'generated', 'test_ids': ['t.one', 't.two'],
                                           'required_test_classes': {'t.one': {'retry': 2}}},
                                'unit': {'kind': 'test'}},
               'minimums': {'random': {'cases': 100}},
               'rules': [paid, row('stock', ['unit'])]}
        self.write('.work/old.json', old)
        self.write('formal-coverage.json', old)
        baseline = ('--baseline', self.root / '.work/old.json')
        unchanged = self.preflight(1, *baseline)  # Not installed, but nothing is impossible or narrowed.
        self.assertEqual(unchanged['blockers'], [])
        self.assertNotIn('baseline-narrowed', [entry['type'] for entry in unchanged['recommendations']])

        new = json.loads(json.dumps(old))
        del new['rules'][0]['boundaries']
        del new['rules'][0]['properties']['bindings']
        new['check_policy']['random']['required_test_classes']['t.one']['retry'] = 1
        new['minimums']['random']['cases'] = 99
        new['protection'] = {'rules': [], 'scenarios': [tag]}
        new['rules'][1] = row('stock', [], scenarios=[tag])
        new['rules'].insert(1, row('ship', []))  # Listed first, but nobody marked it.
        del new['check_policy']['unit']
        self.write('formal-coverage.json', new)
        report = self.preflight(1, *baseline)
        narrowed = {(entry['id'], entry['message']) for entry in report['blockers']}
        self.assertEqual(narrowed, {
            ('paid', 'protection.rules에서 제거'), ('paid/lost', '행 삭제'),
            ('paid', 'random 연결 시험·명제 삭제: t.one'),
            ('random', 'required_test_classes.t.one.retry 하한 축소 (2 → 1)'),
            ('random', 'minimums.cases 하한 축소 (100 → 99)')})
        advisory = {(entry['axis'], entry['id']) for entry in report['recommendations']
                    if entry['type'] == 'baseline-narrowed'}
        self.assertEqual(advisory, {('properties', 'stock')})
        # A person's mark puts a gap first; the unmarked one is still listed.
        gaps = [(entry['id'], entry['why']) for entry in report['recommendations'] if entry['type'] == 'unmapped']
        self.assertEqual(gaps, [('stock', [f'보호 시나리오 {tag}']), ('ship', [])])

        self.write('.work/old.json', '{}')
        self.assertIn('--baseline', self.kit('diagnose', self.root, *baseline, code=2))

    def test_diagnosis_of_a_partial_installation_keeps_installed_features(self):
        self.rules()
        self.install('formal', 'formal-sync')
        self.wire()
        output = self.diagnose('misconfigured', 1)
        self.assertIn(f'--commit {self.first} --features formal formal-sync formal-verify properties\n', output)

        self.install('formal', 'formal-sync', 'formal-verify', 'properties')
        self.assertNotIn(' install ', self.diagnose('configured', 0))
        self.wire(inventory="''")
        output = self.diagnose('misconfigured', 1)
        self.assertIn('formal_inventory', output)
        self.assertNotIn(' install ', output)

        # Installation would refuse drifted files, so diagnosis must not suggest it.
        self.write('scripts/formal.py', '# local edit')
        output = self.diagnose('misconfigured', 1)
        self.assertIn('수정: scripts/formal.py', output)
        self.assertNotIn(' install ', output)
        (self.root / LOCK).unlink()
        self.assertIn(LOCK, self.diagnose('misconfigured', 1))

    def check_install(self):
        report = self.preflight(1)
        found = [(entry['kind'], entry['name'], entry.get('defined_in'), entry['features'])
                 for entry in report['install_check']['collisions']]
        return report, found

    def test_diagnosis_names_product_owned_files_and_recipes_before_offering_install(self):
        self.rules(design=False)
        justfile = self.write('justfile', '''set windows-shell := ["cmd.exe", "/D", "/C"]
formal_python := 'python'
import 'ci.just'

verify: lint formal-verify
lint:
    @echo lint
''')
        self.write('ci.just', 'formal-verify:\n    @echo own\n')
        self.write('scripts/formal_verify.py', '# product runner')
        self.write('docs/templates', 'product file')
        # An identical copy is adopted by install, whatever its newlines.
        equal = self.root / 'scripts/formal_contract.py'
        equal.write_bytes((self.source / 'scripts/formal_contract.py').read_bytes()
                          .replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        report, found = self.check_install()
        self.assertEqual(found, [
            ('file', 'docs/templates', None, ['formal-verify', 'properties']),
            ('file', 'scripts/formal_verify.py', None, ['formal-verify']),
            ('recipe', 'formal-verify', 'ci.just', ['formal-verify']),
            ('variable', 'formal_python', 'justfile', ['formal-kit'])])
        output = self.diagnose('not-installed', 1)
        self.assertIn('설치 충돌 4개', output)
        self.assertNotIn(' install ', output)
        self.assertIn('기존 `verify: lint formal-verify`의 의존과 본문은 유지', output)
        # A product copy cannot serve as the template it is compared with.
        report = self.preflight(1, '--source', self.root)
        self.assertIsNotNone(report['install_check']['unchecked'])
        self.assertFalse(any(' install ' in line for line in report['guidance']))

        (self.root / 'ci.just').unlink()
        (self.root / 'scripts/formal_verify.py').unlink()
        (self.root / 'docs/templates').unlink()
        justfile.write_text('verify: lint\nlint:\n    @echo lint\n', encoding='utf-8')
        self.assertIn(' install ', self.diagnose('not-installed', 1))

    def test_locked_product_compares_new_features_with_its_commit(self):
        self.install('formal-sync')
        self.rules(design=False)
        self.wire(extra='formal-verify:\n    @echo own')
        # Equal to the locked commit, although the template has since moved on.
        runner = subprocess.run(['git', 'show', f'{self.first}:scripts/formal.py'], cwd=self.source, env=self.env,
                                capture_output=True, check=True).stdout
        (self.root / 'scripts/formal.py').write_bytes(runner)
        report, found = self.check_install()
        self.assertEqual(report['install_check']['commit'], self.first)
        self.assertEqual(found, [('recipe', 'formal-verify', 'justfile', ['formal-verify'])])
        before = (self.root / LOCK).read_bytes()
        self.assertIn('formal-verify', self.install('formal-sync', 'properties', 'formal-verify', code=2))
        self.assertEqual((self.root / LOCK).read_bytes(), before)
        self.assertFalse((self.root / 'scripts/formal_verify.py').exists())

    def test_unmapped_implementation_rows_get_candidates_and_a_ranked_list_without_links(self):
        self.write('justfile', 'verify:\n    echo ran > marker\n')
        first, second, third = (f'orders.md:SCN-{number}' for number in (1, 2, 3))

        def row(name, tags, checks, **extra):
            code = ({'coverage': 'direct', 'checks': checks} if checks
                    else {'coverage': 'unclassified', 'note': 'n'})
            return {'id': name, 'source': 's', 'description': 'd', 'scenarios': tags, 'basis': 'b',
                    'coverage': 'not_applicable', 'note': 'n', 'properties': code, **extra}

        data = {'revision': 'v1', 'check_policy': {'suite': {'kind': 'test', 'test_ids': ['a', 'b']}},
                'protection': {'rules': [], 'scenarios': [third]},
                'rules': [row('stock', [], ['suite']),
                          row('pay', [first, second], [], boundaries=[{
                              'id': 'retry', 'description': 'd', 'coverage': 'not_applicable', 'note': 'n'}]),
                          row('ship', [third], [])]}
        inventory = self.write('formal-coverage.json', data)
        self.write('.work/reports/formal-coverage/summary.json', {
            'revision': 'v1', 'inventory_hash': hashlib.sha256(inventory.read_bytes()).hexdigest(),
            'scenarios': {first: {}, second: {}, third: {}}, 'scenario_run': 'run-1',
            'test_results': {
                't.pay': {'scenarios': [first], 'status': 'passed', 'evidence': 'pay.log', 'log_hash': 'a' * 64},
                't.failed': {'scenarios': [third], 'status': 'failed', 'evidence': 'ship.log'},
                't.unadopted': {'scenarios': ['orders.md:SCN-9'], 'status': 'passed', 'evidence': 'x.log'}}})
        report = self.preflight(1)
        ranked = report['recommendations']
        # A person's mark first, then the number of affected scenarios.
        self.assertEqual([entry.get('id', entry.get('check')) for entry in ranked],
                         ['ship', 'pay', 'pay/retry', 'suite'])
        self.assertNotIn('candidates', ranked[0])
        self.assertEqual(ranked[1]['candidates'], [{'test': 't.pay', 'scenarios': [first], 'scope': 'own',
                                                    'evidence': 'pay.log', 'log_hash': 'a' * 64}])
        self.assertEqual(ranked[2]['candidates'][0]['scope'], 'inherited')
        self.assertEqual(ranked[1]['candidate_source']['run_id'], 'run-1')
        self.assertEqual(ranked[1]['candidate_source']['inventory_hash'], report['inventory']['hash'])
        output = self.diagnose('not-installed', 1)
        self.assertIn(f'구현 pay/retry(unclassified) · 대응 없음; 시나리오 2개; 시험 후보(자동 연결 아님): '
                      f't.pay [{first}, 상위 규칙 태그]', output)

        data['protection']['rules'] = ['pay']  # Protected gaps are blockers, and keep their candidates.
        inventory = self.write('formal-coverage.json', data)
        saved = self.root / '.work/reports/formal-coverage/summary.json'
        self.assertNotIn('candidates', json.dumps(self.preflight(1)))  # The summary is now stale.
        summary = json.loads(saved.read_bytes())
        summary['inventory_hash'] = hashlib.sha256(inventory.read_bytes()).hexdigest()
        self.write('.work/reports/formal-coverage/summary.json', summary)
        blocked = {entry['id']: entry for entry in self.preflight(1)['blockers'] if entry['type'] == 'protected-unmapped'}
        self.assertEqual([item['test'] for item in blocked['pay']['candidates']], ['t.pay'])

    def test_protected_mutation_witness_loss_blocks_without_a_second_advisory(self):
        self.write('justfile', 'verify:\n    echo ran > marker\n')
        self.rules(design=False, mutations=['m'])
        data = json.loads((self.root / 'formal-coverage.json').read_bytes())
        data['check_policy']['unit']['test_ids'] = ['a', 'b']
        data['rules'][0]['properties']['bindings'] = {'unit': ['a']}
        self.write('.work/old.json', data)
        data['rules'][0]['properties']['bindings'] = {'unit': ['b']}
        self.write('formal-coverage.json', data)
        report = self.preflight(1, '--baseline', self.root / '.work/old.json')
        self.assertEqual([(entry['id'], entry['message']) for entry in report['blockers']],
                         [('m', '필수 검출 시험·명제 변경 (unit)')])
        self.assertNotIn('baseline-narrowed', [entry['type'] for entry in report['recommendations']])

    def test_upgrade_preserves_project_inputs_and_refuses_partial_migration(self):
        features = ('formal', 'formal-manifest', 'tlc')
        inventory = self.write('formal-coverage.json', 'product data')
        self.install(*features)
        runner = self.root / 'scripts/formal.py'
        before = runner.read_bytes()
        lock = (self.root / LOCK).read_bytes()
        self.assertNotIn(b'next release', before)
        self.install('formal', commit=self.second, code=2)
        self.assertIn('커밋 불일치', self.kit('check', '--commit', self.second, code=1))
        adapter = self.write('scripts/formal_native.py', '# product adapter')
        self.assertIn('formal_native.py', self.install(*features, 'native', commit=self.second, code=2))
        self.assertEqual((self.root / LOCK).read_bytes(), lock)
        self.assertEqual(runner.read_bytes(), before)
        self.assertEqual(adapter.read_bytes(), b'# product adapter')
        self.install(*features, 'formal-sync', commit=self.second)
        self.assertIn(b'next release', runner.read_bytes())
        self.assertEqual(inventory.read_bytes(), b'product data')
        runner.write_bytes(runner.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        self.command('just', 'formal-kit-check', '--commit', self.second)
        (self.root / 'tests/native/tlc_check.py').unlink()
        self.assertIn('tlc_check.py', self.kit('check', code=1))
        self.assertIn('tlc_check.py', self.install(*features, 'formal-sync', code=2))

    def test_pin_and_path_set_cannot_hide_mixed_versions(self):
        self.install('formal-coverage')
        name = 'scripts/formal_contract.py'
        self.write(name, '# local edit')
        self.assertIn(name, self.kit('check', code=1))
        self.assertIn(name, self.install('formal-coverage', commit=self.second, code=2))
        record = json.loads((self.root / LOCK).read_bytes())
        record['sha256'][name] = hashlib.sha256(b'# local edit').hexdigest()
        self.write(LOCK, record)
        self.assertIn(name, self.kit('check', '--source', self.source, '--commit', self.first, code=1))
        del record['sha256'][name]
        self.write(LOCK, record)
        self.assertIn('목록', self.kit('check', code=2))

    def test_sync_only_upgrade_reads_an_independent_code_map_without_the_runner(self):
        self.install('formal-sync')
        contract = 'scripts/formal_contract.py'
        record = json.loads((self.root / LOCK).read_bytes())
        # A previous sync-only bundle did not have the shared contract in its file set.
        del record['sha256'][contract]
        (self.root / contract).unlink()
        self.write(LOCK, record)
        self.assertIn('목록', self.kit('check', code=2))
        self.install('formal-sync', commit=self.second)
        self.command('just', 'formal-kit-check')
        self.write('src/order.py', 'limit = 1')
        self.command('git', 'update-index', '--add', '--', 'src/order.py')
        before = ci_checkout(self.root, self.env.copy())['commit']
        self.write('tests/formal/order/coverage.json', {'sync_commit': before, 'covers': [{'path': 'src/order.py'}]})
        self.write('src/order.py', 'limit = 2')
        # Exit 1 means review needed. just writes its own diagnostic to stderr in that case.
        review = subprocess.run(['just', 'formal-sync', '--subsystem', 'order', '--json'],
                                cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(review.returncode, 1, review.stderr)
        group, = json.loads(review.stdout)['skills']
        self.assertEqual([entry['path'] for entry in group['mapped']], ['src/order.py'])

    def test_missing_recipe_import_and_modified_fragment_block_check(self):
        self.write('justfile', 'verify:\n    @echo local\n')
        self.install('formal-sync')
        self.assertIn('import', self.kit('check', code=1))
        self.write('formal-kit.just', 'formal-kit-check:\n    @echo local\n')
        self.assertIn('수정: formal-kit.just', self.kit('check', code=1))

    def test_unwritable_destination_never_publishes_a_partial_upgrade(self):
        self.install('formal')
        runner = self.root / 'scripts/formal.py'
        before = runner.read_bytes()
        lock = (self.root / LOCK).read_bytes()
        blocker = self.write('tests/native', 'product file')
        self.install('formal', 'tlc', commit=self.second, code=2)
        self.assertEqual(blocker.read_bytes(), b'product file')
        self.assertEqual(runner.read_bytes(), before)
        self.assertEqual((self.root / LOCK).read_bytes(), lock)
        self.kit('check', '--commit', self.first)

    @unittest.skipUnless(os.name == 'nt', 'Windows 파일 공유 잠금 동작')
    def test_locked_lockfile_rolls_back_replacements_and_additions(self):
        self.install('formal')
        with (self.root / LOCK).open('rb'):
            self.install('formal', 'formal-sync', commit=self.second, code=2)
        self.kit('check', '--source', self.source, '--commit', self.first)
        self.assertFalse((self.root / 'scripts/formal_sync.py').exists())
        self.install('formal', 'formal-sync', commit=self.second)
        self.kit('check', '--source', self.source, '--commit', self.second)

    @unittest.skipUnless(os.name == 'nt', 'Windows 읽기 전용 파일 삭제 동작')
    def test_cleanup_warning_does_not_undo_a_published_upgrade(self):
        self.install('formal')
        # Windows permits renaming a read-only file to the backup but refuses its deletion.
        (self.root / 'scripts/formal.py').chmod(0o444)
        output = self.install('formal', commit=self.second)
        self.assertIn('임시 폴더 정리 실패', output)
        stage, = self.root.glob('.formal-kit-*')
        self.assertIn(str(stage), output)
        (stage / 'previous/scripts/formal.py').chmod(0o644)
        self.kit('check', '--source', self.source, '--commit', self.second)

    def test_moving_revision_and_conflicts_never_create_a_partial_product(self):
        self.install('formal', commit='HEAD', code=2)
        path = self.write('docs/templates/formal-manifest.v1.schema.json', 'product schema')
        self.install('formal', code=2)
        self.assertEqual(path.read_bytes(), b'product schema')
        self.assertFalse((self.root / KIT).exists())
        self.assertFalse((self.root / LOCK).exists())


if __name__ == '__main__':
    unittest.main()
