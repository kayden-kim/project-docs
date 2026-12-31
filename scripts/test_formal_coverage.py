# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Check rule accounting and the reporting/CI distinction."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __name__ == '__main__':
    sys.dont_write_bytecode = True

from formal_coverage import report


SCRIPT = Path(__file__).with_name('formal_coverage.py').resolve()
ORDER = 'orders.md:SCN-1'
RETRY = 'orders.md:SCN-2'
SCREEN = 'mobile/orders.md:SCN-1'
ADOPTED = {ORDER: {'기대 결과': '한 번 환불'}}
RULE = {'id': 'refund', 'description': '중복 환불 금지', 'source': 'orders:cancel',
        'scenarios': [ORDER], 'coverage': 'direct', 'checks': ['retry', 'race']}
EDGE = {'id': 'timeout', 'description': '응답 유실', 'coverage': 'partial',
        'checks': ['retry'], 'note': '재시도 한 번만 검사'}


def evidence(status, scope='formal', revision='v2'):
    result = dict(status=status, evidence='ci/1', collected=1, executed=int(status != 'not_run'), skipped=0,
                  run=dict(id='ci-1', at='2026-01-01T00:00:00Z', revision=revision, scope=scope,
                           origin='executed', observed=True, input_hash='inputs', log_hash='log'))
    if status == 'not_run':
        result['reason'] = 'filtered'
    return result


PASSED = evidence('passed')
FAILED = evidence('failed')


def inventory(*rules):
    return {'revision': 'v2', 'rules': list(rules)}


def results(**checks):
    return {'revision': 'v2', 'results': checks}


