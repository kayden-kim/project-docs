# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Compare receipts the actual runner saved for full, unchanged, private and shared change runs,
and the paired serial and prefetch fingerprint measurement."""

from contextlib import chdir, redirect_stderr, redirect_stdout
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


SOURCE = Path(__file__).resolve().parent
CHECK = '''import json, os, sys
from pathlib import Path

name, extra = sys.argv[1], sys.argv[2:]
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
        batch = formal.read(private)
        other = Path('.work/other.json')
        other.write_text(json.dumps(dict(batch, inventory_hash='other')))
        self.rejects(paths, 2, other, '규칙 목록')
        batch['results']['design-refunds']['run']['origin'] = 'previous'
        other.write_text(json.dumps(batch))
        self.rejects(paths, 2, other, '실행 근거')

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
        batch['metrics']['reasons'] = {'verify-orders': '환경, orders.txt'}
        paths[2].write_text(json.dumps(batch))
        private = formal_bench.compare_series(paths)['runs']['private']
        self.assertIsNone(private['hashed_files'])
        self.assertIsNone(private['recheck']['recheck_hashed_files'])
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


if __name__ == '__main__':
    unittest.main()
