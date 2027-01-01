# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Compare receipts the actual runner saved for full, unchanged, private and shared change runs,
and the paired serial and prefetch fingerprint measurement."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
import hashlib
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
import formal_coverage
from formal_coverage import merge_results
import formal_verify


SOURCE = Path(__file__).resolve().parent
CHECK = '''import json, os, sys
from pathlib import Path

name, extra = sys.argv[1], sys.argv[2:]
print(name, sys.version)
passed = int(Path(f'{name}.txt').read_text()) <= int(Path('limit.txt').read_text())
Path(os.environ['FORMAL_RESULT']).write_text(json.dumps({
    'check': os.environ['FORMAL_CHECK_ID'], 'status': 'passed' if passed else 'failed',
    'collected': 1, 'executed': 1, 'skipped': 0}))
Path(os.environ['FORMAL_WORKLOAD']).write_text('{"states": 1}')
if not extra:
    Path(os.environ['FORMAL_READS']).write_text(json.dumps(
        {'files': ['check.py', 'limit.txt', f'{name}.txt'], 'complete': True}))
sys.exit(0 if passed else 1)
'''


class SeriesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(chdir(tmp.name))
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') and k != 'FORMAL_CI_JOB_ID'}
        env.update(PYTHONUTF8='1')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        subprocess.run(['git', 'init', '-q'], check=True)
        schema = formal.MANIFEST_SCHEMA
        schema.parent.mkdir(parents=True)
        shutil.copyfile(SOURCE.parent / schema, schema)
        for name, text in (('.gitignore', '/.work/\n'), ('check.py', CHECK), ('limit.txt', '4'),
                           ('orders.txt', '3'), ('refunds.txt', '3')):
            Path(name).write_text(text)
        Path('.work').mkdir()
        for name in ('orders', 'refunds'):
            self.group(f'.agents/skills/verify-{name}', f'design-{name}', name)
            self.group(f'tests/properties/{name}', f'impl-{name}', name)

    def group(self, folder, check, name, *extra):
        path = Path(folder) / 'manifest.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema_version': 1, 'inputs': ['check.py', 'limit.txt', f'{name}.txt'],
                                    'commands': {check: [sys.executable, 'check.py', name, *extra]}}))

    def run_and_save(self, save, *argv, expected=0):
        output = StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            code = formal.main(argv)
        self.assertEqual(code, expected, output.getvalue())
        axis = argv[argv.index('--scope') + 1] if '--scope' in argv else 'formal'
        path = Path('.work') / f'{save}.json'
        path.write_bytes((formal.OUTPUT / f'{axis}.json').read_bytes())
        return path

    def series(self, full, then):
        paths = [self.run_and_save('full', *full), self.run_and_save('unchanged', *then)]
        Path('orders.txt').write_text('2')
        paths.append(self.run_and_save('private', *then))
        Path('limit.txt').write_text('5')
        paths.append(self.run_and_save('shared', *then))
        return paths

    def altered(self, source, **metrics):
        batch = formal.read(source)
        batch['metrics'].update(metrics)
        path = Path('.work/altered.json')
        path.write_text(json.dumps(batch))
        return path

    def rejects(self, paths, position, replacement, message):
        replaced = list(paths)
        replaced[position] = replacement
        with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
            formal_bench.compare_series(replaced)

    def counts(self, result, field):
        return [tuple(row[field].values()) for row in result['runs'].values()]

    def test_design_receipts_report_reuse_and_selection_from_the_runner(self):
        paths = self.series(['--fresh'], [])
        result = formal_bench.compare_series(paths)
        self.assertEqual((result['scope'], result['groups'], result['commands']), ('formal', 2, 2))
        self.assertEqual(self.counts(result, 'commands'), [(2, 0, 0), (0, 2, 0), (1, 1, 0), (2, 0, 0)])
        self.assertEqual(self.counts(result, 'groups'), [(2, 0), (0, 2), (1, 1), (2, 0)])
        full, unchanged, private, shared = result['runs'].values()
        self.assertEqual([row['changed'] for row in (unchanged, private, shared)], [[], ['orders.txt'], ['limit.txt']])
        self.assertEqual([row['flags'] for row in result['runs'].values()], [[], [], [], []])
        self.assertIsNone(unchanged['recheck'])
        self.assertGreater(private['recheck']['recheck_ms'], 0)
        self.assertEqual(private['input_cost'], formal.read(paths[2])['metrics']['input_cost'])
        elapsed = formal.read(paths[2])['metrics']['elapsed_ms']
        self.assertEqual(private['vs_full']['elapsed_ms_delta'], round(elapsed - full['elapsed_ms'], 3))
        cli = subprocess.run([sys.executable, SOURCE / 'formal_bench.py', '--series', *paths],
                             capture_output=True, encoding='utf-8')
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(json.loads(cli.stdout), result)

    def test_implementation_receipts_report_excluded_groups_and_reject_other_runs(self):
        paths = self.series(['--scope', 'properties'], ['--scope', 'properties', '--changed'])
        result = formal_bench.compare_series(paths)
        self.assertEqual(self.counts(result, 'commands'), [(2, 0, 0), (0, 0, 2), (1, 0, 1), (2, 0, 0)])
        self.assertEqual([row['mode'] for row in result['runs'].values()],
                         ['all', 'no_changes', 'changed', 'changed'])
        self.assertEqual(result['runs']['unchanged']['checks'], {})
        self.assertEqual(set(result['runs']['private']['checks']), {'impl-orders'})
        self.assertTrue(all(row['vs_full'] for name, row in result['runs'].items() if name != 'full'))
        # A repeated no-change receipt is legible, but it cannot stand for a changed input.
        repeated = formal_bench.compare_series([paths[0], paths[1], paths[1], paths[3]])['runs']['private']
        self.assertIsNone(repeated['vs_full'])
        self.assertIn('입력 변경으로 선택한 묶음 없음', repeated['flags'])
        self.rejects(paths, 1, paths[0], '--changed')
        self.rejects(paths, 0, paths[2], 'FULL')
        targeted = self.run_and_save('targeted', '--scope', 'properties', '--subsystem', 'orders')
        self.rejects(paths, 2, targeted, '대상을 지정')
        self.rejects(paths, 2, self.run_and_save('design'), '검사 범위')

    def test_saved_measurements_and_current_receipts_reject_the_same_broken_batch(self):
        source = self.run_and_save('full', '--scope', 'properties')
        receipt = formal.OUTPUT / 'properties.json'
        batch = formal.read(source)
        self.assertEqual(formal.current_results(None, None, complete=True)['properties'], batch['properties'])
        self.assertEqual(formal_bench.load_report(source)[2], batch['properties'])
        for defect in ('batch', 'worker', 'skipped', 'workload', 'totals', 'revision', 'selection', 'test_ns', 'spawn'):
            changed = formal.read(source)
            item = changed['properties']['impl-orders']
            if defect == 'batch':
                item['run']['batch_id'] = 'another-batch'
            elif defect == 'worker':
                item['run'].update(id='another-run', batch_id='another-run')
            elif defect == 'skipped':
                item.update(skipped=1, executed=0)
            elif defect == 'workload':
                item['run']['workload'] = {'cases': 0}
            elif defect == 'totals':
                changed['metrics']['excluded'] = 1
            elif defect == 'revision':
                item['run']['revision'] = 'old'
            elif defect == 'test_ns':
                item.update(test_ids=['charge'], test_ns={'refund': 0})
            elif defect == 'spawn':
                item['run']['spawn_ms'] = item['run']['duration_ms'] + 1
            else:
                changed['selection']['groups'][0] = 'properties-extended/orders'
                with self.assertRaisesRegex(ValueError, 'selection'):
                    merge_results([changed], None, None, required_properties=None)
            receipt.write_text(json.dumps(changed))
            with self.subTest(defect=defect, reader='benchmark'), self.assertRaises(ValueError):
                formal_bench.load_report(receipt)
            with self.subTest(defect=defect, reader='current'), self.assertRaises(ValueError):
                formal.current_results(None, None, complete=True)

    def test_legacy_measurements_cannot_mix_batch_formats_or_hide_an_invalid_design_pass(self):
        source = self.run_and_save('old', '--scope', 'properties')
        old = formal.read(source)
        for check in old['properties'].values():
            del check['run']['batch_id']
        source.write_text(json.dumps(old))
        self.assertEqual(formal_bench.load_report(source)[2], old['properties'])
        run = old['properties']['impl-orders']['run']
        run['batch_id'] = run['id']
        source.write_text(json.dumps(old))
        with self.assertRaisesRegex(ValueError, 'batch_id'):
            formal_bench.load_report(source)

        source = self.run_and_save('design', '--fresh')
        design = formal.read(source)
        design['results']['design-orders']['run']['workload'] = {'states': 0}
        source.write_text(json.dumps(design))
        with self.assertRaisesRegex(ValueError, 'states'):
            formal_bench.load_report(source)

    def test_case_costs_do_not_infer_rejections_or_setup_from_elapsed_time(self):
        paths = self.series(['--scope', 'properties'], ['--scope', 'properties', '--changed'])
        full = formal.read(paths[0])
        orders = full['properties']['impl-orders']['run']
        orders['workload'] = {'cases': 6, 'rejected': 2, 'setup_ns': 4500, 'judge_ns': 2_000_000}
        full['properties']['impl-refunds']['run']['workload'] = {'cases': 3}
        paths[0].write_text(json.dumps(full))
        shared = formal.read(paths[3])
        for key, rejected in (('impl-orders', 7), ('impl-refunds', 0)):
            item = shared['properties'][key]
            item.update(status='not_run', reason='no valid cases')
            item['run']['workload'] = {'cases': 0, 'rejected': rejected}
        paths[3].write_text(json.dumps(shared))

        rows = formal_bench.compare_series(paths)['runs']
        current, legacy = (rows['full']['checks'][key] for key in ('impl-orders', 'impl-refunds'))
        self.assertEqual((current['duration_ms'], current['setup_ms'], current['judge_ms']),
                         (orders['duration_ms'], 0.0045, 2))
        self.assertEqual((current['cases'], current['rejected'], current['rejection_percent']), (6, 2, 25))
        self.assertTrue(all(legacy[key] is None for key in ('setup_ms', 'judge_ms', 'rejected', 'rejection_percent')))
        self.assertEqual(rows['shared']['checks']['impl-orders']['rejection_percent'], 100)
        self.assertIsNone(rows['shared']['checks']['impl-refunds']['rejection_percent'])
        self.assertIsNone(rows['shared']['vs_full'])

        orders['workload']['judge_ns'] = -1
        paths[0].write_text(json.dumps(full))
        with self.assertRaisesRegex(ValueError, 'judge_ns'):
            formal_bench.load_report(paths[0])

    def test_incomparable_receipts_are_rejected(self):
        paths = self.series(['--fresh'], [])
        full, unchanged, private, shared = paths
        self.rejects(paths, 0, unchanged, 'FULL')
        self.rejects(paths, 3, private, '같은')
        self.rejects(paths, 1, self.run_and_save('fresh', '--fresh'), '--fresh')
        self.rejects(paths, 1, self.run_and_save('skill', '--skill', 'verify-orders'), '대상을 지정')
        for change, message in (({'files': 99}, 'metrics.files'), ({'jobs': 2}, '동시 실행'),
                                ({'serial': ['design-orders']}, 'metrics.serial'), ({'reasons': None}, '선택 이유'),
                                ({'elapsed_ms': None}, '전체 시간'), ({'collect_ms': -1}, 'collect_ms')):
            self.rejects(paths, 2, self.altered(private, **change), message)
        cost = formal.read(private)['metrics']['input_cost']
        cost['collect']['unclassified']['bytes'] += 1
        self.rejects(paths, 2, self.altered(private, input_cost=cost), '합계 불일치')
        self.rejects(paths, 2, self.altered(private, input_cost={}), 'input_cost')
        batch = formal.read(private)
        other = Path('.work/other.json')
        other.write_text(json.dumps(dict(batch, inventory_hash='other')))
        self.rejects(paths, 2, other, '규칙 목록')
        batch['results']['design-refunds']['run']['origin'] = 'previous'
        other.write_text(json.dumps(batch))
        self.rejects(paths, 2, other, '실행 근거')

    def trend_index(self, rows, **identity):
        """Rows are a receipt or `(receipt, overrides)`; every entry gets the same identity."""
        entries = []
        for row in rows:
            path, override = row if isinstance(row, tuple) else (row, {})
            entries.append({'report': path.name, 'product': 'shop', 'environment': 'host-a',
                            **identity, **override})
        index = Path('.work/trend.json')
        index.write_text(json.dumps(entries))
        return index

    def test_downloaded_samples_are_ordered_by_verified_execution_time(self):
        root = Path('.work/downloads')
        for i, folder in enumerate(('z', 'a')):
            path = self.run_and_save(folder, '--fresh')
            run = formal.read(path)
            at = f'2026-04-0{i + 1}T11:00:00Z'
            for item in run['results'].values():
                item['run']['at'] = at
            directory = root / folder
            directory.mkdir(parents=True)
            (directory / 'formal.json').write_text(json.dumps(run))
            index = directory / 'sample.json'
            entry = dict(report='formal.json', product='shop', environment='cold', at=at)
            index.write_text(json.dumps([entry]))
            trend = formal_bench.trend([root])
            self.assertEqual(trend['series']['full']['runs'], i + 1)
        self.assertEqual(trend['observed']['first'], '2026-04-01T11:00:00+00:00')
        unrelated = root / 'other'
        unrelated.mkdir()
        (unrelated / 'summary.json').write_text('{}')
        self.assertEqual(formal_bench.trend([root])['series']['full']['runs'], 2)
        # A broken observation must not silently disappear from an otherwise healthy series.
        bad = unrelated / 'sample.json'
        for invalid in ([], [dict(entry, at='unknown')], [dict(entry, report='../z/formal.json')]):
            bad.write_text(json.dumps(invalid))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, r'other.*sample\.json'):
                formal_bench.trend([root])
        bad.unlink()
        index.write_text(json.dumps([dict(entry, at='2026-04-07T11:00:00Z')]))
        with self.assertRaisesRegex(ValueError, '실행 시각'):
            formal_bench.trend([root])

    def test_trend_summarizes_only_identified_windows_and_keeps_growth(self):
        first = self.run_and_save('first', '--fresh')
        idle = self.run_and_save('idle')
        Path('added.txt').write_text('')
        second = self.run_and_save('second', '--fresh')

        raw = formal_bench.trend([first, idle, second])
        self.assertEqual(raw['growth']['files']['last'] - raw['growth']['files']['first'], 1)
        self.assertEqual([row['kind'] for row in raw['runs']], ['full', 'none', 'full'])
        self.assertIsNone(raw['runs'][1]['at'])
        window, = raw['series']['full']['windows']
        self.assertEqual(window['insufficient'], ['제품 식별 근거 없음', '환경 식별 근거 없음'])
        self.assertIsNone(window['elapsed_ms'])
        self.assertIsNotNone(raw['series']['full']['insufficient'])

        # A receipt without an executed check needs its time from the index.
        started = min(datetime.fromisoformat(item['run']['at']) for item in formal.read(second)['results'].values())
        idle_at = (started - timedelta(microseconds=1)).isoformat()
        index = self.trend_index([first, (idle, {'at': idle_at}), second])
        cli = subprocess.run([sys.executable, SOURCE / 'formal_bench.py', '--trend', index],
                             capture_output=True, encoding='utf-8')
        self.assertEqual(cli.returncode, 0, cli.stderr)
        result = json.loads(cli.stdout)
        window, = result['series']['full']['windows']
        elapsed = [formal.read(path)['metrics']['elapsed_ms'] for path in (first, second)]
        self.assertEqual((window['elapsed_ms']['first'], window['elapsed_ms']['last']), tuple(elapsed))
        self.assertEqual(window['elapsed_ms']['median'], round(sum(elapsed) / 2, 3))
        self.assertEqual(set(window['checks_ms']), {'design-orders', 'design-refunds'})
        self.assertEqual(result['runs'][1]['at_source'], 'index')
        # Long series keep the totals only; the directory rows stay in each receipt.
        self.assertEqual(set(result['runs'][0]['input_cost']['unclassified']), {'files', 'bytes', 'changed', 'rerun'})
        self.assertEqual(result['series']['none']['windows'][0]['insufficient'], ['비교 가능한 표본 2개 미만'])
        self.assertEqual(result['series']['partial'], {'runs': 0, 'insufficient': '비교 가능한 구간 없음',
                                                       'windows': []})

    def test_trend_separates_short_runs_and_missing_weeks_from_continuous_measurements(self):
        paths = []
        for day in (0, 7, 14, 27, 28):
            path = self.run_and_save(str(day), '--fresh')
            batch = formal.read(path)
            for item in batch['results'].values():
                item['run']['at'] = f'2026-03-{day + 1:02d}T08:00:00+09:00'
            path.write_text(json.dumps(batch))
            paths.append(path)

        def period(samples):
            window, = formal_bench.trend([self.trend_index(samples)])['series']['full']['windows']
            return window['weeks']

        self.assertFalse(period(paths[:2])['continuous_multiweek'])
        gap = period(paths[:3:2])
        self.assertFalse(gap['continuous_multiweek'])
        self.assertEqual((gap['missing_weeks'], gap['missing_week_numbers']), (1, [2]))
        self.assertEqual(gap['days_short_of_four_weeks'], 14)
        self.assertEqual([row['week'] for row in gap['observations']], [1, 3])
        # Sampling gaps stay visible even when no window allows a time comparison.
        observed = formal_bench.trend(paths[:3:2])['observed']
        self.assertEqual((observed['span_days'], observed['missing_week_numbers'], observed['untimed_runs'],
                          observed['days_short_of_four_weeks'], observed['comparable_four_weeks']),
                         (14, [2], 0, 14, False))
        complete = period(paths)
        self.assertTrue(complete['continuous_multiweek'])
        self.assertEqual(complete['span_days'], 28)
        self.assertTrue(complete['continuous_four_weeks'])
        self.assertFalse(period(paths[:-1])['continuous_four_weeks'])
        self.assertFalse(period(paths[::2])['continuous_four_weeks'])
        last = complete['observations'][-1]
        self.assertIsNone(last['coverage_ms'])
        self.assertEqual(last['median_ms']['collect_ms'], formal.read(paths[-1])['metrics']['collect_ms'])

        # Four comparable weeks need a pinned commit per sample, not the same commit.
        pinned = [(path, {'commit': f'{number:040x}'}) for number, path in enumerate(paths)]

        def provenance(rows):
            observed = formal_bench.trend([self.trend_index(rows)])['observed']
            return observed['comparable_four_weeks'], observed['non_comparable_weeks']

        self.assertEqual(provenance(pinned), (True, []))
        # An older index stays readable; it just cannot support the four-week comparison.
        self.assertEqual(provenance(paths), (False, [1, 2, 3, 4, 5]))
        self.assertEqual(provenance([*pinned[:-1], (paths[-1], {'commit': 'HEAD'})]), (False, [1, 2, 3, 4, 5]))
        moved = [*pinned[:2], (paths[2], dict(pinned[2][1], environment='host-b')), *pinned[3:]]
        self.assertEqual(provenance(moved), (False, [3]))

    def test_schedule_separates_barriers_and_the_last_finisher_from_work_totals(self):
        # The runner rejects two groups with one command, so each extra check judges its own input.
        for name in ('retry', 'audit'):
            Path(f'{name}.txt').write_text('3')
            self.group(f'tests/properties/{name}', f'impl-{name}', name)
        report = self.run_and_save('full', '--scope', 'properties')
        batch = formal.read(report)
        spans = {'impl-orders': (0, 60), 'impl-refunds': (0, 45), 'impl-audit': (45, 70), 'impl-retry': (70, 90)}
        for check, (start, end) in spans.items():
            batch['properties'][check]['run'].update(duration_ms=end - start, spawn_ms=1)
        timeline = {check: {'start_ms': start, 'end_ms': end} for check, (start, end) in spans.items()}
        batch['metrics'].update(jobs=2, execute_ms=100, serial=['impl-retry'], timeline=timeline)

        def ranked(**metrics):
            path = Path('.work/timeline.json')
            path.write_text(json.dumps(dict(batch, metrics=dict(batch['metrics'], **metrics))))
            return formal_bench.measure(Path.cwd(), [], report=path)['base_inputs']['cost']['hotspots']

        result = ranked()
        schedule = result['schedule']
        self.assertEqual((schedule['work_ms'], schedule['idle_ms'], schedule['serial_idle_ms']), (150, 50, 20))
        # The longest check is not the one that finished its segment.
        self.assertEqual(result['top'][0]['check'], 'impl-orders')
        self.assertEqual([(row['serial'], row['checks'], row['wall_ms'], row['idle_ms'], row['last_check'],
                           row['alone_ms']) for row in schedule['segments']],
                         [(False, 3, 70, 10, 'impl-audit', 10), (True, 1, 20, 20, 'impl-retry', 20)])
        self.assertIsNone(ranked(jobs=1, execute_ms=200)['schedule']['segments'])
        for broken in ({k: v for k, v in timeline.items() if k != 'impl-audit'},
                       dict(timeline, **{'impl-audit': {'start_ms': 45, 'end_ms': 101}}),
                       dict(timeline, **{'impl-audit': {'start_ms': 70, 'end_ms': 45}})):
            with self.subTest(broken=broken), self.assertRaisesRegex(ValueError, 'timeline'):
                ranked(timeline=broken)
        del batch['metrics']['timeline']
        self.assertIsNone(ranked()['schedule'])

    def test_review_candidates_need_recorded_traits_not_elapsed_time(self):
        self.adopt()
        report = self.run_and_save('full', '--scope', 'properties')
        batch = formal.read(report)

        def ranked(**metrics):
            report.write_text(json.dumps(dict(batch, metrics=dict(batch['metrics'], **metrics))))
            result = formal_bench.measure(Path.cwd(), [], report=report)
            return result['base_inputs']['cost']['hotspots']['review']

        orders, refunds = (batch['properties'][key] for key in ('impl-orders', 'impl-refunds'))
        orders['run'].update(duration_ms=300, spawn_ms=2)
        refunds['run'].update(duration_ms=100, spawn_ms=1)
        bare = ranked()
        self.assertEqual([row['check'] for row in bare['fixed_tests']], ['impl-orders', 'impl-refunds'])
        self.assertIsNone(bare['slow_tests'])
        self.assertEqual(bare['python_batches'], [])
        self.assertEqual(bare['repeated']['spawn']['count'], 2)
        orders.update(collected=2, executed=2, test_ids=['cancel', 'retry'],
                      test_ns={'cancel': 5_000_000, 'retry': 25_000_000})
        refunds.update(test_ids=['refund'], test_ns={'refund': 0})

        orders['run']['workload'] = {'cases': 1, 'setup_ns': 4_000_000, 'judge_ns': 1, 'build_ns': 5_000_000}
        refunds['run']['workload'] = {'cases': 1, 'setup_ns': 1_000_000, 'judge_ns': 1}
        for item in (orders, refunds):
            item['tool_observations'] = {'python_version': '3.13.1'}
        both = {'count': 2, 'checks': ['impl-orders', 'impl-refunds']}
        review = ranked()
        self.assertEqual(review['repeated'], {'setup': dict(both, ms=5), 'build': None,
                                              'spawn': dict(both, ms=3), 'cargo_rebuilt': None})
        self.assertEqual([(item['test'], item['duration_ms']) for item in review['slow_tests']],
                         [('retry', 25), ('cancel', 5), ('refund', 0)])
        self.assertEqual(review['python_batches'], [dict(both, python_version='3.13.1', ms=400)])
        orders['status'] = 'failed'
        self.assertEqual([row['test'] for row in ranked()['slow_tests']], ['refund'])
        orders['status'] = 'passed'
        # A check that needs the machine alone cannot join a batch.
        self.assertEqual(ranked(serial=['impl-orders'])['python_batches'], [])

        for item in (orders, refunds):
            item['tool_observations'] = {'cargo_fresh': 1, 'cargo_rebuilt': 2}
        self.assertEqual(ranked()['repeated']['cargo_rebuilt'], dict(both, units=4))
        inventory = Path('formal-coverage.json')
        inventory.write_text(inventory.read_text() + '\n')
        self.assertIsNone(ranked()['fixed_tests'])

    def adopt(self):
        """An adopted inventory over both axes, and one declared build profile per implementation check."""
        checks = ['impl-orders', 'impl-refunds']
        models = ['design-orders', 'design-refunds']
        Path('formal-coverage.json').write_text(json.dumps({
            'revision': 'r1', 'rules': [{
                'id': 'limit', 'source': 'contract', 'description': 'order limit', 'scenarios': [],
                'basis': 'contract', 'coverage': 'direct', 'checks': models,
                'properties': {'coverage': 'direct', 'checks': checks}}],
            'check_policy': {key: {'kind': 'model' if key in models else 'test'} for key in models + checks}}))
        profiles = [dict(language='Python', toolchain=sys.version, command=f'python check.py {name}',
                         cache='warm', jobs=1, checks=[f'impl-{name}']) for name in ('orders', 'refunds')]
        return checks, profiles

    def verify(self, limit):
        Path('limit.txt').write_text(str(limit))
        result = subprocess.run([sys.executable, SOURCE / 'formal_verify.py', '--jobs', '2'],
                                capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def verify_with_producers(self):
        """A completion that accepts both producer originals. Specs and `just` are substituted: this suite has
        neither the Markdown parser nor a justfile, and only the bytes each producer leaves matter here."""
        tag, real = 'orders.md:SCN-1', subprocess.run
        inventory = Path('formal-coverage.json')
        data = formal.read(inventory)
        data['rules'][0]['scenarios'] = [tag]
        inventory.write_text(json.dumps(data))

        def produce(command, *args, **kwargs):
            if command[0] != 'just':
                return real(command, *args, **kwargs)
            _, target, path = command
            if target == 'acceptance':
                body = {'run_id': kwargs['env']['FORMAL_SCENARIO_RUN'], 'tests': {
                    'limit': {'scenarios': [tag], 'status': 'passed', 'evidence': 'suite'}}}
            else:
                body = {'run_id': kwargs['env']['FORMAL_MUTATION_RUN'], 'mutations': {}}
            Path(path).write_text(json.dumps(dict(body, revision='r1')))
            return subprocess.CompletedProcess(command, 0)

        output = StringIO()
        argv = ['formal_verify.py', '--scenario-target', 'acceptance', '--mutation-target', 'mutate']
        with patch.object(sys, 'argv', argv), patch.object(subprocess, 'run', produce), \
                patch.object(formal_coverage, 'adopted_scenarios', return_value={tag: {'기대 결과': '한도 적용'}}), \
                redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(formal_verify.main(), 0, output.getvalue())
        return formal.read(formal.OUTPUT / 'completion.json')

    def test_producer_originals_stay_bound_to_the_completion_from_the_first_copy_on(self):
        self.adopt()
        record = self.verify_with_producers()
        originals = formal.OUTPUT / f"evidence-{record['attempt']}"
        self.assertEqual(record['producer_hashes'], {
            name: sha256((originals / f'{name}.json').read_bytes()) for name in ('scenarios', 'mutations')})
        folder = Path('.work/archive')

        def keep():
            return formal_bench.archive(Path('.'), folder, 'shop', 'host-a')

        # Nothing may be retained from a source that no longer holds what coverage accepted.
        for name in ('scenarios', 'mutations'):
            source = originals / f'{name}.json'
            accepted = source.read_bytes()
            source.write_bytes(accepted + b' ')
            with self.subTest(changed=name), self.assertRaisesRegex(ValueError, f'{name} 원본 누락 또는 지문 불일치'):
                keep()
            source.unlink()
            with self.subTest(missing=name), self.assertRaisesRegex(ValueError, '보관할 원본이 없습니다'):
                keep()
            source.write_bytes(accepted)
            self.assertEqual([path.name for path in folder.iterdir()], [])

        kept = folder / keep()['attempt'] / f"formal/evidence-{record['attempt']}"
        self.assertEqual(formal_bench.trend([folder])['runs'][0]['completion']['producer_hashes'],
                         record['producer_hashes'])
        for name in ('scenarios', 'mutations'):
            original = kept / f'{name}.json'
            accepted = original.read_bytes()
            for damage in (lambda: original.write_bytes(accepted + b' '), original.unlink):
                damage()
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, '원본 누락 또는 지문 불일치'):
                    formal_bench.trend([folder])
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, '덮어쓰지 않습니다'):
                    keep()
                original.write_bytes(accepted)

    def test_completion_cost_keeps_reused_design_apart_from_fresh_runs_by_week(self):
        self.adopt()
        entries = []

        def save(name, day, fresh):
            if fresh and formal.OUTPUT.exists():
                shutil.rmtree(formal.OUTPUT)
            self.verify(5)
            saved = Path('.work') / name
            shutil.copytree('.work/reports', saved)
            # Move the run to another day and bind the moved originals again.
            at = f'2099-03-{day:02d}T08:00:00+00:00'
            summary_path, receipt = saved / 'formal-coverage/summary.json', saved / 'formal/completion.json'
            summary, record = formal.read(summary_path), formal.read(receipt)
            for axis, results in (('formal', summary['results']), ('properties', summary['properties']['results'])):
                report = saved / f'formal/{axis}.json'
                batch = formal.read(report)
                for check, item in batch['results' if axis == 'formal' else 'properties'].items():
                    item['run']['at'] = results[check]['run']['at'] = at
                report.write_text(json.dumps(batch))
                record['reports'][axis] = formal.file_hash(report)
            summary_path.write_text(json.dumps(summary))
            record.update(summary_hash=formal.file_hash(summary_path), at=at)
            receipt.write_text(json.dumps(record))
            entries.append(dict(report=f'{name}/formal/properties.json', product='shop', environment='host-a',
                                completion=True))
            return record['verify_ms']

        fresh = [save('a', 1, True), save('b', 2, True)]
        reused = [save('c', 3, False), save('d', 4, False), save('e', 17, False)]
        index = Path('.work/completed.json')

        def costs():
            index.write_text(json.dumps(entries))
            return formal_bench.trend([index])

        result = costs()
        window, = result['completion_cost']['fresh']['windows']
        self.assertEqual((window['verify_ms']['first'], window['verify_ms']['last']), tuple(fresh))
        window, = result['completion_cost']['reused_design']['windows']
        self.assertEqual(window['verify_ms'], formal_bench.spread(reused))
        weeks = window['weeks']
        self.assertEqual(weeks['missing_week_numbers'], [2])
        self.assertEqual([(row['week'], row['runs'], row['verify_ms']) for row in weeks['observations']],
                         [(1, 2, formal_bench.spread(reused[:2])), (3, 1, formal_bench.spread(reused[2:]))])
        self.assertEqual(weeks['observations'][0]['design_checks'], {'executed': 0, 'reused': 2})
        # Reused design never counts towards the strict comparison of fresh runs.
        self.assertFalse(result['observed']['comparable_four_weeks'])
        entries[-1]['environment'] = 'host-b'
        _, moved = costs()['completion_cost']['reused_design']['windows']
        self.assertEqual(moved['changed_from_previous'], ['environment'])
        self.assertIsNone(moved['verify_ms'])

    def test_selection_cost_includes_exclusions_and_requires_the_same_full_plan(self):
        self.adopt()
        self.verify(5)
        idle = self.run_and_save('idle', '--scope', 'properties', '--changed')
        self.verify(5)
        full = formal.OUTPUT / 'properties.json'
        self.assertEqual(formal_bench.compare_selection(idle, full)['executed'], 0)
        Path('orders.txt').write_text('4')
        selected = self.run_and_save('dev', '--scope', 'properties', '--changed')
        self.verify(5)
        comparison = formal_bench.compare_selection(selected, full)
        self.assertEqual(comparison['selected_checks'], ['impl-orders'])
        self.assertEqual(comparison['not_executed'], ['impl-refunds'])
        self.assertEqual(comparison['verify_ms'], formal.read(full.with_name('completion.json'))['verify_ms'])
        remote = Path('.work/remote-dev.json')
        remote.write_text(json.dumps(dict(formal.read(selected), ci={'commit': 'a' * 40, 'job_id': 'retry'})))
        with self.assertRaisesRegex(ValueError, '작업 시도'):
            formal_bench.compare_selection(remote, full)
        with self.assertRaisesRegex(ValueError, 'plan_hash'):
            formal_bench.compare_selection(idle, full)
        # Only the excluded check changes. The selected input alone would still match.
        Path('refunds.txt').write_text('4')
        self.verify(5)
        with self.assertRaisesRegex(ValueError, 'plan_hash'):
            formal_bench.compare_selection(selected, full)

    def test_completed_trend_binds_both_axes_build_logs_and_aggregate_to_one_attempt(self):
        checks, profiles = self.adopt()
        # An ordinary fixed test supplies a method ID but no generator workload.
        program = CHECK.replace("'collected': 1", "'test_ids': [name], 'collected': 1")
        Path('check.py').write_text(program.replace("Path(os.environ['FORMAL_WORKLOAD'])",
                                                   "if os.environ['FORMAL_SCOPE'] == 'formal': Path(os.environ['FORMAL_WORKLOAD'])"))
        entries = []
        for number in (1, 2):
            if formal.OUTPUT.exists():
                shutil.rmtree(formal.OUTPUT)
            self.verify(5)
            saved = Path('.work') / str(number)
            shutil.copytree('.work/reports', saved)
            entries.append(dict(report=f'{number}/formal/properties.json', product='shop', environment='host-a',
                                completion=True, builds=profiles))

        def compare(**override):
            index = Path('.work/completed.json')
            index.write_text(json.dumps([entries[0], dict(entries[1], **override)]))
            return formal_bench.trend([index])

        measured = compare()
        costs = [row['completion']['coverage_ms'] for row in measured['runs']]
        window, = measured['series']['full']['windows']
        self.assertEqual(window['weeks']['observations'][0]['coverage_ms'], sum(costs) / 2)
        self.assertEqual(measured['runs'][0]['completion']['counts'],
                         {scope: {'executed': 2, 'reused': 0} for scope in ('formal', 'properties')})
        self.assertEqual(set(measured['runs'][1]['builds']), set(checks))
        self.assertEqual(list(measured['runs'][1]['hotspots']['by_kind']), ['test'])
        self.assertEqual({row['kind'] for row in measured['runs'][1]['hotspots']['top']}, {'test'})
        self.assertEqual(measured['runs'][1]['builds']['impl-orders'], {
            'declared': {k: v for k, v in profiles[0].items() if k != 'checks'}, 'observed': None})
        with self.assertRaisesRegex(ValueError, 'observed'):
            compare(builds=[dict(profiles[0], observed={'python_version': '3.13'}), profiles[1]])
        for change in ({'cache': 'cold'}, {'jobs': 2}, {'toolchain': 'Python 3.12'}):
            different = compare(builds=[profiles[0], dict(profiles[1], **change)])
            self.assertEqual(different['series']['full']['windows'][1]['changed_from_previous'], ['builds'])
        for invalid in (profiles[:1], profiles * 2, [dict(profiles[0], checks=['other'])],
                        [dict(profiles[0], jobs=0)], [dict(profiles[0], cache='unknown')]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare(builds=invalid)
        with self.assertRaisesRegex(ValueError, 'completion'):
            compare(completion=False)
        log = formal.read(saved / 'formal/properties.json')['properties']['impl-orders']['evidence']
        for relative in ('formal/formal.json', 'formal/properties.json', 'formal-coverage/summary.json',
                         Path(log).relative_to('.work/reports')):
            file = saved / relative
            original = file.read_bytes()
            file.write_bytes(original + b' ')
            with self.subTest(file=relative), self.assertRaisesRegex(ValueError, '지문 불일치'):
                compare()
            file.write_bytes(original)
        receipt = saved / 'formal/completion.json'
        record = formal.read(receipt)
        self.assertEqual(record.pop('producer_hashes'), {})
        # A receipt without producers needs no digests, so earlier archives stay readable.
        receipt.write_text(json.dumps(record))
        compare()
        original = saved / f"formal/evidence-{record['attempt']}/mutations.json"
        original.parent.mkdir()
        original.write_text('{}')
        claimed = dict(record, producers={'mutations': 'inject'})
        receipt.write_text(json.dumps(claimed))
        with self.assertRaisesRegex(ValueError, 'producer_hashes'):
            compare()
        receipt.write_text(json.dumps(dict(claimed, producer_hashes={'mutations': formal.file_hash(original)})))
        with self.assertRaisesRegex(ValueError, '완료 판정'):
            compare()
        del record['reports']['formal']
        receipt.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, '누락'):
            compare()

    def test_archive_keeps_every_completion_once_and_never_rewrites_a_retained_run(self):
        _, profiles = self.adopt()
        builds = Path('.work/builds.json')
        builds.write_text(json.dumps(profiles))
        folder = Path('.work/archive')

        def keep(**override):
            options = {'product': 'shop', 'environment': 'host-a', 'builds': builds, **override}
            return formal_bench.archive(Path('.'), folder, **options)

        def contents():
            return {path.relative_to(folder).as_posix(): path.read_bytes()
                    for path in folder.rglob('*') if path.is_file()}

        def rejects(message, **override):
            before = contents() if folder.exists() else {}
            with self.subTest(message=message), self.assertRaisesRegex((ValueError, OSError), message):
                keep(**override)
            self.assertEqual(contents() if folder.exists() else {}, before)

        rejects('완료 기록이 없습니다')
        self.verify(5)
        first = keep()
        self.assertEqual({axis: (row['entries'], row['added']) for axis, row in first['indexes'].items()},
                         {'formal': (1, True), 'properties': (1, True)})
        single = formal_bench.trend([folder / 'properties.json'])
        self.assertEqual(single['observed']['days_short_of_four_weeks'], 28)
        self.assertFalse(single['observed']['comparable_four_weeks'])
        self.assertIsNone(single['series']['full']['windows'][0]['elapsed_ms'])
        self.assertEqual(single['series']['full']['windows'][0]['missing_workload'],
                         {'impl-orders': 'test_ids', 'impl-refunds': 'test_ids'})
        portable = formal_bench.trend([folder])
        self.assertEqual(portable['runs'][0]['completion']['attempt'], first['attempt'])
        cli = subprocess.run([sys.executable, SOURCE / 'formal_bench.py', '--trend', folder, '--require-four-weeks'],
                             capture_output=True)
        self.assertEqual(cli.returncode, 1, cli.stderr)
        self.assertEqual(json.loads(cli.stdout)['observed']['days_short_of_four_weeks'], 28)
        rejects('제품·환경', environment='other')
        retained = contents()
        again = keep()
        self.assertEqual([row['added'] for row in again['indexes'].values()], [False, False])
        self.assertEqual(contents(), retained)

        self.verify(6)
        rejects('서로 다른 제품', product='blog')
        receipt = formal.OUTPUT / 'formal.json'
        original = receipt.read_bytes()
        receipt.write_bytes(original + b' ')
        rejects('지문 불일치')
        receipt.write_bytes(original)
        log = Path(formal.read(formal.OUTPUT / 'properties.json')['properties']['impl-orders']['evidence'])
        saved = log.read_bytes()
        log.write_bytes(saved + b' ')
        rejects('실행 로그')
        log.write_bytes(saved)
        (folder / '.lock').write_text('')
        rejects('다른 보관')
        (folder / '.lock').unlink()

        second = keep()
        self.assertEqual([row['entries'] for row in second['indexes'].values()], [2, 2])
        grown = contents()
        self.assertTrue(all(grown[name] == data for name, data in retained.items()
                            if name not in ('formal.json', 'properties.json')))
        report = formal_bench.trend([folder / 'properties.json'])
        self.assertEqual([row['completion']['attempt'] for row in report['runs']],
                         [first['attempt'], second['attempt']])
        self.assertEqual(set(report['runs'][1]['builds']), {'impl-orders', 'impl-refunds'})
        self.assertEqual(len(formal_bench.trend([folder / 'formal.json'])['runs']), 2)

        summary = folder / second['attempt'] / 'formal-coverage/summary.json'
        summary.write_bytes(summary.read_bytes() + b' ')
        rejects('덮어쓰지 않습니다')

        def cli(*args):
            return subprocess.run([sys.executable, SOURCE / 'formal_bench.py', *args],
                                  capture_output=True, encoding='utf-8')

        done = cli('.', '--archive', '.work/other', '--product', 'shop', '--environment', 'host-a')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['attempt'], second['attempt'])
        for args in (('.', '--archive', 'a', '--product', 'shop'), ('--archive', 'a', '--product', 'p',
                     '--environment', 'e'), ('.', '--product', 'shop'),
                     ('.', '--archive', 'a', '--product', 'p', '--environment', 'e', '--top', '1')):
            with self.subTest(args=args):
                self.assertEqual(cli(*args).returncode, 2)

    def test_hotspots_share_only_executed_command_time_and_report_only_measured_phases(self):
        first, second = [self.run_and_save(name, '--scope', 'properties') for name in ('first', 'second')]
        batch = formal.read(second)
        orders, refunds = (batch['properties'][key]['run'] for key in ('impl-orders', 'impl-refunds'))
        orders.update(duration_ms=300, spawn_ms=2, workload={'cases': 1, 'setup_ns': 4_000_000, 'judge_ns': 1_000_000,
                                                 'build_ns': 5_000_000})
        refunds.update(duration_ms=100, spawn_ms=1, workload={'states': 1, 'wait_ns': 2_000_000})
        second.write_text(json.dumps(batch))
        ranked = formal_bench.trend([first, second])['runs'][1]['hotspots']
        self.assertEqual((ranked['command_ms'], ranked['checks']),
                         (400, {'executed': 2, 'reused': 0, 'excluded': 0}))
        self.assertEqual([(row['check'], row['percent'], row['phases_ms']) for row in ranked['top']],
                         [('impl-orders', 75, {'setup': 4, 'judge': 1, 'build': 5}),
                          ('impl-refunds', 25, {'wait': 2})])
        self.assertEqual([row['cumulative_percent'] for row in ranked['top']], [75, 100])
        self.assertEqual(ranked['phases']['build'], {'checks': 1, 'ms': 5})
        self.assertIsNone(ranked['by_kind'])
        # A measured command without phases gets none from its elapsed time.
        unphased = formal_bench.trend([first, second])['runs'][0]['hotspots']
        self.assertEqual(set(unphased['phases'].values()), {None})

        reused = [self.run_and_save('full', '--fresh'), self.run_and_save('idle')]
        idle = formal_bench.measure(Path.cwd(), [], report=reused[1])['base_inputs']['cost']['hotspots']
        self.assertEqual((idle['command_ms'], idle['top'], idle['checks']),
                         (None, [], {'executed': 0, 'reused': 2, 'excluded': 0}))

    def test_hotspot_kinds_come_only_from_the_inventory_the_batch_ran_with(self):
        self.adopt()
        report = self.run_and_save('full', '--fresh')

        def ranked():
            return formal_bench.measure(Path.cwd(), [], top=1, report=report)['base_inputs']['cost']['hotspots']

        current = ranked()
        self.assertEqual([row['kind'] for row in current['top']], ['model'])
        self.assertEqual({kind: row['checks'] for kind, row in current['by_kind'].items()}, {'model': 2})
        inventory = Path('formal-coverage.json')
        inventory.write_text(inventory.read_text() + '\n')
        changed = ranked()
        self.assertIsNone(changed['by_kind'])
        self.assertIsNone(changed['top'][0]['kind'])

    def test_trend_uses_tool_events_not_claims_about_cache_settings(self):
        observations = dict(cargo_fresh=3, cargo_rebuilt=1)
        Path('check.py').write_text(CHECK.replace("'collected': 1", "'tool_observations': " + repr(observations)
                                                  + ", 'collected': 1"))
        first, second = [self.run_and_save(name, '--scope', 'properties') for name in ('before', 'after')]
        index = self.trend_index([first, second])
        batch = formal.read(second)
        item = batch['properties']['impl-orders']
        item['tool_observations'] = dict(cargo_fresh=4, cargo_rebuilt=0)
        second.write_text(json.dumps(batch))
        report = formal_bench.trend([index])
        self.assertEqual(report['runs'][0]['builds']['impl-orders'], {'declared': None, 'observed': observations})
        self.assertEqual(report['series']['full']['windows'][1]['changed_from_previous'], ['builds'])
        for bad in ({'cache': 'cold'}, {'cargo_fresh': 1}, {'go_test_cached': True, 'go_test_ran': 1},
                    {'node_version': ''}, {'jobs': 4}, {'java_version': '23', 'python_version': '3.13'}):
            item['tool_observations'] = bad
            second.write_text(json.dumps(batch))
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'tool_observations'):
                formal_bench.trend([index])

    def test_trend_starts_a_new_window_when_conditions_change(self):
        paths = [self.run_and_save('first', '--fresh'), self.run_and_save('second', '--fresh')]
        moved = self.run_and_save('moved', '--fresh')
        self.group('.agents/skills/verify-refunds', 'design-returns', 'refunds')
        renamed = self.run_and_save('renamed', '--fresh')
        heavier = self.run_and_save('heavier', '--fresh')
        batch = formal.read(heavier)
        batch['results']['design-orders']['run']['workload'] = {'states': 2}
        heavier.write_text(json.dumps(batch))
        other = {'environment': 'host-b'}
        index = self.trend_index([*paths, (moved, other), (renamed, other), (heavier, other)])

        windows = formal_bench.trend([index])['series']['full']['windows']
        self.assertEqual([window['changed_from_previous'] for window in windows],
                         [[], ['environment'], ['workload'], ['workload']])
        self.assertIsNotNone(windows[0]['elapsed_ms'])
        self.assertTrue(all(window['elapsed_ms'] is None for window in windows[1:]))

    def test_trend_separates_limits_per_test_volumes_and_selection_not_reporting_order(self):
        first, second = [self.run_and_save(name, '--scope', 'properties') for name in ('first', 'second')]
        baseline = dict(cases=10, sequence_limit=5, max_sequence=2, concurrency=2, test_cases={'a': 4, 'b': 6})
        index = self.trend_index([first, second])

        def submit(path, workload):
            batch = formal.read(path)
            batch['properties']['impl-orders'].update(collected=2, executed=2, test_ids=list(workload['test_cases']))
            batch['properties']['impl-orders']['run']['workload'] = workload
            path.write_text(json.dumps(batch))

        submit(first, baseline)
        submit(second, dict(baseline, test_cases={'b': 6, 'a': 4}, setup_ns=1, judge_ns=7))
        same, = formal_bench.trend([index])['series']['full']['windows']
        self.assertIsNotNone(same['elapsed_ms'])
        for change in (dict(sequence_limit=6), dict(concurrency=1), dict(test_cases={'a': 5, 'b': 5}),
                       dict(test_cases={'a': 4, 'c': 6}), dict(rejected=3), dict(class_hits={'retry': 2})):
            with self.subTest(change=change):
                submit(second, dict(baseline, **change))
                old, new = formal_bench.trend([index])['series']['full']['windows']
                self.assertEqual(new['changed_from_previous'], ['workload'])
                self.assertIsNone(old['elapsed_ms'])
                self.assertIsNone(new['elapsed_ms'])
                self.assertIn(next(iter(change)), new['workload_changes']['impl-orders'])
        for path, hits in [(first, [1, 0]), (second, [0, 1])]:
            submit(path, dict(baseline, class_hits={'retry': 1},
                              test_class_hits={a: {'retry': n} for a, n in zip('ab', hits)}))
        _, moved = formal_bench.trend([index])['series']['full']['windows']
        self.assertEqual(moved['workload_changes'], {'impl-orders': ['test_class_hits']})
        submit(first, baseline)
        submit(second, baseline)
        batch = formal.read(second)
        batch['selection']['mode'] = 'changed'
        second.write_text(json.dumps(batch))
        old, new = formal_bench.trend([index])['series']['full']['windows']
        self.assertEqual(new['changed_from_previous'], ['selection'])

        paths = [self.run_and_save(name, '--fresh') for name in ('model-a', 'model-b')]
        for path, limit in zip(paths, (4, 8)):
            batch = formal.read(path)
            batch['results']['design-orders']['run']['workload'].update(depth=3, depth_limit=limit,
                                                                         state_hits={'retry': int(limit == 4)})
            path.write_text(json.dumps(batch))
        old, new = formal_bench.trend([self.trend_index(paths)])['series']['full']['windows']
        self.assertEqual(new['changed_from_previous'], ['workload'])
        self.assertEqual(new['workload_changes']['design-orders'], ['depth_limit', 'state_hits'])

    def test_trend_rejects_mixed_duplicate_or_uncosted_receipts(self):
        first = self.run_and_save('first', '--fresh')
        second = self.run_and_save('second', '--fresh')

        def rejects(rows, message):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                formal_bench.trend(rows)

        rejects([first], '2개 이상')
        rejects([first, first], '같은 실행')
        rejects([first, self.altered(first, elapsed_ms=1)], '같은 실행')
        rejects([second, first], '시각 순서')
        rejects([self.trend_index([first, (second, {'at': '2025-03-01T00:00:00Z'})])], '색인 at')
        rejects([first, self.run_and_save('impl', '--scope', 'properties')], '섞였습니다')
        rejects([first, self.run_and_save('skill', '--skill', 'verify-orders')], '대상을 지정')
        batch = formal.read(second)
        batch['ci'] = {'commit': 'a' * 40, 'job_id': 'build'}
        remote = Path('.work/remote.json')
        remote.write_text(json.dumps(batch))
        rejects([first, remote], '섞였습니다')
        del batch['ci'], batch['metrics']['collect_ms']
        remote.write_text(json.dumps(batch))
        rejects([first, remote], 'collect_ms')
        rejects([self.trend_index([first, (second, {'product': 'blog'})])], '서로 다른 제품')
        rejects([self.trend_index([first, (second, {'revision': 'x'})])], '알 수 없는 필드')

    def test_wrong_change_labels_do_not_yield_a_cost_comparison(self):
        paths = self.series(['--fresh'], [])
        full, unchanged, private, shared = paths
        for swapped, labels in (([full, private, unchanged, shared], ('unchanged', 'private')),
                                ([full, unchanged, shared, private], ('private', 'shared'))):
            result = formal_bench.compare_series(swapped)['runs']
            for label in labels:
                self.assertIsNone(result[label]['vs_full'], result[label])
        batch = formal.read(private)
        batch['ci'] = {'commit': 'a' * 40, 'job_id': 'different-build'}
        private.write_text(json.dumps(batch))
        self.rejects(paths, 2, private, 'CI 대상 커밋')

    def test_missing_measurements_and_setup_changes_are_not_presented_as_results(self):
        paths = self.series(['--fresh'], [])
        batch = formal.read(paths[2])
        del batch['metrics']['hashed_files'], batch['metrics']['recheck_hashed_files']
        del batch['metrics']['input_cost']  # A receipt saved before input cost was recorded.
        batch['metrics']['reasons'] = {'verify-orders': '환경, orders.txt'}
        paths[2].write_text(json.dumps(batch))
        private = formal_bench.compare_series(paths)['runs']['private']
        self.assertIsNone(private['hashed_files'])
        self.assertIsNone(private['recheck']['recheck_hashed_files'])
        self.assertIsNone(private['input_cost'])
        self.assertIsNone(private['vs_full'])
        self.assertIn('실행기·환경·도구 변경', private['flags'])

    def test_failed_change_run_has_no_time_comparison(self):
        paths = [self.run_and_save('full', '--fresh'), self.run_and_save('unchanged')]
        Path('orders.txt').write_text('9')
        paths.append(self.run_and_save('private', expected=1))
        Path('orders.txt').write_text('2')
        Path('limit.txt').write_text('5')
        paths.append(self.run_and_save('shared'))
        result = formal_bench.compare_series(paths)['runs']
        self.assertEqual(result['private']['status'], {'passed': 1, 'failed': 1, 'not_run': 0})
        self.assertIsNone(result['private']['vs_full'])
        self.assertIsNone(result['shared']['vs_full'])
        self.assertIn('변경한 입력을 하나로 한정할 수 없음', result['shared']['flags'])

    def test_rerun_of_unobserved_check_and_evidence_from_outside_the_series_are_flagged(self):
        self.group('.agents/skills/verify-refunds', 'design-refunds', 'refunds', 'unobserved')
        full = self.run_and_save('full', '--fresh')
        Path('orders.txt').write_text('2')
        self.run_and_save('unsaved')
        unchanged = self.run_and_save('unchanged')
        Path('orders.txt').write_text('1')
        private = self.run_and_save('private')
        Path('limit.txt').write_text('5')
        shared = self.run_and_save('shared')
        result = formal_bench.compare_series([full, unchanged, private, shared])['runs']
        self.assertEqual(result['unchanged']['unexpected_reselection'], {'verify-refunds': '입력 관찰 불완전'})
        self.assertEqual(result['unchanged']['flags'],
                         ['예상하지 않은 재선택', '이 시리즈 밖 실행 결과 재사용: design-orders'])
        self.assertIsNone(result['unchanged']['vs_full'])
        self.assertEqual(result['private']['changed'], ['orders.txt'])
        self.assertEqual(result['private']['flags'], ['예상하지 않은 재선택'])
        self.assertIsNone(result['private']['vs_full'])
        self.assertIsNotNone(result['shared']['vs_full'])


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class PairedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(chdir(tmp.name))
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.git('init', '-q')
        # Enough files for prefetch to leave its serial path.
        self.contents = {f'f{n:02}.txt': b'x' * n for n in range(40)}
        for name, content in self.contents.items():
            Path(name).write_bytes(content)

    def git(self, *args):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', *args],
                       check=True, capture_output=True)

    def compare(self, *args, **kwargs):
        with redirect_stderr(StringIO()):
            return formal_bench.compare_hashing(Path.cwd(), *args, **kwargs)

    def test_both_methods_fingerprint_the_same_bytes_in_alternating_order(self):
        result = self.compare(3)
        self.assertEqual([(row['pair'], row['method']) for row in result['runs']],
                         [(1, 'serial'), (1, 'current'), (2, 'current'), (2, 'serial'),
                          (3, 'serial'), (3, 'current')])
        fingerprints = {name: sha256(content) for name, content in self.contents.items()}
        identity = result['identity']
        self.assertEqual(identity['fingerprints_sha256'], formal.digest(fingerprints))
        size = sum(map(len, self.contents.values()))
        for row in (result['warmup'], *result['runs']):
            self.assertEqual((row['files'], row['hashed_files'], row['hashed_bytes']), (40, 40, size))
        for method, medians in result['median'].items():
            values = sorted(row['hash_ms'] for row in result['runs'] if row['method'] == method)
            self.assertEqual(medians['hash_ms'], values[1])

        sampled = self.compare(1, sample=4)['identity']
        self.assertEqual((sampled['files'], sampled['hashed_files']), (40, 4))
        # A sample limits hashing, not the compared path list.
        self.assertEqual(sampled['paths_sha256'], identity['paths_sha256'])

    def test_work_tree_or_revision_changes_between_runs_are_rejected(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        original = formal.Workspace
        changes = {'내용': lambda: Path('f01.txt').write_bytes(b'changed'),
                   '경로': lambda: Path('added.txt').write_bytes(b''),
                   'HEAD': lambda: self.git('commit', '-qm', 'next', '--allow-empty')}
        for message, change in changes.items():
            built = []

            def workspace():
                # The last of the warmup and one pair starts after the change.
                built.append(None)
                if len(built) == 3:
                    change()
                return original()

            with self.subTest(message), patch.object(formal, 'Workspace', workspace), \
                    self.assertRaisesRegex(ValueError, message):
                self.compare(1)

    def test_cli_keeps_paired_measurement_apart_from_other_analyses(self):
        def cli(*args):
            return subprocess.run([sys.executable, SOURCE / 'formal_bench.py', *args],
                                  capture_output=True, encoding='utf-8')

        done = cli('.', '--pairs', '1')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(set(json.loads(done.stdout)['median']), {'serial', 'current'})
        for args in (('.', '--pairs', '0'), ('.', '--pairs', '1', '--top', '1'),
                     ('.', '--pairs', '1', '--change', 'f01.txt'), ('.', '--pairs', '1', '--report', 'r.json'),
                     ('--pairs', '1', '--series', 'a', 'b', 'c', 'd')):
            with self.subTest(args):
                self.assertEqual(cli(*args).returncode, 2)


class ChildMeasureTest(unittest.TestCase):
    def test_one_check_exposes_its_children_without_adding_them_to_command_time(self):
        children = [{'kind': 'build', 'id': 'fixtures', 'duration_ns': 2_000_000},
                    {'kind': 'test', 'id': 'retry', 'duration_ns': 9_000_000},
                    {'kind': 'scenario', 'id': 'refund', 'duration_ns': 9_000_000, 'count': 3}]
        run = {'origin': 'executed', 'duration_ms': 10, 'workload': {'children': children}}
        items = {'admin': {'status': 'passed', 'run': run}}
        metrics = {'reused': 0, 'excluded': 0}

        report = formal_bench.hotspots(items, metrics, top=2)
        self.assertEqual(report['command_ms'], 10)
        self.assertEqual(report['review']['children'], [
            {'check': 'admin', 'kind': 'scenario', 'id': 'refund', 'duration_ms': 9, 'count': 3},
            {'check': 'admin', 'kind': 'test', 'id': 'retry', 'duration_ms': 9}])
        row = formal_bench.check_costs(items)['admin']
        self.assertEqual([child['id'] for child in row['children']], ['fixtures', 'retry', 'refund'])
        self.assertIsNone(row['generation_ms'])
        self.assertIsNone(report['phases']['generation'])

        run['workload'] = {'cases': 1, 'setup_ns': 0, 'generation_ns': 4_000_000, 'judge_ns': 0}
        report = formal_bench.hotspots(items, metrics)
        self.assertEqual(report['phases']['generation'], {'checks': 1, 'ms': 4})
        self.assertIsNone(report['review']['children'])
        self.assertIsNone(formal_bench.check_costs(items)['admin']['children'])


if __name__ == '__main__':
    unittest.main()
