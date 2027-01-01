# /// script
# requires-python = ">=3.11"
# ///
"""Regression cases for parallel work, unobserved time and recording that must not lose entries."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
import formal_effort
from formal_effort import measure, start, stop


WORK = dict(rule='credit', change='retry', actor='A', kind='human', activity='review',
            start='2026-01-01T09:00:00+09:00', end='2026-01-01T09:01:00+09:00')
SCRIPT = Path(__file__).with_name('formal_effort.py')


def at(second):
    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second)


def begin(records, second, change='retry', actor='A', rule='credit', kind='human', product=None):
    return start(records, rule, change, actor, kind, 'review', at(second), product=product)


def starting(change='retry', actor='A'):
    return ('--start', '--change', change, '--actor', actor, '--kind', 'human', '--activity', 'review')


class EffortTest(unittest.TestCase):
    def test_one_clock_per_worker_and_an_independent_elapsed_time(self):
        rows = [dict(WORK, actor='B'), dict(WORK, start='2026-01-01T00:00:30Z', end='2026-01-01T00:01:30Z'),
                WORK, dict(WORK, kind='automation', actor='ci'),
                dict(WORK, start='2026-01-01T00:01:30Z', end='2026-01-01T00:02:00Z', kind='wait')]
        result = measure(rows, 'credit')['changes']['retry']
        self.assertEqual(result['human'], dict(actor_seconds=150, elapsed_seconds=90, actors={'A': 90, 'B': 60}))
        self.assertEqual(result['wait']['actor_seconds'], 30)
        self.assertEqual(result['automation']['elapsed_seconds'], 60)
        self.assertIsNone(result['agent'])

    def test_other_rule_and_unobserved_work_do_not_fill_human_time(self):
        rows = [dict(WORK, kind='agent'), dict(WORK, actor='B', rule='refund'),
                dict(WORK, actor='C', change='restart')]
        result = measure(rows, 'credit')['changes']
        self.assertIsNone(result['retry']['human'])
        self.assertEqual(result['restart']['human']['actors'], {'C': 60})
        with self.assertRaises(ValueError):
            measure(rows, 'other')

    def test_contradictory_attribution_and_incomplete_intervals_are_rejected(self):
        for update in [dict(change='restart'), dict(rule='refund'), dict(kind='wait'),
                       dict(start=WORK['end']), dict(end='2026-01-01T09:01:00'), dict(end=None)]:
            with self.subTest(update), self.assertRaises(ValueError):
                measure([WORK, dict(WORK, **update)], 'credit')

    def test_repeated_and_overlapping_recordings_count_only_finished_time(self):
        rows = []
        begin(rows, 0)
        begin(rows, 30, actor='B')
        stop(rows, 'credit', 'A', None, at(60))
        stop(rows, 'credit', 'B', 'retry', at(90))
        begin(rows, 100, change='restart')
        stop(rows, 'credit', 'A', None, at(110))
        begin(rows, 120)
        stop(rows, 'credit', 'A', None, at(150))
        begin(rows, 200, actor='B')
        report = measure(rows, 'credit')
        self.assertEqual(report['changes']['retry']['human'],
                         dict(actor_seconds=150, elapsed_seconds=120, actors={'A': 90, 'B': 60}))
        self.assertEqual(report['changes']['restart']['human']['actor_seconds'], 10)
        self.assertEqual([(row['actor'], row['start']) for row in report['unfinished']], [('B', at(200).isoformat())])

    def test_only_unfinished_work_is_listed_without_a_duration(self):
        rows = []
        begin(rows, 0)
        report = measure(rows, 'credit')
        self.assertEqual(report['changes'], {})
        self.assertEqual(len(report['unfinished']), 1)

    def test_double_start_and_wrong_stop_are_refused(self):
        rows = []
        begin(rows, 10)
        for attempt in [lambda: begin(rows, 20), lambda: begin(rows, 20, change='restart', rule='refund'),
                        lambda: stop(rows, 'credit', 'B', None, at(20)),
                        lambda: stop(rows, 'refund', 'A', None, at(20)),
                        lambda: stop(rows, 'credit', 'A', 'restart', at(20))]:
            with self.assertRaises(ValueError):
                attempt()
        self.assertEqual(len(rows), 1)
        self.assertNotIn('end', rows[0])
        with self.assertRaises(ValueError):
            stop([], 'credit', 'A', None, at(20))

    def test_a_clock_that_moved_back_cannot_produce_an_interval(self):
        rows = []
        begin(rows, 10)
        with self.assertRaises(ValueError):
            stop(rows, 'credit', 'A', None, at(9))
        self.assertNotIn('end', rows[0])
        stop(rows, 'credit', 'A', None, at(12))
        self.assertEqual(measure(rows, 'credit')['changes']['retry']['human']['actor_seconds'], 2)
        closed = [dict(WORK, start=at(0).isoformat(), end=at(60).isoformat())]
        with self.assertRaises(ValueError):
            begin(closed, 30, change='restart')


class ProductTest(unittest.TestCase):
    before = dict(WORK, product='shop')
    after = dict(before, change='retry-v2', start=at(60).isoformat(), end=at(100).isoformat())
    side = dict(change='retry', evidence='run-1', scope=['lost'], detected=['double'])
    pair = dict(basis='동일한 규칙 검토', before=side, after=dict(side, change='retry-v2', evidence='run-2'))
    plan = dict(product='shop', rule='credit', adopted_at=at(60).isoformat(), pairs=[pair])

    def test_missing_or_other_product_never_yields_a_delta(self):
        untagged = [{key: value for key, value in row.items() if key != 'product'}
                    for row in (self.before, self.after)]
        for rows in ([untagged[0], self.after], [self.before, untagged[1]], untagged,
                     [self.before, dict(self.after, product='admin')], [dict(self.before, product='admin'), self.after]):
            with self.subTest(products=[row.get('product') for row in rows]):
                report = formal_effort.compare(rows, 'credit', self.plan)['pairs'][0]
                self.assertTrue(report['blocked'])
                self.assertEqual(set(report['delta'].values()), {None})
        report = formal_effort.compare([self.before, self.after], 'credit', self.plan)['pairs'][0]
        self.assertEqual(report['delta']['human'], {'actor_seconds': -20, 'elapsed_seconds': -20})

    def test_activity_drift_withholds_only_the_affected_kind(self):
        before = dict(self.before, activity='investigate')
        after = dict(self.after, activity='edit')
        rows = [before, after, dict(self.before, actor='B'), dict(self.after, actor='B')]
        pair = formal_effort.compare(rows, 'credit', self.plan)['pairs'][0]
        self.assertEqual(pair['activity_changes'], {'human': {'before_only': ['investigate'], 'after_only': ['edit']}})
        self.assertTrue(pair['blocked'])
        self.assertIsNone(pair['delta']['human'])
        self.assertEqual(pair['not_measured']['human'], '활동 불일치')
        self.assertEqual(pair['not_measured']['agent'], '완료 구간 없음: retry, retry-v2')
        self.assertEqual(pair['costs']['before']['human']['elapsed_seconds'], 60)

        # Splitting one activity into multiple intervals or assigning it to a new worker is not a change of scope.
        rows.extend([dict(self.before, kind='agent', actor='bot'),
                     dict(self.after, kind='agent', actor='worker', end=at(80).isoformat()),
                     dict(self.after, kind='agent', actor='worker', start=at(80).isoformat())])
        pair = formal_effort.compare(rows[::-1], 'credit', self.plan)['pairs'][0]
        self.assertEqual(pair['blocked'], [])
        self.assertIsNone(pair['delta']['human'])
        self.assertEqual(pair['delta']['agent'], {'actor_seconds': -20, 'elapsed_seconds': -20})

    def test_one_change_cannot_mix_product_identities(self):
        resumed = dict(self.before, start=at(200).isoformat(), end=at(210).isoformat())
        untagged = {key: value for key, value in resumed.items() if key != 'product'}
        for other in (dict(resumed, product='admin'), untagged, dict(resumed, product='')):
            for rows in ([self.before, other], [other, self.before]):
                with self.subTest(products=[row.get('product') for row in rows]), self.assertRaises(ValueError):
                    measure(rows, 'credit')
        separate = [self.before, dict(resumed, change='admin-retry', product='admin'),
                    dict(untagged, rule='refund', start=at(300).isoformat(), end=at(310).isoformat())]
        self.assertEqual(sorted(measure(separate, 'credit')['changes']), ['admin-retry', 'retry'])

    def test_a_declared_actor_without_a_finished_interval_withholds_only_that_kind(self):
        rows = [dict(self.before, actor='A'), dict(self.after, actor='A'),
                dict(self.before, kind='agent', actor='bot'), dict(self.after, kind='agent', actor='bot')]
        people = {'human': ['A', 'B'], 'agent': ['bot']}
        pair = dict(self.pair, before=dict(self.pair['before'], actors=people),
                    after=dict(self.pair['after'], actors={'human': ['A', 'B'], 'agent': ['bot']}))
        plan = dict(self.plan, pairs=[pair])
        report = formal_effort.compare(rows, 'credit', plan)
        self.assertEqual(report['pairs'][0]['blocked'], [])
        self.assertIsNone(report['pairs'][0]['delta']['human'])
        self.assertEqual(report['pairs'][0]['delta']['agent'], {'actor_seconds': -20, 'elapsed_seconds': -20})
        self.assertEqual(report['coverage']['missing_actors'], [
            {'change': change, 'side': side, 'kind': 'human', 'actor': 'B', 'reason': '기록 없음'}
            for change, side in (('retry', 'before'), ('retry-v2', 'after'))])
        self.assertIsNone(report['coverage']['kinds']['human']['total'])

        # An unfinished interval is its own reason, and a record of another kind does not stand in.
        rows.extend([dict(self.before, actor='B', kind='wait'),
                     {key: value for key, value in dict(self.after, actor='B').items() if key != 'end'}])
        report = formal_effort.compare(rows, 'credit', plan)
        self.assertEqual([(row['change'], row['reason']) for row in report['coverage']['missing_actors']],
                         [('retry', '기록 없음'), ('retry-v2', '미종료 구간')])
        for actors in ({}, {'human': []}, {'automation': ['ci']}, ['A']):
            with self.subTest(actors=actors), self.assertRaises(ValueError):
                formal_effort.compare(rows, 'credit', dict(plan, pairs=[
                    dict(pair, before=dict(pair['before'], actors=actors))]))

    def test_totals_cover_only_the_pairs_each_kind_was_measured_in(self):
        rows = [self.before, self.after,
                dict(self.before, change='timeout', actor='B'),
                dict(self.after, change='timeout-v2', actor='B', activity='edit')]
        declared = dict(self.pair, before=dict(self.pair['before'], actors={'human': ['A']}),
                        after=dict(self.pair['after'], actors={'human': ['A']}))
        other = dict(basis='시간 초과 검토', before=dict(self.side, change='timeout', evidence='run-3'),
                     after=dict(self.side, change='timeout-v2', evidence='run-4'))
        report = formal_effort.compare(rows, 'credit', dict(self.plan, pairs=[declared, other]))['coverage']
        human = report['kinds']['human']
        self.assertEqual(human['measured'], ['retry→retry-v2'])
        self.assertEqual(human['total']['before'], {'actor_seconds': 60, 'elapsed_seconds': 60})
        self.assertEqual(human['total']['delta'], {'actor_seconds': -20, 'elapsed_seconds': -20})
        self.assertEqual(human['not_measured'], {'timeout→timeout-v2': '활동 불일치'})
        self.assertEqual(human['recorded_actors_only'], [])
        # Without a declaration a measured delta says it covers recorded actors only.
        report = formal_effort.compare(rows[:2], 'credit', self.plan)['coverage']
        self.assertEqual(report['kinds']['human']['recorded_actors_only'], ['retry→retry-v2'])

    def test_one_evidence_cannot_support_both_sides(self):
        rows = [self.before, self.after,
                dict(self.before, change='timeout', start=at(10).isoformat(), end=at(20).isoformat(), actor='B'),
                dict(self.after, change='timeout-v2', actor='B')]
        same = dict(self.pair, after=dict(self.pair['after'], evidence='run-1'))
        second = dict(basis='시간 초과 검토', before=dict(self.side, change='timeout', evidence='run-2'),
                      after=dict(self.side, change='timeout-v2', evidence='run-3'))
        for pairs in ([same], [self.pair, second], [second, self.pair]):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                formal_effort.compare(rows, 'credit', dict(self.plan, pairs=pairs))
        shared = dict(second, before=dict(second['before'], evidence='run-1'))
        report = formal_effort.compare(rows, 'credit', dict(self.plan, pairs=[self.pair, shared]))
        self.assertEqual([pair['blocked'] for pair in report['pairs']], [[], []])


class RecordingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / 'cost' / 'intervals.json'

    def spawn(self, *args, rule='credit'):
        process = subprocess.Popen([sys.executable, '-B', str(SCRIPT), str(self.file), '--rule', rule, *args],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8')
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def cli(self, *args, rule='credit', code=0):
        process = self.spawn(*args, rule=rule)
        output, error = process.communicate(timeout=30)
        self.assertEqual(process.returncode, code, output + error)
        return json.loads(output) if code == 0 else error

    def test_adoption_compares_same_scope_and_only_observed_time(self):
        self.file.parent.mkdir()
        previous = dict(WORK, product='shop')
        current = dict(previous, change='retry-v2', start=at(60).isoformat(), end=at(100).isoformat())
        rows = [previous, dict(previous, actor='B'), current, dict(current, actor='bot', kind='agent')]
        self.file.write_text(json.dumps(rows), encoding='utf-8')
        side = dict(change='retry', evidence='run-1', scope=['lost', 'duplicate'], detected=['double'])
        pair = dict(basis='동일한 응답 유실 규칙 검토', before=side,
                    after=dict(side, change='retry-v2', scope=['duplicate', 'lost'], evidence='run-2'))
        plan = dict(product='shop', rule='credit', adopted_at=at(60).isoformat(), pairs=[pair])
        path = self.file.with_name('pairs.json')
        path.write_text(json.dumps(plan), encoding='utf-8')
        result = self.cli('--compare', path)['pairs'][0]
        self.assertEqual(result['delta']['human'], {'actor_seconds': -80, 'elapsed_seconds': -20})
        self.assertIsNone(result['delta']['agent'])
        self.assertEqual(result['not_measured']['agent'], '완료 구간 없음: retry')
        self.assertNotIn('human', result['not_measured'])
        self.assertEqual(result['costs']['after']['agent']['actor_seconds'], 40)
        for changes in (dict(scope=['lost']), dict(detected=[]), dict(detected=['other']), dict(change='not-recorded')):
            with self.subTest(changes=changes):
                altered = dict(pair, after=dict(pair['after'], **changes))
                report = formal_effort.compare(rows, 'credit', dict(plan, pairs=[altered]))['pairs'][0]
                self.assertTrue(report['blocked'])
                self.assertIsNone(report['delta']['human'])

        begin(rows, 101, change='retry-v2', product='shop')
        self.file.write_text(json.dumps(rows), encoding='utf-8')
        proc = self.spawn('--compare', path)
        output, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1, err)
        self.assertIsNone(json.loads(output)['pairs'][0]['delta']['human'])
        for changes in (dict(rule='other'), dict(adopted_at=at(59).isoformat()),
                        dict(adopted_at=at(61).isoformat()), dict(pairs=[pair, pair])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                formal_effort.compare(rows, 'credit', dict(plan, **changes))

    def test_recording_persists_across_invocations_and_reading_changes_nothing(self):
        self.cli(*starting())
        before = self.file.read_bytes()
        self.assertEqual([row['actor'] for row in self.cli('--status')['unfinished']], ['A'])
        self.assertEqual(self.cli('--status', rule='refund')['unfinished'], [])
        self.assertEqual(self.cli()['changes'], {})
        self.cli(*starting('restart'), code=2)
        self.cli('--stop', '--actor', 'B', code=2)
        self.cli('--stop', '--actor', 'A', '--change', 'restart', code=2)
        self.cli('--stop', '--actor', 'A', '--kind', 'human', code=2)
        self.cli('--actor', 'A', code=2)
        self.assertEqual(self.file.read_bytes(), before)

        self.cli('--stop', '--actor', 'A')
        report = self.cli()
        self.assertEqual(report['unfinished'], [])
        self.assertGreater(report['changes']['retry']['human']['actor_seconds'], 0)

    def test_records_kept_in_separate_files_are_read_as_one_without_double_counting(self):
        self.file.parent.mkdir()
        before = dict(WORK, product='shop')
        after = dict(before, change='retry-v2', start=at(60).isoformat(), end=at(100).isoformat())
        other = self.file.with_name('later.json')
        self.file.write_text(json.dumps([before]), encoding='utf-8')
        other.write_text(json.dumps([after, before]), encoding='utf-8')
        side = dict(change='retry', evidence='run-1', scope=['lost'], detected=['double'])
        plan = self.file.with_name('pairs.json')
        plan.write_text(json.dumps(dict(product='shop', rule='credit', adopted_at=at(60).isoformat(), pairs=[
            dict(basis='같은 규칙', before=side, after=dict(side, change='retry-v2', evidence='run-2'))])),
            encoding='utf-8')

        def cli(*args):
            return subprocess.run([sys.executable, '-B', str(SCRIPT), str(self.file), str(other), '--rule', 'credit',
                                   *args], capture_output=True, encoding='utf-8', timeout=30)

        done = cli('--compare', str(plan))
        self.assertEqual(done.returncode, 0, done.stderr)
        pair = json.loads(done.stdout)['pairs'][0]
        self.assertEqual(pair['costs']['before']['human']['actor_seconds'], 60)
        self.assertEqual(pair['delta']['human']['actor_seconds'], -20)
        kept = self.file.read_bytes(), other.read_bytes()
        self.assertEqual(cli(*starting()).returncode, 2)
        self.assertEqual((self.file.read_bytes(), other.read_bytes()), kept)

    def test_recorded_product_binds_the_comparison(self):
        def record(change, *product):
            self.cli(*starting(change), *product)
            self.cli('--stop', '--actor', 'A')

        record('old', '--product', 'shop')
        adopted = datetime.now(timezone.utc).isoformat()
        record('new', '--product', 'shop')
        record('untagged')
        before = self.file.read_bytes()
        self.cli(*starting('old'), code=2)
        self.cli(*starting('old'), '--product', 'admin', code=2)
        self.cli(*starting('untagged'), '--product', 'shop', code=2)
        self.cli('--stop', '--actor', 'A', '--product', 'shop', code=2)
        self.assertEqual(self.file.read_bytes(), before)

        def compare(after, code):
            side = dict(change='old', evidence='run-1', scope=['lost'], detected=['double'])
            plan = dict(product='shop', rule='credit', adopted_at=adopted, pairs=[
                dict(basis='같은 규칙', before=side, after=dict(side, change=after, evidence='run-2'))])
            path = self.file.with_name('pairs.json')
            path.write_text(json.dumps(plan), encoding='utf-8')
            process = self.spawn('--compare', path)
            output, error = process.communicate(timeout=30)
            self.assertEqual(process.returncode, code, output + error)
            return json.loads(output)['pairs'][0]

        self.assertIsNotNone(compare('new', 0)['delta']['human'])
        self.assertIsNone(compare('untagged', 1)['delta']['human'])

    def run_command(self, *options, script='', code=0, command=None):
        command = command or (sys.executable, '-B', '-c', script)
        process = self.spawn('--run', '--change', 'retry', '--actor', 'ci', '--activity', 'verify', *options,
                             '--', *command)
        output, error = process.communicate(timeout=30)
        self.assertEqual(process.returncode, code, output + error)
        return output, error

    def test_a_timed_command_records_only_automation_and_the_named_waiter(self):
        # The command's own options and output are not the recorder's.
        output, _ = self.run_command('--waiter', 'A', '--product', 'shop', code=3, command=(
            sys.executable, '-B', '-c', 'import sys; print(sys.argv[1:]); sys.exit(3)', '--rule', '--', 'x'))
        self.assertEqual(output.strip(), "['--rule', '--', 'x']")
        rows = json.loads(self.file.read_bytes())
        self.assertEqual([(row['actor'], row['kind'], row['product']) for row in rows],
                         [('ci', 'automation', 'shop'), ('A', 'wait', 'shop')])
        self.assertEqual(rows[0]['end'], rows[1]['end'])
        change = self.cli()['changes']['retry']
        self.assertEqual((change['human'], change['agent']), (None, None))
        self.assertGreater(change['automation']['elapsed_seconds'], 0)
        self.assertGreater(change['wait']['elapsed_seconds'], 0)

    def test_a_command_is_not_run_or_recorded_over_open_work(self):
        self.cli(*starting())
        before = self.file.read_bytes()
        marker = self.file.with_name('ran')
        script = f'open({str(marker)!r}, "w").close()'
        # The waiter is still recorded as working, and one actor cannot both run and wait.
        self.run_command('--waiter', 'A', script=script, code=2)
        self.run_command('--waiter', 'ci', script=script, code=2)
        self.run_command('--kind', 'human', script=script, code=2)
        self.run_command(command=('no-such-program-for-effort',), code=2)
        # Found on disk but not launchable: the entries opened for it are withdrawn.
        broken = self.file.with_name('broken.exe')
        broken.write_bytes(b'not a program')
        broken.chmod(0o755)
        self.run_command(command=(str(broken),), code=2)
        self.cli('--status', '--', 'x', code=2)
        self.assertFalse(marker.exists())
        self.assertEqual(json.loads(self.file.read_bytes()), json.loads(before))

    def test_a_run_does_not_close_an_interval_it_did_not_open(self):
        stop_and_restart = ('import subprocess, sys\n'
                            f'base = [sys.executable, "-B", {str(SCRIPT)!r}, {str(self.file)!r}, "--rule", "credit"]\n'
                            'subprocess.run([*base, "--stop", "--actor", "ci"], check=True, capture_output=True)\n'
                            f'subprocess.run([*base, *{list(starting(actor="ci"))!r}], check=True, capture_output=True)\n')
        _, error = self.run_command(script=stop_and_restart, code=2)
        self.assertIn('바뀌어', error)
        self.assertEqual([row['actor'] for row in self.cli('--status')['unfinished']], ['ci'])

    def side(self, change, **values):
        side = dict(change=change, evidence=f'run-{change}', scope=['lost'], detected=['double'], **values)
        path = self.file.with_name(f'{change}.side')
        path.write_text(json.dumps(side), encoding='utf-8')
        return side, path

    def test_archived_changes_stay_comparable_and_are_never_rewritten(self):
        self.file.parent.mkdir()
        before = dict(WORK, product='shop')
        after = dict(before, change='retry-v2', start=at(60).isoformat(), end=at(100).isoformat())
        live = self.file
        live.write_text(json.dumps([before, after]), encoding='utf-8')
        store = live.with_name('history')
        self.assertEqual(self.cli('--status', '--archive', store)['unarchived'], ['retry', 'retry-v2'])
        sides, paths = {}, {}
        for change in ('retry', 'retry-v2'):
            sides[change], paths[change] = self.side(change, actors={'human': ['A']})
            first = self.cli('--archive', store, '--side', paths[change])
            again = self.cli('--archive', store, '--side', paths[change])
            self.assertEqual((first['added'], again['added'], again['sha256']), (True, False, first['sha256']))
        self.assertEqual(self.cli('--status', '--archive', store)['unarchived'], [])

        plan = live.with_name('pairs.plan')
        pair = dict(basis='같은 규칙', before=sides['retry'], after=sides['retry-v2'])
        data = dict(product='shop', rule='credit', adopted_at=at(60).isoformat(), pairs=[pair])
        plan.write_text(json.dumps(data), encoding='utf-8')
        # The archive alone is enough once the working file is gone.
        live.unlink()
        self.file = store
        report = self.cli('--compare', plan)['pairs'][0]
        self.assertEqual(report['delta']['human']['actor_seconds'], -20)
        self.assertEqual(sorted(report['archived']), ['after', 'before'])
        # A scope chosen later cannot replace the one stated when the change was archived.
        pair['before'] = dict(sides['retry'], scope=['lost', 'duplicate'])
        pair['after'] = dict(sides['retry-v2'], scope=['lost', 'duplicate'])
        plan.write_text(json.dumps(data), encoding='utf-8')
        self.assertIn('비교 계획이 다릅니다', self.cli('--compare', plan, code=2))

        self.file = live
        entries = sorted(store.glob('*.json'))
        kept = [path.read_bytes() for path in entries]
        live.write_text(json.dumps([before, dict(before, start=at(200).isoformat(), end=at(210).isoformat())]),
                        encoding='utf-8')
        self.assertIn('덮어쓰지 않습니다', self.cli('--archive', store, '--side', paths['retry'], code=2))
        process = self.spawn('--status', '--archive', store)
        output, error = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 1, error)
        self.assertEqual(json.loads(output)['changed_after_archive'], ['retry'])
        self.assertEqual([path.read_bytes() for path in entries], kept)

        entries[0].write_bytes(kept[0].replace(b'"lost"', b'"other"'))
        self.file = store
        self.assertIn('보관한 기록이 바뀌었습니다', self.cli(code=2))

    def test_only_a_completed_change_of_a_named_product_is_archived(self):
        self.file.parent.mkdir()
        tagged = dict(WORK, product='shop')
        running = {key: value for key, value in dict(tagged, actor='B').items() if key != 'end'}
        store = self.file.with_name('history')
        _, path = self.side('retry')
        _, absent = self.side('timeout')
        for rows, side, message in (([tagged, running], path, '미종료'), ([WORK], path, '제품 식별'),
                                    ([tagged], absent, '보관할 작업 기록이 없습니다')):
            with self.subTest(message=message):
                self.file.write_text(json.dumps(rows), encoding='utf-8')
                self.assertIn(message, self.cli('--archive', store, '--side', side, code=2))
                self.assertFalse(store.exists())
        self.cli('--archive', store, code=2)
        self.cli('--side', path, code=2)

    def test_invalid_files_are_never_rewritten(self):
        self.file.parent.mkdir()
        for content in ['', '[{"rule":"credit"', '{}', json.dumps([dict(WORK, extra='x')])]:
            with self.subTest(content):
                self.file.write_text(content, encoding='utf-8')
                self.cli(*starting(actor='B'), code=2)
                self.cli('--stop', '--actor', 'A', code=2)
                self.assertEqual(self.file.read_text(encoding='utf-8'), content)

    def test_stopping_a_missing_file_creates_nothing(self):
        self.cli('--stop', '--actor', 'A', code=2)
        self.assertFalse(self.file.parent.exists())

    def test_interrupted_write_keeps_the_previous_records(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps([WORK]), encoding='utf-8')
        before = self.file.read_bytes()
        unrelated = self.file.with_suffix('.json.tmp')
        unrelated.write_bytes(b'unpublished report')

        def interrupted(records, handle, **options):
            handle.write('[')
            raise KeyboardInterrupt

        edit = lambda records, now: start(records, 'credit', 'retry', 'B', 'human', 'review', now)
        with mock.patch.object(formal_effort.json, 'dump', interrupted), self.assertRaises(KeyboardInterrupt):
            formal_effort.update(self.file, edit)
        self.assertEqual(self.file.read_bytes(), before)
        formal_effort.update(self.file, edit)
        self.assertEqual([row['actor'] for row in json.loads(self.file.read_bytes())], ['A', 'B'])
        self.assertEqual(unrelated.read_bytes(), b'unpublished report')

    def test_a_concurrent_writer_waits_and_keeps_the_other_entry(self):
        self.file.parent.mkdir()
        with formal_effort.exclusive(self.file.resolve()):
            process = self.spawn(*starting(actor='B'))
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=1)
            self.file.write_text(json.dumps([WORK]), encoding='utf-8')
        _, error = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 0, error)
        self.assertEqual([row['actor'] for row in json.loads(self.file.read_bytes())], ['A', 'B'])

    def test_simultaneous_starts_keep_every_actor_and_one_per_actor(self):
        processes = [self.spawn(*starting(actor=actor)) for actor in ('A', 'B', 'C', 'D', 'D', 'D')]
        for process in processes:
            process.communicate(timeout=30)
        self.assertEqual(sorted(process.returncode for process in processes), [0, 0, 0, 0, 2, 2])
        self.assertEqual(sorted(row['actor'] for row in json.loads(self.file.read_bytes())), ['A', 'B', 'C', 'D'])


if __name__ == '__main__':
    unittest.main()
