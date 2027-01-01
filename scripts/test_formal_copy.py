# /// script
# requires-python = ">=3.11"
# ///
"""Run the documented copy profiles without the template checkout on the import path."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_formal_workspace import ci_checkout


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ('formal', 'formal_workspace', 'formal_contract', 'formal_python')
COVERAGE = ('docs_check', 'formal_contract', 'formal_coverage', 'formal_guard', 'formal_mutations')


class CopyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith('GIT_') and k not in ('PYTHONPATH', 'FORMAL_CI_JOB_ID', 'FORMAL_GUARD_SHA256')}
        self.env['PYTHONUTF8'] = '1'
        (self.root / 'scripts').mkdir()
        self.write('.gitignore', '/.work/\n')
        subprocess.run(['git', 'init', '-q'], cwd=self.root, env=self.env, check=True)

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')
        return path

    def install(self, scripts, *recipes):
        for name in scripts:
            file = f'scripts/{name}.py'
            shutil.copyfile(ROOT / file, self.root / file)
        if 'formal' in scripts:
            schema = 'docs/templates/formal-manifest.v1.schema.json'
            (self.root / schema).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / schema, self.root / schema)
        # Import only the requested real recipes, not the template's verify or its other tools.
        blocks = (ROOT / 'justfile').read_text(encoding='utf-8').split('\n\n')
        selected = [block for block in blocks if any(line.startswith(('set windows-shell ', 'formal_python := '))
                    or line.split(' ', 1)[0].rstrip(':') in recipes for line in block.splitlines())]
        self.write('justfile', '\n\n'.join(selected) + '\n')

    def just(self, *args, expected=0):
        proc = subprocess.run(['just', *args], cwd=self.root, env=self.env, capture_output=True,
                              encoding='utf-8', errors='replace')
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        return proc.stdout + proc.stderr

    def test_model_and_manifest_generator_without_aggregation_tools(self):
        self.install((*RUNNER, 'formal_manifest'), 'formal', 'formal-manifest')
        folder = 'tests/formal/refund'
        self.write(f'{folder}/model/check.py', '''import json, os
from pathlib import Path
states = {0}
for _ in range(2):
    states.update(min(1, n + 1) for n in tuple(states))
assert states == {0, 1}
Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps({'states': len(states)}))
''')
        manifest = f'{folder}/manifest.json'
        self.just('formal-manifest', manifest, '--observe', '--add', 'refund', 'python',
                  'scripts/formal_python.py', f'{folder}/model/check.py')
        self.just('formal', '--subsystem', 'refund')
        receipt = json.loads((self.root / '.work/reports/formal/formal.json').read_bytes())
        self.assertEqual(receipt['results']['refund']['run']['workload']['states'], 2)

    def test_direct_feedback_and_grouped_evidence_stay_separate(self):
        self.install((), 'properties-dev')
        source = 'tests/properties'
        files = [f'{source}/test_{name}.py' for name in ('debit', 'credit')]
        self.write('balance.py', 'def apply(balance, delta): return balance + delta')
        for path, delta in zip(files, (-1, 1)):
            self.write(path, f'''import json, os, unittest
from pathlib import Path
from balance import apply

class Balance(unittest.TestCase):
    def test_delta(self):
        cases = 0
        for n in range(1, 4):
            self.assertEqual(apply(n, {delta}), n + {delta})
            cases += 1
        if target := os.environ.get('FORMAL_WORKLOAD'):
            Path(target).write_text(json.dumps({{'cases': cases}}))
''')
        # No scanner, adapters or catalog are installed for a direct development run.
        direct = self.just('properties-dev')
        self.assertIn('test_debit.Balance.test_delta', direct)
        self.assertIn('test_credit.Balance.test_delta', direct)
        self.assertFalse((self.root / '.work').exists())

        self.install((*RUNNER, 'formal_manifest', *COVERAGE, 'formal_verify'),
                     'formal-manifest', 'properties-dev', 'formal-verify')
        ids = [f'{path}::Balance.test_delta' for path in files]
        self.write('formal-coverage.json', {'revision': 'r1', 'rules': [{
            'id': 'balance', 'source': 'balance', 'description': 'balance changes', 'scenarios': [],
            'basis': 'contract', 'coverage': 'not_applicable', 'note': 'implementation only',
            'properties': {'coverage': 'direct', 'checks': ['balance']}}],
            'check_policy': {'balance': {'kind': 'generated', 'test_ids': ids}}})
        self.just('formal-manifest', f'{source}/manifest.json', '--observe', '--add', 'balance',
                  'python', 'scripts/formal_python.py', '--suite', *files)
        self.just('formal-verify')
        receipt = self.root / '.work/reports/formal/properties.json'
        passed = receipt.read_bytes()
        item = json.loads(passed)['properties']['balance']
        self.assertEqual(item['run']['workload']['test_cases'], dict.fromkeys(ids, 3))
        self.assertEqual(item['run']['workload']['cases'], 6)

        self.write('balance.py', 'def apply(balance, delta): return balance + abs(delta)')
        self.assertIn('AssertionError', self.just('properties-dev', expected=1))
        self.assertEqual(receipt.read_bytes(), passed)
        self.just('formal-verify', expected=1)
        self.assertEqual(json.loads(receipt.read_bytes())['properties']['balance']['status'], 'failed')

    def test_property_runner_then_local_coverage(self):
        self.install(RUNNER, 'properties')
        self.write('orders.py', 'def refund(balance, amount): return balance - amount')
        self.write('tests/amount.py', '''import unittest
from orders import refund
class Amount(unittest.TestCase):
    def test_refund(self):
        self.assertEqual(refund(10, 3), 7)
''')
        self.write('tests/properties/manifest.json', {
            'schema_version': 1, 'inputs': ['scripts/formal_python.py', 'tests/amount.py', 'orders.py'],
            'commands': {'refund': ['python', 'scripts/formal_python.py', 'tests/amount.py']}})
        self.write('formal-coverage.json', {'revision': 'r1', 'rules': [{
            'id': 'once', 'source': 'orders', 'description': 'refund', 'scenarios': [], 'basis': 'contract',
            'coverage': 'not_applicable', 'note': 'implementation only',
            'properties': {'coverage': 'direct', 'checks': ['refund']}}],
            'check_policy': {'refund': {'kind': 'test', 'test_ids': ['Amount.test_refund']}}})
        self.just('properties')
        receipt = '.work/reports/formal/properties.json'
        item = json.loads((self.root / receipt).read_bytes())['properties']['refund']
        self.assertEqual(item['test_ids'], ['Amount.test_refund'])
        self.install((*COVERAGE, 'formal_verify'), 'properties', 'formal-coverage', 'formal-verify')
        with (self.root / 'justfile').open('a', encoding='utf-8') as justfile:
            justfile.write('\nverify: formal-verify\n')
        self.just('formal_inventory=--require-inventory', 'verify')
        passed = json.loads((self.root / '.work/reports/formal-coverage/summary.json').read_bytes())
        self.assertEqual(passed['properties']['rules']['once']['status'], 'passed')
        self.just('formal-coverage', '--current', '--strict')
        self.just('formal-coverage', '--results', receipt, '--strict', '--check')
        self.write('orders.py', 'def refund(balance, amount): return balance + (-amount)')
        self.just('properties', '--changed')
        self.assertIn('전체 기본 구현', self.just('formal-coverage', '--complete', expected=2))
        (self.root / 'formal-coverage.json').unlink()
        self.assertIn('formal-coverage.json', self.just('formal_inventory=--require-inventory', 'properties', expected=2))
        self.assertFalse((self.root / receipt).exists())
        self.assertIn('formal-coverage.json', self.just('properties', '--require-inventory', '--plan', expected=2))
        self.just('properties', '--plan')  # A project that never adopted the catalog still works.

    def test_product_verify_requires_fresh_scenarios_and_detected_mutations(self):
        self.install((*RUNNER, *COVERAGE, 'formal_verify'), 'formal-coverage', 'formal-verify')
        justfile = self.root / 'justfile'
        configured = justfile.read_text(encoding='utf-8').replace(
            "formal_evidence := ''", "formal_evidence := '--jobs 2 --guard .work/before.json "
            "--scenario-target acceptance --mutation-target mutate'")
        self.write('justfile', configured + '''
verify: formal-verify

acceptance output:
    @{{formal_python}} -B evidence.py scenario {{output}}

mutate output:
    @{{formal_python}} -B evidence.py mutant {{output}}
''')
        self.write('docs/specs/orders.md', '''| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1 | 환불 후 잔액 |
''')
        self.write('orders.py', 'def refund(balance, amount): return balance - amount')
        self.write('amount.py', '''import unittest
from orders import refund
class Amount(unittest.TestCase):
    def test_balance(self):
        self.assertEqual(refund(10, 3), 7, 'wrong-balance')
if __name__ == '__main__':
    unittest.main()
''')
        self.write('generated.py', '''import json, os, unittest
from pathlib import Path
from orders import refund
class Balance(unittest.TestCase):
    def test_conservation(self):
        cases = 0
        for balance in range(1, 11):
            for amount in range(1, balance + 1):
                cases += 1
                self.assertEqual(refund(balance, amount) + amount, balance, 'wrong-balance')
        if target := os.environ.get('FORMAL_WORKLOAD'):
            Path(target).write_text(json.dumps({'cases': cases}))
if __name__ == '__main__':
    unittest.main()
''')
        self.write('tests/properties/manifest.json', {
            'schema_version': 1, 'inputs': ['scripts/formal_python.py', 'amount.py', 'generated.py', 'orders.py'],
            'commands': {'refund': ['python', 'scripts/formal_python.py', 'amount.py'],
                         'conservation': ['python', 'scripts/formal_python.py', 'generated.py']}})
        self.write('formal-coverage.json', {
            'revision': 'r1', 'check_policy': {
                'refund': {'kind': 'test', 'test_ids': ['Amount.test_balance']},
                'conservation': {'kind': 'generated', 'test_ids': ['Balance.test_conservation']}},
            'rules': [{'id': 'balance', 'source': 'orders', 'description': 'refund',
                       'scenarios': ['orders.md:SCN-1'], 'coverage': 'not_applicable', 'note': 'no model',
                       'properties': {'coverage': 'direct', 'checks': ['refund', 'conservation']}}],
            'protection': {'rules': ['balance'], 'scenarios': ['orders.md:SCN-1'], 'mutations': ['add']},
            'mutations': {key: {'target': 'balance', 'axis': 'properties', 'check': 'conservation',
                                'unit_check': 'refund', 'description': description, 'expected': 'wrong-balance',
                                **({'min_rounds': 3} if key == 'add' else {})}
                          for key, description in [('add', 'add instead of subtract'),
                                                   ('round', 'round refund down to a multiple of three')]}})
        self.write('evidence.py', r'''import hashlib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
from time import perf_counter_ns
from uuid import uuid4
from orders import refund
from scripts.formal_mutations import execution_header

kind, output = sys.argv[1], Path(sys.argv[2])
log = output.with_suffix('.log')
normal = json.loads(Path('.work/reports/formal/properties.json').read_bytes())['properties']
if kind == 'scenario':
    if Path('.work/omit').exists():
        sys.exit(0)
    if Path('.work/error').exists():
        sys.exit(3)
    balance = refund(20, 5)
    log.write_text(str(balance))
    results = {'run_id': os.environ['FORMAL_SCENARIO_RUN'], 'tests': {'balance': {
        'scenarios': ['orders.md:SCN-1'], 'evidence': log.as_posix(),
        'log_hash': hashlib.sha256(log.read_bytes()).hexdigest(),
        'status': 'passed' if balance == 15 else 'failed'}}}
    if Path('.work/stale').exists():
        results['run_id'] = Path('.work/stale').read_text()
    if Path('.work/empty').exists():
        results['tests'].clear()
else:
    run_id = os.environ['FORMAL_MUTATION_RUN']

    def measure(key, number, source, check, test):
        log = output.parent / f'{key}-{number}-{check}.log'
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            product = Path(tmp) / 'orders.py'
            product.write_text(source)
            shutil.copy(test, tmp)
            fingerprint = hashlib.sha256(product.read_bytes()).hexdigest()
            execution_id = uuid4().hex
            start = perf_counter_ns()
            run = subprocess.run([sys.executable, '-B', test], cwd=tmp, capture_output=True, timeout=10)
            duration = perf_counter_ns() - start
        failure = re.search(rb'^AssertionError: .* : ([a-z-]+)\r?$', run.stderr, re.M)
        failed = re.search(rb'^FAIL: \w+ \(__main__\.([\w.]+)\)\r?$', run.stderr, re.M)
        if run.returncode == 0 and run.stderr.rstrip().endswith(b'\nOK'):
            outcome = {'status': 'passed'}
        elif run.returncode == 1 and failure and failed and run.stderr.rstrip().endswith(b'FAILED (failures=1)'):
            outcome = {'status': 'failed', 'failure': failure[1].decode(), 'failed_id': failed[1].decode()}
        else:
            raise RuntimeError(run.stderr)
        header = execution_header(run_id, execution_id, key, number, check, fingerprint,
                                  outcome.get('failure'), outcome.get('failed_id'))
        with log.open('xb') as stream:
            stream.write(json.dumps(header).encode() + b'\n' + run.stderr)
        return dict(outcome, check=check, baseline_run=normal[check]['run']['id'],
                    baseline_input_hash=normal[check]['run']['input_hash'], execution_id=execution_id,
                    mutant_hash=fingerprint, duration_ns=duration,
                    evidence=str(log), log_hash=hashlib.sha256(log.read_bytes()).hexdigest())

    original = Path('orders.py').read_text()
    # Alternate which side runs first so that neither one always pays for a cold start.
    rounds, measured = ['unit_first', 'generated_first', 'unit_first'], []
    for number, first in enumerate(rounds, 1):
        records = {}
        for key, replacement in [('add', '+ amount'), ('round', '- (amount // 3 * 3)')]:
            source = original.replace('- amount', replacement)
            sides = [('unit', 'refund', 'amount.py'), ('generated', 'conservation', 'generated.py')]
            if first == 'generated_first':
                sides.reverse()
            rows = {side: measure(key, number, source, check, test) for side, check, test in sides}
            records[key] = dict(rows['generated'], unit=rows['unit'])
        measured.append(records)
    results = {'run_id': run_id, 'mutations': measured[0], 'rounds': rounds, 'repeats': measured[1:]}
    if Path('.work/stale-mutation').exists():
        results['run_id'] = Path('.work/stale-mutation').read_text()
output.write_text(json.dumps(dict(results, revision='r1')))
''')
        self.just('formal-coverage')
        summary = self.root / '.work/reports/formal-coverage/summary.json'
        before = summary.rename(self.root / '.work/before.json')
        self.env['FORMAL_GUARD_SHA256'] = hashlib.sha256(before.read_bytes()).hexdigest()
        console = self.just('verify')
        result = json.loads(summary.read_bytes())
        completion = self.root / '.work/reports/formal/completion.json'
        record = json.loads(completion.read_bytes())
        self.assertEqual(record['attempt'], result['scenario_run'])
        self.assertEqual(record['attempt'], result['mutation_run'])
        self.assertEqual(record['producers'], {'scenarios': 'acceptance', 'mutations': 'mutate'})
        self.assertEqual(record['summary_hash'], hashlib.sha256(summary.read_bytes()).hexdigest())
        batch = (completion.parent / 'properties.json').read_bytes()
        self.assertEqual(record['reports'], {'properties': hashlib.sha256(batch).hexdigest()})
        self.assertEqual(json.loads(batch)['metrics']['jobs'], 2)
        self.assertGreater(record['verify_ms'], record['coverage_ms'])
        self.assertGreater(record['coverage_ms'], 0)
        self.assertEqual(result['scenarios']['orders.md:SCN-1']['test_status'], 'passed')
        self.assertEqual(result['mutations']['items']['add']['verdict'], 'detected')
        costs = result['mutations']['comparison']
        self.assertEqual(costs['both'], ['add'])
        self.assertEqual(costs['generated_only'], ['round'])
        self.assertEqual(result['mutations']['summary']['properties']['total'], 2)
        self.assertEqual(costs['unit']['detected'], 1)
        self.assertEqual(costs['generated']['detected'], 2)
        self.assertEqual(costs['mixed'], [])
        self.assertEqual([row['order'] for row in costs['rounds']], ['unit_first', 'generated_first', 'unit_first'])
        for side in ('unit', 'generated'):
            totals = sorted(row[side]['duration_ns'] for row in costs['rounds'])
            self.assertEqual(costs[side]['duration_ns'], totals[1])
        self.assertEqual(costs['budget_ns'], min(costs['unit']['duration_ns'], costs['generated']['duration_ns']))
        self.assertIn('3회 중앙값', console)
        self.assertIn('3회차(단위 먼저) 속성', console)
        logs = {row['evidence'] for item in result['mutations']['items'].values()
                for attempt in (item, *item['repeats']) for row in (attempt, attempt['unit'])}
        self.assertEqual(len(logs), 12)
        print(json.dumps(costs), flush=True)
        # An optional comparison must also have real, distinct logs in every round.
        first_round = result['mutations']['items']['round']['unit']
        path = (self.root / first_round['evidence']).parent.relative_to(self.root).as_posix() + '/mutations.json'
        for row in (first_round, result['mutations']['items']['add']['repeats'][1]):
            log = self.root / row['evidence']
            original = log.read_bytes()
            log.write_bytes(b'changed')
            self.assertIn('지문 불일치', self.just('formal-coverage', '--current', '--mutations', path, expected=2))
            log.write_bytes(original)
        # Start from an accepted baseline that also requires the actual ordinary test.
        self.write('.work/before.json', result)
        self.env['FORMAL_GUARD_SHA256'] = hashlib.sha256(before.read_bytes()).hexdigest()
        stale = self.write('.work/stale-mutation', result['mutation_run'])
        self.env['FORMAL_MUTATION_RUN'] = result['mutation_run']
        self.assertIn('FORMAL_MUTATION_RUN', self.just('verify', expected=2))
        self.assertFalse(completion.exists())
        stale.unlink()
        stale = self.write('.work/stale', result['scenario_run'])
        self.assertIn('FORMAL_SCENARIO_RUN', self.just('verify', expected=2))
        self.assertFalse(completion.exists())
        stale.unlink()
        omitted = self.write('.work/omit', '')
        self.assertIn('이번 실행 결과 확인 불가', self.just('verify', expected=2))
        omitted.unlink()
        empty = self.write('.work/empty', '')
        self.just('verify', expected=1)
        self.assertIn('사라졌습니다: balance', ' '.join(json.loads(summary.read_bytes())['regressions']))
        empty.unlink()
        self.write('.work/error', '')
        self.assertIn('acceptance 실패', self.just('verify', expected=3))

    def test_report_only_then_remote_receipts_without_local_runner(self):
        self.install(COVERAGE, 'formal-coverage')
        self.write('docs/specs/orders.md', '''| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |

| 시나리오 ID | 요구사항 ID | 기대 결과 |
| --- | --- | --- |
| SCN-1 | FR-1 | 한 번 환불 |
''')
        self.write('formal-coverage.json', {
            'revision': 'r1', 'rules': [{'id': 'once', 'source': 'orders', 'description': 'refund',
                'scenarios': ['orders.md:SCN-1'], 'coverage': 'direct', 'checks': ['refund'],
                'properties': {'coverage': 'not_applicable', 'note': 'model only'}}],
            'check_policy': {'refund': {'kind': 'model', 'required_predicates': ['RefundOnce']}},
            'protection': {'rules': ['once'], 'scenarios': []},
            'mutations': {'repeat': {'target': 'once', 'axis': 'design', 'check': 'refund',
                                     'description': 'allow repeated refund', 'expected': 'RefundOnce'}}})
        self.just('formal-coverage', '--require-reviewed')
        summary = self.root / '.work/reports/formal-coverage/summary.json'
        self.assertEqual(json.loads(summary.read_bytes())['rules']['once']['status'], 'not_run')
        summary.rename(self.root / '.work/before.json')
        self.install(('formal_workspace',), 'formal-coverage')
        ci = ci_checkout(self.root, self.env)
        log = self.write('.work/refund.log', 'RefundOnce: 2 states')
        identity = {'id': 'run1', 'input_hash': hashlib.sha256(b'orders').hexdigest(),
                    'log_hash': hashlib.sha256(log.read_bytes()).hexdigest()}
        inventory = self.root / 'formal-coverage.json'
        pin = hashlib.sha256(inventory.read_bytes()).hexdigest()
        receipt = self.write('.work/run.json', {'ci': ci, 'revision': 'r1', 'inventory_hash': pin, 'results': {'refund': {
            'status': 'passed', 'collected': 1, 'executed': 1, 'skipped': 0, 'evidence': '.work/refund.log',
            'run': dict(identity, scope='formal', at='2026-01-02T00:00:00Z', origin='executed',
                        observed=True, revision='r1', workload={'states': 2, 'checked_predicates': ['RefundOnce']})}}})
        self.write('.work/expected.json', {'ci': ci, 'revision': 'r1', 'checks': {'refund': identity}, 'inventory_hash': pin,
                                          'result_hashes': [hashlib.sha256(receipt.read_bytes()).hexdigest()]})
        args = ('formal-coverage', '--results', '.work/run.json', '--expected-runs', '.work/expected.json',
                '--strict', '--guard', '.work/before.json')
        self.just(*args)
        self.assertEqual(json.loads(summary.read_bytes())['rules']['once']['status'], 'passed')
        baseline = json.loads(summary.read_bytes())
        baseline['results']['refund']['run']['workload']['states'] = 10
        self.write('.work/before.json', baseline)
        self.assertIn('탐색 범위 급감', self.just(*args))
        self.assertEqual(json.loads(summary.read_bytes())['exploration_warnings'][0]['after'], 2)
        del baseline['results']['refund']['run']['workload']
        self.write('.work/before.json', baseline)
        self.assertIn('이전 보고서 미측정', self.just(*args))
        self.assertEqual(json.loads(summary.read_bytes())['exploration_skipped'],
                         [{'check': 'refund', 'metric': 'states', 'missing': 'previous'}])
        log.write_bytes(b'changed')
        self.assertIn('실행 로그 지문 불일치', self.just(*args, expected=2))
        log.write_text('RefundOnce: 2 states', encoding='utf-8')
        data = json.loads((self.root / 'formal-coverage.json').read_bytes())
        data['protection']['mutations'] = ['repeat']
        self.write('formal-coverage.json', data)
        self.assertIn('inventory_hash', self.just(*args, expected=2))
        pin = hashlib.sha256(inventory.read_bytes()).hexdigest()
        self.write('.work/run.json', dict(json.loads(receipt.read_bytes()), inventory_hash=pin))
        self.write('.work/expected.json', {'ci': ci, 'revision': 'r1', 'checks': {'refund': identity}, 'inventory_hash': pin,
                                          'result_hashes': [hashlib.sha256(receipt.read_bytes()).hexdigest()]})
        self.env['FORMAL_GUARD_SHA256'] = hashlib.sha256((self.root / '.work/before.json').read_bytes()).hexdigest()
        self.assertIn('--guard', self.just(*args[:-2], '--complete', expected=2))
        self.just(*args, '--complete', expected=1)
        self.assertEqual(json.loads(summary.read_bytes())['mutations']['unmet'], ['repeat'])
        self.assertIn('필수 결함 검출 누락', self.just(*args[:-2], expected=1))
        header = dict(run_id='batch-1', execution_id='trial-1', mutation='repeat', round=1, check='refund',
                      mutant_hash=hashlib.sha256(b'refund even if already paid').hexdigest(),
                      failure='RefundOnce', failed_id='RefundOnce')
        mutant_log = self.write('.work/mutant.log', json.dumps(header) + '\nRefundOnce')
        mutation = self.write('.work/mutant.json', {'ci': ci, 'revision': 'r1', 'run_id': 'batch-1', 'mutations': {
            'repeat': {'check': 'refund', 'baseline_run': 'run1', 'baseline_input_hash': identity['input_hash'],
                       'status': 'failed', 'failure': 'RefundOnce', 'failed_id': 'RefundOnce',
                       'evidence': '.work/mutant.log',
                       'execution_id': 'trial-1', 'mutant_hash': header['mutant_hash'],
                       'log_hash': hashlib.sha256(mutant_log.read_bytes()).hexdigest()}}})
        with_mutant = (*args, '--mutations', '.work/mutant.json')
        self.assertIn('mutations_hash', self.just(*with_mutant, expected=2))
        expectation = json.loads((self.root / '.work/expected.json').read_bytes())
        expectation['mutations_hash'] = hashlib.sha256(mutation.read_bytes()).hexdigest()
        expectation['mutation_run'] = 'batch-1'
        self.write('.work/expected.json', expectation)
        self.just(*with_mutant, '--complete')
        self.assertEqual(json.loads(summary.read_bytes())['mutations']['unmet'], [])
        mutation.write_bytes(mutation.read_bytes() + b' ')
        self.assertIn('지문 불일치', self.just(*with_mutant, expected=2))


if __name__ == '__main__':
    unittest.main()