class CoverageTest(unittest.TestCase):
    def test_counterexample_counts_as_covered_even_with_a_missing_check(self):
        data = inventory(dict(RULE, boundaries=[EDGE]),
                         dict(RULE, id='other', checks=['race']),
                         dict(RULE, id='unknown', coverage='unclassified', checks=[], note='확인 중'),
                         dict(RULE, id='gap', coverage='none', checks=[], note='시간을 모델링하지 않음'))
        output = report(data, results(retry=FAILED), adopted=ADOPTED)
        rules = output['summary']['rules']
        self.assertEqual(rules['direct_percent'], 50)
        self.assertEqual(rules['status'], {'passed': 0, 'failed': 1, 'not_run': 1, 'unmapped': 2})
        self.assertEqual(output['missing_results'], ['race'])
        self.assertEqual(output['summary']['boundaries']['direct_percent'], 0)
        self.assertEqual(output['boundaries']['refund/timeout']['status'], 'failed')

    def test_all_linked_checks_are_required(self):
        data = inventory(RULE)
        missing = report(data, results(retry=PASSED), adopted=ADOPTED)
        passed = report(data, results(retry=PASSED, race=PASSED), adopted=ADOPTED)
        self.assertEqual(missing['rules']['refund']['status'], 'not_run')
        self.assertEqual(passed['rules']['refund']['status'], 'passed')
        self.assertIsNone(passed['summary']['boundaries']['direct_percent'])

    def test_delta_keeps_boundary_identity_and_scope_changes(self):
        old = inventory(dict(RULE, boundaries=[EDGE]), dict(RULE, id='gone'))
        new = inventory(dict(RULE, checks=['retry']), dict(RULE, id='new', boundaries=[EDGE]))
        diff = report(new, baseline=old, adopted=ADOPTED)['comparison']
        self.assertEqual(diff['rules']['removed'], ['gone'])
        before, after = diff['rules']['changed']['refund']['checks']
        self.assertCountEqual(before, ['retry', 'race'])
        self.assertEqual(after, ['retry'])
        self.assertEqual(diff['boundaries']['removed'], ['refund/timeout'])
        self.assertEqual(diff['boundaries']['added'], ['new/timeout'])

    def test_applicability_and_boundary_evidence_are_independent(self):
        na = {'coverage': 'not_applicable', 'note': '순서와 무관한 계산'}
        calculation = dict(RULE, id='amount', checks=[], **na,
                           properties={'coverage': 'direct', 'checks': ['calculate']})
        data = inventory(dict(RULE, boundaries=[dict(EDGE, properties=na)]), calculation)
        run = dict(results(retry=PASSED, race=PASSED), properties={'calculate': evidence('failed', 'properties')})
        result = report(data, run, adopted=ADOPTED)
        self.assertEqual(result['summary']['rules']['direct_percent'], 100)
        impl = result['properties']
        self.assertEqual(impl['summary']['rules']['direct_percent'], 50)
        self.assertEqual(impl['rules']['refund']['coverage'], 'unclassified')
        self.assertEqual(impl['rules']['amount']['status'], 'failed')
        self.assertIsNone(impl['summary']['boundaries']['direct_percent'])
        self.assertEqual(impl['boundaries']['refund/timeout']['status'], 'not_applicable')
        self.assertEqual(result['boundaries']['refund/timeout']['status'], 'passed')

    def test_property_changes_do_not_change_model_mapping(self):
        data = inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['native']}))
        diff = report(data, baseline=inventory(RULE), adopted=ADOPTED)
        self.assertFalse(diff['comparison']['rules']['changed'])
        self.assertIn('refund', diff['properties']['comparison']['rules']['changed'])
        with self.assertRaises(ValueError):
            report(data, results(native=PASSED), adopted=ADOPTED)
        with self.assertRaises(ValueError):
            report(inventory(dict(RULE, properties={'coverage': 'direct', 'checks': ['race']})), adopted=ADOPTED)

    def test_reordering_checks_does_not_change_coverage(self):
        new = inventory(dict(RULE, checks=['race', 'retry']))
        diff = report(new, baseline=inventory(RULE), adopted=ADOPTED)['comparison']
        self.assertEqual(diff['rules']['changed'], {})

    def test_bad_links_and_ambiguous_inputs_fail(self):
        for invalid in [inventory(RULE, RULE), inventory(dict(RULE, boundaries=[EDGE, EDGE])),
                        inventory(dict(RULE, coverage='none', note='없음')), inventory(dict(RULE, checks=[])),
                        inventory(dict(RULE, coverage='partial')), inventory(dict(RULE, checks=['x', 'x'])),
                        inventory(dict(RULE, coverage='typo')), inventory(dict(RULE, id='a/b'))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(invalid, adopted=ADOPTED)
        for invalid in [dict(results(), revision='v1'), results(unknown=PASSED),
                        results(retry={'status': 'passed'}), results(race=dict(PASSED, status='skip'))]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(inventory(RULE), invalid, adopted=ADOPTED)

    def test_rules_and_tests_are_many_to_many_without_inflating_totals(self):
        checkout = dict(RULE, scenarios=[ORDER, RETRY], boundaries=[dict(EDGE, scenarios=[RETRY])],
                        properties={'coverage': 'direct', 'checks': ['native']})
        data = inventory(checkout, dict(RULE, id='audit', checks=['log']))
        data['scenario_exclusions'] = {SCREEN: '문구만 확인'}
        specs = {**ADOPTED, RETRY: {}, SCREEN: {}, 'new.md:SCN-1': {}}
        tests = {'revision': 'v2', 'tests': {
            'both': dict(status='passed', evidence='ci/1', scenarios=[ORDER, RETRY]),
            'timeout': dict(status='failed', evidence='ci/2', scenarios=[RETRY]),
            'copy': {'status': 'not_run', 'evidence': 'skipped', 'scenarios': [SCREEN]}}}
        run = dict(results(retry=PASSED, race=PASSED), properties={'native': evidence('failed', 'properties')})
        output = report(data, run, adopted=specs, tests=tests)
        self.assertEqual(output['scenario_summary'], {
            'total': 4, 'linked': 2, 'not_applicable': 1, 'unreviewed': 1, 'reviewed_percent': 75})
        self.assertEqual(output['summary']['rules']['total'], 2)
        self.assertEqual(output['properties']['summary']['boundaries']['total'], 1)
        entries = output['scenarios']
        self.assertEqual(set(entries[ORDER]['rules']), {'refund', 'audit'})
        self.assertEqual(set(entries[RETRY]['rules']), {'refund', 'refund/timeout'})
        self.assertEqual(entries[RETRY]['rules']['refund/timeout']['design']['coverage'], 'partial')
        self.assertEqual(entries[ORDER]['test_status'], 'passed')
        self.assertEqual(entries[RETRY]['test_status'], 'failed')
        self.assertEqual(entries[ORDER]['rules']['refund']['design']['status'], 'passed')
        self.assertEqual(entries[ORDER]['rules']['refund']['properties']['status'], 'failed')
        self.assertEqual(entries[SCREEN]['review'], 'not_applicable')
        self.assertEqual(entries[SCREEN]['test_status'], 'not_run')
        self.assertEqual(entries['new.md:SCN-1']['test_status'], 'unmapped')
        self.assertEqual(entries['new.md:SCN-1']['review'], 'unreviewed')

    def test_bad_scenario_references_and_exclusions_cannot_disappear_from_the_denominator(self):
        legacy = {k: v for k, v in RULE.items() if k != 'scenarios'}
        for data in (inventory(dict(legacy, basis=ORDER)), inventory(dict(RULE, scenarios=[])),
                     inventory(dict(RULE, scenarios=[ORDER, ORDER])), inventory(dict(RULE, scenarios=['SCN-1'])),
                     inventory(dict(RULE, boundaries=[dict(EDGE, scenarios=[RETRY])])),
                     dict(inventory(RULE), scenario_exclusions={ORDER: '충돌'}),
                     dict(inventory(), scenario_exclusions={ORDER: ''}),
                     dict(inventory(), scenario_exclusions={RETRY: '삭제된 시나리오'})):
            with self.subTest(data=data), self.assertRaises(ValueError):
                report(data, adopted=ADOPTED)
        contract = inventory(dict(RULE, scenarios=[], basis='정산 계약 2절'))
        output = report(contract, adopted=ADOPTED)
        self.assertEqual(output['scenario_summary']['unreviewed'], 1)
        self.assertEqual(output['summary']['rules']['total'], 1)
        for tests in ({'revision': 'old', 'tests': {}},
                      {'revision': 'v2', 'tests': {'stale': dict(status='passed', evidence='ci', scenarios=[RETRY])}},
                      {'revision': 'v2', 'tests': {'empty': dict(status='passed', evidence='ci', scenarios=[])}}):
            with self.subTest(tests=tests), self.assertRaises(ValueError):
                report(contract, adopted=ADOPTED, tests=tests)

    def test_incomplete_or_misattributed_evidence_cannot_pass(self):
        data = inventory(RULE)
        for item in (dict(PASSED, collected=0, executed=0), dict(PASSED, executed=0, skipped=1),
                     dict(PASSED, run=dict(PASSED['run'], duration_ms=-1)),
                     dict(PASSED, run=dict(PASSED['run'], workload={'cases': True})),
                     dict(PASSED, run=dict(PASSED['run'], workload={'depth': -1})),
                     dict(PASSED, collected=2), dict(PASSED, executed=True), evidence('passed', 'properties-extended'),
                     evidence('passed', revision='old'), dict(PASSED, run=dict(PASSED['run'], at='yesterday')),
                     dict(PASSED, run=dict(PASSED['run'], origin='reused', observed=False)),
                     dict(FAILED, run=dict(FAILED['run'], origin='reused'))):
            with self.subTest(item=item), self.assertRaises(ValueError):
                report(data, results(retry=item, race=PASSED), adopted=ADOPTED)

    def test_invalid_minimums_and_empty_or_short_workloads_are_not_passes(self):
        for limits in ({'retry': {}}, {'unmapped': {'cases': 1}}, {'retry': {'depth': 5}},
                       {'retry': {'cases': 0}}, {'retry': {'cases': True}}, {'retry': []}, None):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                report(dict(inventory(RULE), minimums=limits), adopted=ADOPTED)
        data = dict(inventory(RULE), minimums={'retry': {'concurrency': 2, 'depth_limit': 12}})
        for workload in ({'states': 0}, {'cases': 0}, {'depth_limit': 12}, {'concurrency': 2, 'depth_limit': 11}):
            target = inventory(RULE) if 0 in workload.values() else data
            item = dict(PASSED, run=dict(PASSED['run'], workload=workload))
            with self.subTest(workload=workload), self.assertRaises(ValueError):
                report(target, results(retry=item), adopted=ADOPTED)
        with self.assertRaisesRegex(ValueError, '필수 통계 누락'):
            report(data, results(retry=PASSED), adopted=ADOPTED)
        output = report(data, results(retry=FAILED), adopted=ADOPTED)
        self.assertEqual(output['rules']['refund']['status'], 'failed')

    def test_same_id_change_and_removal_keep_previous_review_targets(self):
        previous = report(inventory(dict(RULE, boundaries=[EDGE],
                                         properties={'coverage': 'direct', 'checks': ['old-native']})),
                          adopted=ADOPTED)
        rule = dict(RULE, checks=['model'], properties={'coverage': 'direct', 'checks': ['native']})
        specs = {ORDER: {'기대 결과': '두 번 환불'}, SCREEN: {}}
        output = report(inventory(rule), adopted=specs, previous_report=previous)
        self.assertEqual(output['scenario_changes'][ORDER], {
            'change': 'changed', 'rules': ['refund', 'refund/timeout'],
            'design': ['model', 'race', 'retry'], 'properties': ['native', 'old-native']})
        self.assertEqual(output['scenario_changes'][SCREEN]['change'], 'added')
        removed = report(inventory(), adopted={}, previous_report=previous)
        self.assertEqual(removed['scenario_changes'][ORDER]['change'], 'removed')
        self.assertEqual(removed['scenario_changes'][ORDER]['properties'], ['old-native'])
        self.assertIsNone(removed['scenario_summary']['reviewed_percent'])

    def test_cli_only_counts_adopted_rows_and_rejects_deleted_or_pending_links(self):
        spec = """| 항목 | 값 |
| --- | --- |
| 상태 | Accepted |
| 미채택 변경 | SCN-4 |
| 기존 채택 근거 | 결정 1 |

| 시나리오 ID | 요구사항 ID | 조건과 입력 | 기대 결과 |
| --- | --- | --- | --- |
| SCN-1 | FR-1 | 동시 요청 | 환불 한 번 |
| SCN-2 | FR-1 | 응답 유실 | 재시도 |
| SCN-3 | FR-2 | 주문 취소 | 안내 문구 |
| SCN-4 | 미작성 | 미정 | 미정 |
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
            folder = root / 'docs/specs'
            (folder / 'mobile').mkdir(parents=True)
            path = folder / 'orders.md'
            path.write_text(spec, encoding='utf-8')
            ordinary = spec.replace('| 미채택 변경 | SCN-4 |\n| 기존 채택 근거 | 결정 1 |\n', '')
            for status in ('Draft', 'Retired'):
                (folder / f'{status}.md').write_text(ordinary.replace('Accepted', status), encoding='utf-8')
            mobile = folder / 'mobile/orders.md'
            mobile.write_text(ordinary.split('| SCN-2')[0], encoding='utf-8')
            template = SCRIPT.parent.parent / 'docs/templates/formal-coverage.template.json'
            data = json.loads(template.read_bytes())
            source = root / 'formal-coverage.json'
            source.write_text(json.dumps(data), encoding='utf-8')
            output = root / '.work/reports/formal-coverage/summary.json'

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            cli(1, '--require-reviewed')
            summary = json.loads(output.read_bytes())
            self.assertEqual(set(summary['scenarios']), {ORDER, RETRY, 'orders.md:SCN-3', SCREEN})
            self.assertEqual(summary['scenarios'][SCREEN]['review'], 'unreviewed')
            self.assertEqual(summary['scenarios'][ORDER]['test_status'], 'not_reported')
            data['rules'][0]['scenarios'].append(SCREEN)
            source.write_text(json.dumps(data), encoding='utf-8')
            cli(0, '--require-reviewed')
            path.write_text(spec.replace('동시 요청', '연속 요청'), encoding='utf-8')
            cli(1, '--check')
            before = output.with_name('before.json')
            output.rename(before)
            cli(0, '--scenario-baseline', before)
            self.assertEqual(list(json.loads(output.read_bytes())['scenario_changes']), [ORDER])
            mobile.unlink()
            cli(2)
            data['rules'][0]['scenarios'][-1] = 'orders.md:SCN-4'
            source.write_text(json.dumps(data), encoding='utf-8')
            cli(2)

    def test_cli_distinguishes_missing_empty_failed_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'formal-coverage.json'
            output = root / '.work/reports/formal-coverage/summary.json'
            run = output.with_name('results.json')

            def cli(expected, *args):
                proc = subprocess.run([sys.executable, SCRIPT, *args], cwd=root, capture_output=True)
                self.assertEqual(proc.returncode, expected, proc.stderr)

            cli(2)
            source.write_text(json.dumps(inventory()), encoding='utf-8')
            run.parent.mkdir(parents=True)
            run.write_text(json.dumps(results()), encoding='utf-8')
            cli(1, '--strict', '--results', run)
            self.assertIsNone(json.loads(output.read_text(encoding='utf-8'))['summary']['rules']['direct_percent'])
            source.write_text(json.dumps(inventory(dict(RULE, scenarios=[], basis='contract'))), encoding='utf-8-sig')
            cli(0)
            cli(2, '--strict')
            cli(1, '--strict', '--results', run)
            cli(2, '--results', 'missing.json')
            cli(2, '--output', source)
            legacy = {'status': 'passed', 'evidence': 'ci/old'}
            run.write_text(json.dumps(results(retry=legacy, race=legacy)), encoding='utf-8')
            cli(2, '--strict', '--results', run)
            expected = output.with_name('expected.json')
            args = ('--results', run, '--expected-runs', expected)
            log = output.with_name('run.log')
            log.write_bytes(b'checked')
            identity = dict(id='ci-1', input_hash=hashlib.sha256(b'inputs').hexdigest(),
                            log_hash=hashlib.sha256(log.read_bytes()).hexdigest())
            checks = {'retry': identity, 'race': identity}
            expected.write_text(json.dumps(dict(revision='v2', checks=checks)), encoding='utf-8')
            passed = dict(PASSED, evidence=log.relative_to(root).as_posix(), run=dict(PASSED['run'], **identity))
            run.write_text(json.dumps(results(retry=passed, race=dict(passed, status='failed'))), encoding='utf-8')
            cli(0, *args)
            cli(1, '--strict', *args)
            run.write_text(json.dumps(results(retry=passed, race=passed)), encoding='utf-8')
            cli(0, '--strict', *args)
            for change in ({'id': 'previous'}, {'input_hash': '1' * 64}, {'log_hash': '2' * 64}):
                other = dict(checks, retry=dict(identity, **change))
                expected.write_text(json.dumps(dict(revision='v2', checks=other)), encoding='utf-8')
                cli(2, '--strict', *args)
            expected.write_text(json.dumps(dict(revision='v2', checks={'race': identity})), encoding='utf-8')
            cli(2, *args)
            expected.write_text(json.dumps(dict(revision='v2', checks=checks)), encoding='utf-8')
            log.write_bytes(b'different')
            cli(2, *args)
            log.unlink()
            cli(2, *args)
            cli(0)
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['rules']['refund']['status'], 'not_run')
            run.write_text('{"revision":"v2","results":{},"results":{}}', encoding='utf-8')
            cli(2, '--results', run)


if __name__ == '__main__':
    unittest.main()
