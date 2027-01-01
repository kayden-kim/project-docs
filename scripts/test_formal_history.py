# /// script
# requires-python = ">=3.11"
# ///
"""A real two-commit product and recorded logs, judged by the history CLI in a separate process."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'scripts/formal_history.py'
VIOLATION = 'refunded-twice'
SIDES = {'then': {'kind': 'unit', 'provenance': 'then'},
         'generated': {'kind': 'generated', 'provenance': 'regression'}}
OLD_CHECK = b'def test_refund_once(): ...\n'
LATE_CHECK = b'def test_refund_found_later(): ...\n'
DISCLOSED = '2026-02-01T00:00:00+00:00'


def sha(content):
    return hashlib.sha256(content).hexdigest()


def recipe(side, *, seed=7, input_name=b'order-1', source='test_refund.py'):
    return json.dumps({'check': f'{side}::refund', 'input_hash': sha(input_name), 'seed': seed,
                       'sources': [source]}).encode()


class HistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = ROOT / '.work/tmp'
        work.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work, prefix='history-')
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name).resolve()
        repository = cls.folder / 'product'
        repository.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='t',
                   GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')

        def git(*args):
            return subprocess.run(['git', *args], cwd=repository, env=env, check=True,
                                  capture_output=True).stdout.decode().strip()

        def commit(date, files):
            for name, content in files.items():
                (repository / name).write_bytes(content)
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
            git('add', '-A')
            git('commit', '-qm', 'change')
            return git('rev-parse', 'HEAD')

        git('init', '-q')
        cls.cutoff = commit('2026-01-01T00:00:00+00:00', {
            'refund.py': b'def refund(): return 1\n', 'test_refund.py': OLD_CHECK,
            'then.recipe.json': recipe('then'), 'generated.recipe.json': recipe('generated'),
            'unseeded.recipe.json': recipe('generated', seed=None)})
        # The defect ships, and a check and input chosen after the disclosure are already in the old revision.
        cls.old = commit('2026-03-01T00:00:00+00:00', {
            'refund.py': b'def refund(): return 2\n', 'test_late.py': LATE_CHECK,
            'late.recipe.json': recipe('generated', input_name=b'reported-order', source='test_late.py')})
        cls.fixed = commit('2026-03-02T00:00:00+00:00', {'refund.py': b'def refund(): return 1\n'})

    def setUp(self):
        self.output = self.folder / 'history'
        self.output.mkdir()
        self.addCleanup(shutil.rmtree, self.output)
        self.data = {'repository': '../product', 'rounds': 3, 'sides': deepcopy(SIDES), 'defects': {
            'D1': {'old': self.old, 'fixed': self.fixed, 'sides': {side: VIOLATION for side in SIDES}}}, 'runs': []}
        # The then check passes on both revisions; the generated one reproduces the defect.
        for number in range(1, 4):
            for side in list(SIDES) if number % 2 else list(SIDES)[::-1]:
                for version in ('old', 'fixed'):
                    broken = side == 'generated' and version == 'old'
                    self.record(side, number, version, status='violation' if broken else 'passed',
                                violation=VIOLATION if broken else None, duration_ns=number * 100)

    def record(self, side, number, version, *, duration_ns=100, exit=None, log=None, **changes):
        """Add or replace one run. `exit` follows the status unless given."""
        receipt = {'status': 'passed', 'violation': None, 'revision': getattr(self, version),
                   'check': f'{side}::refund', 'input_hash': sha(b'order-1'), 'seed': 7, 'cases': 1,
                   'sources': {'test_refund.py': sha(OLD_CHECK)}, **changes}
        name = f'{side}-{number}-{version}.log'
        content = log if log is not None else (
            f'run {name}\nHISTORY_RECEIPT {json.dumps(receipt)}\n'.encode())
        (self.output / name).write_bytes(content)
        row = {'defect': 'D1', 'side': side, 'round': number, 'version': version, 'log': name,
               'log_hash': sha(content), 'exit': int(receipt['status'] != 'passed') if exit is None else exit,
               'duration_ns': duration_ns}
        runs = self.data['runs']
        for index, run in enumerate(runs):
            if (run['side'], run['round'], run['version']) == (side, number, version):
                runs[index] = row
                return row
        runs.append(row)
        return row

    def evaluate(self):
        path = self.output / 'history.json'
        path.write_text(json.dumps(self.data), encoding='utf-8')
        return subprocess.run([sys.executable, '-B', CLI, path], capture_output=True, encoding='utf-8')

    def report(self, code=0):
        done = self.evaluate()
        self.assertEqual(done.returncode, code, done.stderr)
        return json.loads(done.stdout)

    def rejected(self, message):
        done = self.evaluate()
        self.assertEqual((done.returncode, done.stdout), (2, ''), done.stderr)
        self.assertIn(message, done.stderr)

    def pre_discovery(self, **discovery):
        for side in self.data['sides'].values():
            side['provenance'] = 'pre-discovery'
        self.data['defects']['D1']['discovery'] = {
            'cutoff': self.cutoff, 'disclosed_at': DISCLOSED, 'record': 'INC-1',
            'recipes': {side: f'{side}.recipe.json' for side in SIDES}, **discovery}

    def record_side(self, side, **changes):
        """Every run of one side alike, so only the comparison with the frozen recipe can object."""
        for number in range(1, 4):
            for version in ('old', 'fixed'):
                broken = side == 'generated' and version == 'old'
                self.record(side, number, version, status='violation' if broken else 'passed',
                            violation=VIOLATION if broken else None, **changes)

    def test_pre_discovery_replays_what_the_cutoff_froze(self):
        self.pre_discovery()
        report = self.report()
        self.assertEqual(report['sides']['generated']['detected'], 1)
        self.assertEqual(report['sides']['generated']['provenance'], 'pre-discovery')
        # A frozen check that no side replays is named, so leaving it out cannot go unnoticed.
        self.assertEqual(report['defects']['D1']['discovery'], {
            'cutoff': self.cutoff, 'disclosed_at': DISCLOSED, 'record': 'INC-1',
            'unreplayed': ['unseeded.recipe.json']})
        self.assertEqual(self.comparison()['groups']['right_only'], ['1:D1'])

    def test_a_check_in_the_old_revision_but_not_at_the_cutoff_is_not_pre_discovery(self):
        self.record_side('generated', input_hash=sha(b'reported-order'),
                         sources={'test_late.py': sha(LATE_CHECK)})
        self.data['sides']['generated']['provenance'] = 'then'
        self.assertEqual(self.report()['sides']['generated']['detected'], 1)
        self.pre_discovery()
        self.rejected('cutoff에 고정한 검사·입력·시드')
        self.data['defects']['D1']['discovery']['recipes']['generated'] = 'late.recipe.json'
        self.rejected('cutoff에 없는 레시피')
        self.record_side('generated', sources={'test_late.py': sha(LATE_CHECK)})
        self.data['defects']['D1']['discovery']['recipes']['generated'] = 'generated.recipe.json'
        self.rejected('실행한 소스가 다릅니다')

    def test_pre_discovery_rejects_a_changed_check_input_seed_or_source_set(self):
        self.pre_discovery()
        for changes, message in (
                ({'check': 'generated::other'}, '검사·입력·시드'),
                ({'input_hash': sha(b'reported-order')}, '검사·입력·시드'),
                ({'seed': 8}, '검사·입력·시드'),
                ({'sources': {'test_refund.py': sha(LATE_CHECK)}}, '실행한 소스가 다릅니다'),
                ({'sources': {'test_refund.py': sha(OLD_CHECK), 'test_late.py': sha(LATE_CHECK)}},
                 '실행한 소스가 다릅니다')):
            with self.subTest(changes=changes):
                self.record_side('generated', **changes)
                self.rejected(message)
        self.record_side('generated', seed=None)
        self.data['defects']['D1']['discovery']['recipes']['generated'] = 'unseeded.recipe.json'
        self.rejected('정수 seed')

    def test_pre_discovery_needs_an_earlier_cutoff_and_a_recipe_for_each_side(self):
        for changes, message in (
                ({'cutoff': self.old}, '앞선 조상'),
                ({'cutoff': self.fixed}, '앞선 조상'),
                ({'disclosed_at': '2025-12-31T00:00:00+00:00'}, 'disclosed_at보다 앞서야'),
                ({'disclosed_at': '2026-02-01T00:00:00'}, '시간대'),
                ({'recipes': {'generated': 'generated.recipe.json'}}, '검사마다 하나씩')):
            with self.subTest(changes=changes):
                self.pre_discovery(**changes)
                self.rejected(message)
        del self.data['defects']['D1']['discovery']
        self.rejected('discovery가 필요')
        self.pre_discovery()
        for side in self.data['sides'].values():
            side['provenance'] = 'regression'
        self.rejected('적지 않습니다')

    def baseline(self, logs, code=1):
        """Archive what the cutoff fixed, with one run log per entry of `logs`: side and receipt changes."""
        paths = []
        for index, (side, changes) in enumerate(logs):
            receipt = {'status': 'passed', 'violation': None, 'revision': self.cutoff, 'check': f'{side}::refund',
                       'input_hash': sha(b'order-1'), 'seed': 7, 'cases': 1,
                       'sources': {'test_refund.py': sha(OLD_CHECK)}, **changes}
            path = self.output / f'base-{index}.log'
            path.write_bytes(f'HISTORY_RECEIPT {json.dumps(receipt)}\n'.encode())
            paths.extend(['--log', path])
        done = subprocess.run([sys.executable, '-B', CLI, '--pins', self.cutoff, '--repository',
                               self.folder / 'product', '--recipe', '.', '--archive', self.output / 'store', *paths],
                              capture_output=True, encoding='utf-8')
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stderr if code == 2 else json.loads(done.stdout)

    def anchor(self, archived, **discovery):
        self.pre_discovery(baseline={'file': Path(archived['baseline']).relative_to(self.output).as_posix(),
                                     'sha256': archived['sha256']}, **discovery)

    def test_a_baseline_keeps_only_passing_runs_of_what_the_cutoff_fixed(self):
        for changes, message in (({'revision': self.old}, '이력에 없습니다'),
                                 ({'input_hash': sha(b'reported-order')}, '레시피의 실행이 아닙니다'),
                                 ({'status': 'violation', 'violation': VIOLATION}, '정상 통과')):
            with self.subTest(changes=changes):
                self.assertIn(message, self.baseline([('then', {}), ('generated', changes)], code=2))
                self.assertFalse((self.output / 'store').exists())
        first = self.baseline([('then', {}), ('generated', {})])
        self.assertEqual((first['added'], first['unproven']), (True, ['unseeded.recipe.json']))
        again = self.baseline([('then', {}), ('generated', {})])
        self.assertEqual((again['added'], again['sha256'], again['recorded_at']),
                         (False, first['sha256'], first['recorded_at']))
        # Another set of runs is another record; the first one stays as it was.
        other = self.baseline([('then', {})])
        self.assertNotEqual(other['baseline'], first['baseline'])
        self.assertEqual(sha(Path(first['baseline']).read_bytes()), first['sha256'])

        self.anchor(other, disclosed_at='2999-01-01T00:00:00+00:00')
        self.rejected('발견 전에 통과한 실행이 없습니다')

    def test_a_baseline_cannot_support_a_claim_retroactively_or_after_alteration(self):
        self.pre_discovery()
        self.assertEqual(self.cohorts()['without_baseline'], ['1:D1'])
        archived = self.baseline([('then', {}), ('generated', {})])
        # Recorded now, long after this disclosure.
        self.anchor(archived)
        self.rejected('disclosed_at 이후')
        self.anchor(archived, disclosed_at='2999-01-01T00:00:00+00:00')
        self.assertEqual(self.report()['defects']['D1']['discovery']['baseline'],
                         {'sha256': archived['sha256'], 'recorded_at': archived['recorded_at']})
        self.assertEqual(self.cohorts()['without_baseline'], [])

        log = next((self.output / 'store/logs').iterdir())
        content = log.read_bytes()
        log.write_bytes(content + b'edited\n')
        self.rejected('보관한 로그가 바뀌었습니다')
        self.assertIn('바뀌었습니다', self.baseline([('then', {}), ('generated', {})], code=2))
        log.write_bytes(content)
        record = Path(archived['baseline'])
        record.write_bytes(record.read_bytes().replace(b'"recorded_at": "2', b'"recorded_at": "1'))
        self.rejected('기준선 지문 불일치')

    def test_a_miss_keeps_its_time_and_detection_needs_the_fixed_pass(self):
        report = self.report()
        then, generated = report['defects']['D1']['sides']['then'], report['defects']['D1']['sides']['generated']
        self.assertEqual((then['outcome'], generated['outcome']), ('missed', 'detected'))
        self.assertEqual((then['median_old_ns'], generated['median_fixed_ns']), (200, 200))
        self.assertEqual([row['old_ns'] for row in then['rounds']], [100, 200, 300])
        totals = report['sides']
        self.assertEqual((totals['then']['median_old_ns'], totals['then']['old_ns_per_detection']), (200, None))
        self.assertEqual(totals['generated']['old_ns_per_detection'], 200)

    def comparison(self, *extra, code=0):
        path = self.output / 'history.json'
        path.write_text(json.dumps(self.data), encoding='utf-8')
        result = subprocess.run([sys.executable, '-B', CLI, path, *extra, '--compare', *SIDES],
                                capture_output=True, encoding='utf-8')
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stderr if code == 2 else json.loads(result.stdout)['comparison']

    def second_archive(self, *, violation='refund-after-cancel', kind='unit'):
        data = deepcopy(self.data)
        data['sides']['then']['kind'] = kind
        defect = data['defects'].pop('D1')
        defect['sides'] = dict.fromkeys(SIDES, violation)
        data['defects']['D2'] = defect
        for row in data['runs']:
            raw = (self.output / row['log']).read_bytes()
            name = f"second-{row['log']}"
            content = b'archive2 ' + raw.replace(VIOLATION.encode(), violation.encode())
            (self.output / name).write_bytes(content)
            row.update(defect='D2', log=name, log_hash=sha(content))
        path = self.output / 'more.json'
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_comparison_counts_only_common_defects_not_rounds_or_uncertain_results(self):
        self.data['sides']['then']['provenance'] = 'regression'
        second = self.second_archive()
        pair = self.comparison(second)
        self.assertEqual(pair['detected'], {'then': 0, 'generated': 2})
        self.assertEqual(pair['groups']['right_only'], ['1:D1', '2:D2'])
        self.record('generated', 2, 'old')
        partial = self.comparison(second, code=1)
        self.assertEqual((partial['paired'], partial['total']), (1, 2))
        self.assertEqual(partial['excluded']['1:D1']['generated'], 'unstable')
        self.record('generated', 2, 'old', status='violation', violation=VIOLATION)
        self.data['sides'].pop('then')
        self.data['defects']['D1']['sides'].pop('then')
        self.data['runs'] = [row for row in self.data['runs'] if row['side'] != 'then']
        missing = self.comparison(second, code=1)
        self.assertEqual(missing['paired'], 1)
        self.assertEqual(missing['excluded']['1:D1'], {'then': 'absent', 'generated': 'detected'})

    def test_comparison_reports_but_does_not_gate_on_an_unselected_control(self):
        self.data['sides']['then']['provenance'] = 'regression'
        self.data['sides']['original'] = {'kind': 'unit', 'provenance': 'then'}
        self.data['defects']['D1']['sides']['original'] = VIOLATION
        self.assertEqual(self.report(1)['sides']['original']['inconclusive'], 1)
        self.assertEqual(self.comparison()['groups']['right_only'], ['1:D1'])

    def cohorts(self, *extra, code=0):
        path = self.output / 'history.json'
        path.write_text(json.dumps(self.data), encoding='utf-8')
        result = subprocess.run([sys.executable, '-B', CLI, path, *extra, '--cohorts'],
                                capture_output=True, encoding='utf-8')
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)['cohorts']

    def test_cohorts_never_promote_a_later_detection_to_pre_discovery(self):
        self.data['sides']['then']['provenance'] = 'pre-discovery'
        self.data['defects']['D1']['discovery'] = {
            'cutoff': self.cutoff, 'disclosed_at': DISCLOSED, 'record': 'INC-1',
            'recipes': {'then': 'then.recipe.json'}}
        report = self.cohorts()
        self.assertEqual(report['unreplayed'], {'1:D1': ['generated.recipe.json', 'unseeded.recipe.json']})
        self.assertEqual(report['provenance']['pre-discovery']['missed'], ['1:D1'])
        self.assertEqual(report['provenance']['regression']['detected'], ['1:D1'])
        then, regression = report['pairs']
        self.assertEqual(then['excluded'], {'1:D1': {'pre-discovery': 'missed', 'then': 'absent'}})
        self.assertEqual(regression['groups']['right_only'], ['1:D1'])

        # An archive without a check fixed before the discovery stays unmeasured, whatever its later checks find.
        report = self.cohorts(self.second_archive_without_discovery(), code=1)
        self.assertEqual((report['total'], report['provenance']['pre-discovery']['absent']), (2, ['2:D2']))
        self.assertEqual(report['provenance']['regression']['detected'], ['1:D1', '2:D2'])
        self.assertEqual(report['pairs'][1]['excluded'], {'2:D2': {'pre-discovery': 'absent', 'regression': 'detected'}})

    def second_archive_without_discovery(self):
        path = self.second_archive()
        data = json.loads(path.read_bytes())
        del data['defects']['D2']['discovery']
        data['sides'].pop('then')
        data['defects']['D2']['sides'].pop('then')
        data['runs'] = [run for run in data['runs'] if run['side'] != 'then']
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_a_cohort_does_not_claim_a_miss_while_one_of_its_checks_is_unjudged(self):
        self.data['sides']['original'] = {'kind': 'unit', 'provenance': 'then'}
        self.data['defects']['D1']['sides']['original'] = VIOLATION
        report = self.cohorts(code=1)['provenance']
        self.assertEqual((report['then']['inconclusive'], report['then']['missed']), (['1:D1'], []))

    def test_comparison_does_not_mix_provenance_or_recount_archives(self):
        self.assertIn('then=then, generated=regression', self.comparison(code=2))
        self.data['sides']['then']['provenance'] = 'regression'
        self.assertIn('다시 썼습니다', self.comparison(self.output / 'history.json', code=2))
        self.assertIn('이미 집계', self.comparison(self.second_archive(violation=VIOLATION), code=2))
        self.assertIn('검사 종류', self.comparison(self.second_archive(kind='conformance'), code=2))

    def test_paired_times_cover_the_same_defects_and_say_why_one_is_withheld(self):
        self.data['sides']['then']['provenance'] = 'regression'
        for number in range(1, 4):
            for version in ('old', 'fixed'):
                broken = version == 'old'
                self.record('generated', number, version, duration_ns=number * 300, cases=50,
                            status='violation' if broken else 'passed', violation=VIOLATION if broken else None)
        second = self.second_archive()
        data = json.loads(second.read_bytes())
        data['sides'].pop('then')
        data['defects']['D2']['sides'].pop('then')
        data['runs'] = [run for run in data['runs'] if run['side'] != 'then']
        second.write_text(json.dumps(data), encoding='utf-8')

        cost = self.comparison(second, code=1)['cost']
        pair = cost['defects']['1:D1']
        self.assertEqual(pair['delta_ns'], {'old': 400, 'fixed': 400})
        self.assertEqual((pair['then']['median_old_cases'], pair['generated']['median_old_cases']), (1, 50))
        self.assertNotIn('2:D2', cost['defects'])
        first, other = cost['archives']
        self.assertEqual((first['defects'], first['delta_ns']['old']), (['D1'], 400))
        # A side that detected nothing has no cost per detection.
        self.assertIsNone(first['sides']['then']['old_ns_per_detection'])
        self.assertEqual(first['sides']['generated']['old_ns_per_detection'], 600)
        self.assertEqual((other['defects'], other['omitted'], other['delta_ns']), ([], ['D2'], None))

        self.data['rounds'] = 1
        self.data['runs'] = [run for run in self.data['runs'] if run['round'] == 1]
        comparison = self.comparison()
        self.assertEqual(comparison['paired'], 1)
        self.assertEqual(comparison['cost']['defects']['1:D1']['blocked'], '3회 미만')
        self.assertIsNone(comparison['cost']['defects']['1:D1']['delta_ns'])
        self.assertEqual(comparison['cost']['archives'][0]['omitted'], ['D1'])

    def test_only_the_expected_violation_is_a_detection(self):
        for changes in ({'status': 'violation', 'violation': 'other-rule'}, {'status': 'error'},
                        {'status': 'violation', 'violation': VIOLATION, 'cases': 0},
                        {'log': b'Traceback: ImportError\n', 'exit': 1}):
            with self.subTest(changes=changes):
                self.record('generated', 2, 'old', **changes)
                report = self.report(1)['defects']['D1']['sides']
                self.assertEqual(report['generated']['outcome'], 'inconclusive')
                self.assertIsNone(report['generated']['median_old_ns'])

    def test_a_check_that_fails_on_the_fixed_revision_is_not_a_miss_or_a_detection(self):
        for number in range(1, 4):
            self.record('then', number, 'fixed', status='violation', violation=VIOLATION)
        then = self.report(1)['defects']['D1']['sides']['then']
        self.assertEqual(then['outcome'], 'inconclusive')
        self.assertIn('고정', then['rounds'][0]['reason'])

    def test_nothing_is_missed_until_some_side_reproduces_the_defect(self):
        for number in range(1, 4):
            self.record('generated', number, 'old', duration_ns=number)
        sides = self.report(1)['defects']['D1']['sides']
        self.assertEqual({side['outcome'] for side in sides.values()}, {'inconclusive'})

    def test_changing_or_missing_rounds_give_no_median(self):
        self.record('generated', 3, 'old')
        sides = self.report(1)['defects']['D1']['sides']
        self.assertEqual((sides['generated']['outcome'], sides['generated']['median_old_ns']), ('unstable', None))
        self.data['runs'] = [run for run in self.data['runs'] if run['round'] != 3]
        report = self.report(1)
        self.assertEqual(report['defects']['D1']['sides']['then']['outcome'], 'inconclusive')
        self.assertIsNone(report['sides']['then']['median_fixed_ns'])

    def test_one_order_change_is_not_an_alternating_comparison(self):
        # Keep round 2 as-is and run its first side first again in round 3.
        self.data['runs'].sort(key=lambda row: (row['round'], row['round'] == 3 and row['side'] == next(iter(SIDES))))
        summary = self.report()['sides']['generated']
        self.assertEqual(summary['detected'], 1)
        self.assertIsNone(summary['old_ns_per_detection'])

    def test_a_check_written_later_cannot_be_called_then(self):
        later = {'test_refund.py': sha(OLD_CHECK + b'def test_twice(): ...\n')}
        for number in range(1, 4):
            for version in ('old', 'fixed'):
                self.record('then', number, version, sources=later)
        self.rejected('당시 검사가 아닙니다')

    def test_both_revisions_use_the_same_check_input_seed_and_the_real_product(self):
        for changes in ({'input_hash': sha(b'order-2')}, {'seed': 8}, {'check': 'generated::other'},
                        {'revision': self.old}):
            with self.subTest(changes=changes):
                self.record('generated', 1, 'fixed', **changes)
                self.rejected('generated' if 'revision' not in changes else '아닌 제품')
                self.record('generated', 1, 'fixed')

    def test_logs_and_revision_pairs_cannot_be_reused_reversed_or_altered(self):
        runs = self.data['runs']
        original = deepcopy(self.data)
        runs[1].update(log=runs[0]['log'], log_hash=runs[0]['log_hash'])
        self.rejected('다시 썼습니다')
        self.data = deepcopy(original)
        first = self.output / original['runs'][0]['log']
        content = first.read_bytes()
        first.write_bytes(b'edited\n')
        self.rejected('지문 불일치')
        first.write_bytes(content)
        self.data = deepcopy(original)
        self.data['runs'].append(deepcopy(self.data['runs'][-1]))
        self.rejected('두 번 기록')
        self.data = deepcopy(original)
        self.data['defects']['D1'].update(old=self.fixed, fixed=self.old)
        self.rejected('fixed는 old 뒤')
        self.data = deepcopy(original)
        self.data['defects']['D2'] = deepcopy(self.data['defects']['D1'])
        self.rejected('다시 셀 수 없습니다')


class RecipeTest(unittest.TestCase):
    """Freeze a recipe from a run before any defect is known, then prove what a commit holds."""

    def setUp(self):
        (ROOT / '.work/tmp').mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=ROOT / '.work/tmp', prefix='recipe-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.repository = self.folder / 'product'
        self.repository.mkdir()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_AUTHOR_NAME='t',
                        GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
                        GIT_COMMITTER_EMAIL='t@example.com')
        self.git('init', '-q')
        (self.repository / 'test_refund.py').write_bytes(OLD_CHECK)
        self.base = self.commit()

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.repository, env=self.env, check=True,
                              capture_output=True).stdout.decode().strip()

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'change', '--allow-empty')
        return self.git('rev-parse', 'HEAD')

    def log(self, name='run.log', **changes):
        receipt = {'status': 'passed', 'violation': None, 'revision': self.base, 'check': 'refund',
                   'input_hash': sha(b'order-1'), 'seed': 7, 'cases': 5,
                   'sources': {'test_refund.py': sha(OLD_CHECK)}, **changes}
        path = self.folder / name
        path.write_text(f'HISTORY_RECEIPT {json.dumps(receipt)}\n', encoding='utf-8')
        return path

    def cli(self, *mode, log, recipe='recipes/refund.json', kind='generated', code=0):
        done = subprocess.run([sys.executable, '-B', CLI, *mode, '--repository', self.repository, '--recipe', recipe,
                               '--log', log, '--kind', kind], capture_output=True, encoding='utf-8')
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return json.loads(done.stdout) if code == 0 else done.stderr

    def test_a_frozen_run_is_proved_only_by_a_commit_that_holds_it(self):
        # Line endings of the checkout do not change what was executed.
        (self.repository / 'test_refund.py').write_bytes(OLD_CHECK.replace(b'\n', b'\r\n'))
        log = self.log()
        self.cli('--freeze', log=log)
        self.assertIn('cutoff에 없는 레시피', self.cli('--prove', self.base, log=log, code=2))
        frozen = self.commit()
        proof = self.cli('--prove', frozen, log=log)
        self.assertEqual((proof['cutoff'], proof['revision'], proof['seed']), (frozen, self.base, 7))
        self.assertEqual(proof['sources'], {'test_refund.py': sha(OLD_CHECK)})
        for changes, message in (({'seed': 8}, '검사·입력·시드'), ({'input_hash': sha(b'order-2')}, '검사·입력·시드'),
                                 ({'sources': {'test_refund.py': sha(LATE_CHECK)}}, '실행한 소스가 다릅니다')):
            with self.subTest(changes=changes):
                self.assertIn(message, self.cli('--prove', frozen, log=self.log('other.log', **changes), code=2))
        # A run on a later product version does not show what existed at the cutoff.
        later = self.commit()
        self.assertIn('이력에 없습니다', self.cli('--prove', frozen, log=self.log(revision=later), code=2))

    def pins(self, revision, folder, code=0):
        done = subprocess.run([sys.executable, '-B', CLI, '--pins', revision, '--repository', self.repository,
                               '--recipe', folder], capture_output=True, encoding='utf-8')
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return json.loads(done.stdout) if code != 2 else done.stderr

    def test_pins_export_only_what_the_commit_holds(self):
        folder = self.repository / 'recipes'
        folder.mkdir()
        (folder / 'refund.json').write_bytes(recipe('generated'))
        (folder / 'gone.json').write_bytes(recipe('then', source='deleted.py'))
        (folder / 'notes.json').write_bytes(b'{"keep": true}')
        held = self.commit()
        # Working tree changes after the commit are not part of it.
        (self.repository / 'test_refund.py').write_bytes(LATE_CHECK)
        (folder / 'later.json').write_bytes(recipe('generated'))
        report = self.pins(held, 'recipes', code=1)
        self.assertEqual(report['commit'], held)
        self.assertEqual(report['recipes'], {'recipes/refund.json': {
            'check': 'generated::refund', 'input_hash': sha(b'order-1'), 'seed': 7,
            'sources': {'test_refund.py': sha(OLD_CHECK)}}})
        self.assertEqual(report['broken'], {'recipes/gone.json': ['deleted.py']})
        self.assertEqual(report['ignored'], ['recipes/notes.json'])
        self.assertIn('레시피가 없습니다', self.pins(self.base, 'recipes', code=2))

    def test_a_source_changed_before_the_commit_is_not_proved(self):
        log = self.log()
        self.cli('--freeze', log=log)
        (self.repository / 'test_refund.py').write_bytes(LATE_CHECK)
        self.assertIn('실행한 소스가 다릅니다', self.cli('--prove', self.commit(), log=log, code=2))

    def test_freeze_writes_nothing_for_an_unusable_run_or_over_another_file(self):
        recipe = self.repository / 'recipes/refund.json'
        for changes, message in (
                ({'status': 'violation', 'violation': VIOLATION}, '정상 통과'),
                ({'cases': 0}, '정상 통과'),
                ({'seed': None}, '정수 seed'),
                ({'revision': '0' * 40}, '저장소에 없는 커밋'),
                ({'sources': {'test_refund.py': sha(LATE_CHECK)}}, '작업 트리의 파일이 다릅니다'),
                ({'sources': {'../run.log': sha(b'')}}, '상대 경로')):
            with self.subTest(changes=changes):
                self.assertIn(message, self.cli('--freeze', log=self.log(**changes), code=2))
                self.assertFalse(recipe.exists())
        self.assertIn('덮어쓸 수 없습니다', self.cli('--freeze', log=self.log(), recipe='test_refund.py', code=2))
        (self.repository / 'notes.json').write_bytes(b'{"keep": true}')
        self.assertIn('덮어쓰지 않습니다', self.cli('--freeze', log=self.log(), recipe='notes.json', code=2))
        self.assertEqual((self.repository / 'notes.json').read_bytes(), b'{"keep": true}')
        # A fixed-input check may have no seed, and a newer run replaces its own recipe.
        self.cli('--freeze', log=self.log(seed=None), kind='unit')
        self.cli('--freeze', log=self.log())
        self.assertEqual(json.loads(recipe.read_bytes())['seed'], 7)


if __name__ == '__main__':
    unittest.main()
