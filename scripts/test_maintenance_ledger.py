# /// script
# requires-python = ">=3.11"
# ///
"""Check that bounded maintenance history forgets old measurements, never open defects, deferrals or confirmed coverage."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
import ledger
from evidence import digest
from ledger import archive, history, select_candidate, update_candidate, update_notes
from portfolio import analyze


SCOPE = 'checkout'
START = datetime(2027, 1, 1, tzinfo=timezone.utc)
COVERED = [dict(scenario='pay:01', layer='unit', status='direct', tests=['unit::pay'])]
DEFECT = dict(id='D-1', test='unit::refund', status='open', repro='refund --seed 7')
HELD = dict(id='browser', kind='cost', fingerprint='chromium-v1', status='defer', reason='shared fixture')


def record(number, **changes):
    return dict(id=f'run-{number:03}', environment='linux', started=(START + timedelta(days=number)).isoformat(),
                elapsed_ms=9, command_ms=4, candidates=[], coverage=[], observations=[], defects=[],
                measurements=[]) | changes


def seen(test, status, mode='suite', tree='t1'):
    return dict(test=test, mode=mode, status=status, tree=tree)


def by_id(rows, *fields):
    return {row['id']: {field: row[field] for field in fields} for row in rows}


class HistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name).resolve()
        self.folder = self.store / 'history' / digest(SCOPE)
        self.index = self.store / 'history' / (digest(SCOPE) + '.json')

    def close(self, number, complete=False, **changes):
        data = record(number, **changes)
        archive(self.store, dict(id=data['id'], plan=dict(scope=SCOPE), complete=complete, summary=data))

    def read(self, current='now'):
        return history(self.store, SCOPE, current)

    def source(self, number):
        return self.folder / f'run-{number:03}.json'

    def write_v1(self, number, complete, **changes):
        summary = record(number, **changes)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.source(number).write_text(json.dumps(dict(
            version=1, id=summary['id'], scope=SCOPE, complete=complete, summary=summary, digest=digest(summary))),
            encoding='utf-8')

    def test_only_prior_bounded_savings_and_a_single_documented_charge_can_be_attributed(self):
        state = record(3)
        saved = dict(start=START.isoformat(), end=state['started'], saved_ms=-3, evidence='CI billing export',
                     changes=['run-001/fast'])
        cost = dict(amount_micros=1200, currency='USD', evidence='agent bill #1')
        for change in [dict(end=START.isoformat()), dict(start='2027-01-01'),
                       dict(end=record(4)['started']), dict(saved_ms=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                update_notes(state, dict(realized=saved | change))
        for change in [dict(currency='usd'), dict(amount_micros=-1), dict(amount_micros=True), dict(evidence='')]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                update_notes(state, dict(realized=saved, agent_cost=cost | change))
            self.assertNotIn('realized', state)
        undated = {key: saved[key] for key in ('saved_ms', 'evidence')}
        for note in (undated | dict(deployed=START.isoformat()), undated | dict(changes=['fast']), saved | dict(changes=[]),
                     {k: v for k, v in saved.items() if k != 'changes'},
                     saved | dict(deployed=state['started']), saved | dict(deployed='2027-01-01')):
            with self.subTest(note=note), self.assertRaises(ValueError):
                update_notes(record(3), dict(realized=note))
        for bad in ('fast', '/fast', 'one/', 'one/two/three'):
            with self.subTest(bad), self.assertRaises(ValueError):
                update_notes(record(3), dict(realized=saved | dict(changes=[bad])))
        update_notes(record(3), dict(realized=saved | dict(deployed=START.isoformat(), changes=['run-001/fast'])))
        update_notes(state, dict(realized=saved, agent_cost=cost))
        self.assertEqual(state['realized']['saved_ms'], -3)
        self.assertEqual(state['agent_cost']['currency'], 'USD')
        for note in (dict(realized=saved), dict(agent_cost=cost)):
            with self.assertRaises(ValueError):
                update_notes(state, note)

    def test_exercises_and_legacy_records_cannot_supersede_operating_obligations(self):
        self.close(0, True, operations=dict(purpose='operation'), candidates=[HELD], defects=[DEFECT],
                   attestations={'floor': 'checkout'})
        for number in range(1, ledger.RECENT + 4):
            self.close(number, True, operations=dict(purpose='exercise' if number % 2 else None),
                       candidates=[dict(HELD, status='done')], defects=[dict(DEFECT, status='fixed')])
        for version in ('retained', 'upgraded'):
            if version == 'upgraded':
                self.downgrade_index()
            operational = ledger.cohort(self.read(), dict(purpose='operation'))
            self.assertEqual(operational[0]['attestations'], {'floor': 'checkout'})
            result = analyze(record(200), operational)
            self.assertEqual(result['unresolved'], ['D-1'])
            self.assertEqual(result['deferred'], ['browser'])

    def test_old_obligations_survive_later_unfinished_runs_elsewhere_without_rereading_them(self):
        replay = dict(DEFECT, replay='sha256-of-input')
        self.close(0, complete=True, coverage=COVERED, attestations={'floor': {'tests': ['unit::pay']}})
        self.close(1, defects=[replay], candidates=[HELD], observations=[seen('unit::refund', 'failed')])
        for number in range(2, ledger.RECENT + 12):
            self.close(number, environment='windows', coverage=[dict(COVERED[0], status='unknown')],
                       observations=[seen('unit::pay', 'passed')])

        with mock.patch.object(ledger, 'read', wraps=ledger.read) as reads:
            records = self.read()
        self.assertEqual([call.args[0] for call in reads.call_args_list], [self.index])
        self.assertLessEqual(len(records), ledger.RECENT + 3)

        confirmed = [row for row in records if row['environment'] == 'linux' and row['complete']][-1]
        self.assertEqual((confirmed['id'], confirmed['coverage'], confirmed['attestations']),
                         ('run-000', COVERED, {'floor': {'tests': ['unit::pay']}}))
        self.assertIn(replay, [row for item in records for row in item['defects']])
        analysis = analyze(record(500), records)
        self.assertEqual(analysis['unresolved'], ['D-1'])
        self.assertEqual(by_id(analysis['deferrals'], 'since', 'reason'),
                         {'browser': dict(since='run-001', reason='shared fixture')})
        self.assertEqual([(row['test'], row['previous']['run']) for row in analysis['tests']],
                         [('unit::refund', 'run-001')])

    def test_bounded_records_leave_the_same_open_work_as_the_full_history(self):
        environments = ['linux', 'windows']
        for seed in range(3):
            with self.subTest(seed=seed), mock.patch.object(ledger, 'RECENT', 3), \
                    tempfile.TemporaryDirectory() as folder:
                pick, store, full = random.Random(seed), Path(folder).resolve(), []
                for number in range(25):
                    complete = pick.random() < .3
                    data = record(
                        number, environment=pick.choice(environments), coverage=COVERED,
                        observations=[seen(pick.choice('abc'), pick.choice(['passed', 'failed', 'skipped']),
                                           pick.choice(['first', 'retry', 'suite']), pick.choice(['t1', 't2']))
                                      for _ in range(pick.randrange(5))],
                        candidates=[dict(id=name, kind='cost', fingerprint=pick.choice(['v1', 'v2']),
                                         status=pick.choice(['open', 'defer', 'defer', 'done']), reason=f'{name}{number}')
                                    for name in ('x', 'y') if pick.random() < .5],
                        defects=[dict(id=name, test=f'unit::{name}', repro=pick.choice(['s1', 's2']),
                                      status=pick.choice(['open', 'fixed', 'reopened']))
                                 for name in ('p', 'q') if pick.random() < .4])
                    if complete:
                        data['attestations'] = {'floor': number}
                    archive(store, dict(id=data['id'], plan=dict(scope=SCOPE), complete=complete, summary=data))
                    full.append(dict(data, complete=complete))
                    bounded = history(store, SCOPE, 'now')
                    current = record(500, environment=pick.choice(environments))
                    expected, actual = analyze(current, full), analyze(current, bounded)
                    for group, fields in (('deferrals', ('kind', 'fingerprint', 'reason', 'since')),
                                          ('defects', ('status', 'repro', 'events', 'updated', 'since', 'reopened'))):
                        self.assertEqual(by_id(actual[group], *fields), by_id(expected[group], *fields), (number, group))
                    self.assertEqual({row['test']: row['previous'] for row in actual['tests']},
                                     {row['test']: row['previous'] for row in expected['tests']}, number)
                    latest = [{row['environment']: (row['id'], row['attestations']) for row in rows if row['complete']}
                              for rows in (bounded, full)]
                    self.assertEqual(*latest, number)

    def test_repeated_deferral_keeps_its_count_in_one_row(self):
        for number in range(5):
            self.close(number, candidates=[dict(HELD, reason=f'attempt {number}')])
        rows = [row for item in self.read() for row in item['candidates']]
        self.assertEqual(sum(1 + row.get('repeats', 0) for row in rows), 5)
        self.assertEqual(len(rows), 2)

    def test_interrupted_or_damaged_index_recovers_from_the_archives(self):
        self.close(1, defects=[DEFECT])
        before = self.index.read_bytes()
        self.close(2, candidates=[HELD])
        expected = self.read()
        self.assertEqual([row['id'] for row in expected], ['run-001', 'run-002'])
        edited = self.index.read_text(encoding='utf-8').replace('refund --seed 7', 'refund --seed 8')
        for name, content in [('crash before the index was written', before), ('truncated', before[:40]),
                              ('edited', edited.encode()), ('missing', None)]:
            with self.subTest(name):
                self.index.unlink()
                if content is not None:
                    self.index.write_bytes(content)
                self.assertEqual(self.read(), expected)

    def test_closing_again_replaces_the_run_even_after_a_crash_between_both_files(self):
        self.close(1, defects=[DEFECT])
        self.close(2, candidates=[HELD])
        self.assertEqual([row['id'] for row in self.read('run-002')], ['run-001'])
        real = ledger.write

        def crash(path, value):
            real(path, value)
            if path == self.source(2):
                raise KeyboardInterrupt

        with mock.patch.object(ledger, 'write', crash), self.assertRaises(KeyboardInterrupt):
            self.close(2, candidates=[dict(HELD, reason='database busy')])
        records = self.read()
        self.assertEqual([row['id'] for row in records], ['run-001', 'run-002'])
        self.assertEqual(records[-1]['candidates'][0]['reason'], 'database busy')

    def downgrade_index(self):
        """Replace the index by the one that the previous version would have written."""
        index = json.loads(self.index.read_text(encoding='utf-8'))
        del index['digest']
        index.update(version=2, runs={name: row['seal'] for name, row in index['runs'].items()})
        self.index.write_text(json.dumps(dict(index, digest=digest(index))), encoding='utf-8')

    def test_an_older_index_gains_headers_without_forgetting_a_lost_archive(self):
        operations = dict(purpose='exercise', changes=[dict(decision='keep'), dict(decision='revert')])
        self.close(1, defects=[DEFECT])
        self.close(2, True, operations=operations)
        self.close(3)
        expected = self.read()
        self.source(1).unlink()
        self.downgrade_index()
        self.assertEqual(self.read(), expected)
        index = json.loads(self.index.read_text(encoding='utf-8'))
        self.assertEqual(index['version'], ledger.INDEX)
        self.assertEqual((index['runs']['run-001']['started'], index['runs']['run-001']['purpose']), (record(1)['started'], None))
        row = index['runs']['run-002']
        self.assertEqual((row['purpose'], row['decisions'], row['complete']), ('exercise', dict(keep=1, revert=1), True))
        with mock.patch.object(ledger, 'read', wraps=ledger.read) as reads:
            self.read()
        self.assertEqual([call.args[0] for call in reads.call_args_list], [self.index])

    def test_an_altered_archive_is_rejected_while_an_older_index_is_upgraded(self):
        self.close(1, defects=[DEFECT])
        self.close(2)
        self.downgrade_index()
        before = self.index.read_bytes()
        item = json.loads(self.source(1).read_text(encoding='utf-8'))
        del item['digest']
        item['summary']['defects'] = []
        self.source(1).write_text(json.dumps(dict(item, digest=digest(item))), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'run-001'):
            self.read()
        self.assertEqual(self.index.read_bytes(), before)

    def test_version_3_archives_keep_their_observations_and_open_journals_stay_strict(self):
        with mock.patch.object(ledger, 'VERSION', 3):
            self.close(1, observations=[seen('unit::pay', 'failed')])
        self.assertEqual([row['status'] for row in self.read()[0]['observations']], ['failed'])
        journal = self.store / 'run-004.json'
        for version in (3, 5):
            journal.write_text(json.dumps(dict(version=version, id='run-004')), encoding='utf-8')
            with self.assertRaises(ValueError):
                ledger.load(journal)

    def test_the_scope_of_a_run_comes_from_its_archive_or_its_open_journal(self):
        self.close(1)
        self.assertEqual(ledger.run_scope(self.store, 'run-001'), SCOPE)
        open_run = dict(version=ledger.VERSION, id='run-002', plan=dict(scope='search'))
        (self.store / 'run-002.json').write_text(json.dumps(open_run), encoding='utf-8')
        self.assertEqual(ledger.run_scope(self.store, 'run-002'), 'search')
        # A damaged archive must not hide the scope whose inspection reports it.
        self.source(1).write_text('{', encoding='utf-8')
        (self.store / 'run-001.json').write_text(json.dumps(open_run | dict(id='run-001', plan=dict(scope=SCOPE))), encoding='utf-8')
        self.assertEqual(ledger.run_scope(self.store, 'run-001'), SCOPE)
        with self.assertRaises(FileNotFoundError):
            ledger.run_scope(self.store, 'run-003')

    def test_restored_older_archive_takes_its_place_before_later_results(self):
        self.close(1, candidates=[HELD])
        older = self.source(1).read_bytes()
        self.source(1).unlink()
        self.index.unlink()
        self.close(2, candidates=[dict(HELD, status='done')])
        self.source(1).write_bytes(older)
        records = self.read()
        self.assertEqual([row['id'] for row in records], ['run-001', 'run-002'])
        self.assertFalse(analyze(record(500), records)['deferrals'])

    def test_unlisted_archive_with_an_altered_verdict_is_rejected(self):
        self.close(1)
        self.index.unlink()
        data = json.loads(self.source(1).read_text(encoding='utf-8'))
        for changes in (dict(complete=True), dict(scope='other'), dict(version=999)):
            with self.subTest(changes):
                self.source(1).write_text(json.dumps(data | changes), encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.read()

    def test_version_1_archives_keep_open_work_but_attest_nothing(self):
        self.write_v1(1, True, coverage=COVERED, attestations={'floor': {'tests': ['unit::pay']}}, defects=[DEFECT])
        self.write_v1(2, False, candidates=[HELD])
        originals = [self.source(number).read_bytes() for number in (1, 2)]
        records = self.read()
        self.assertEqual([(row['complete'], row['attestations']) for row in records], [(True, {}), (False, {})])
        analysis = analyze(record(500), records)
        self.assertEqual((analysis['unresolved'], analysis['deferred']), (['D-1'], ['browser']))
        self.close(3, complete=True, attestations={'floor': 1})
        self.assertEqual([self.source(number).read_bytes() for number in (1, 2)], originals)
        self.assertEqual(self.read()[-1]['attestations'], {'floor': 1})


FILES = {'tests/pay.py': 'a1', 'src/pay.py': 'b1', 'docs/readme.md': 'c1'}
CHANGE = dict(id='night-1', goal='simplify', files=['tests/pay.py'], change='drop the copied case',
              reductions={'unit::copy': dict(to='unit::pay', reason='same input')})


class CandidateTest(unittest.TestCase):
    @staticmethod
    def state(**changes):
        return dict(machine=['linux', 8], candidates=[], changes=[], defects=[],
                    plan=dict(conditions='fixed cart', suites={'unit': dict(command=['pytest', 'unit']),
                                                               'e2e': dict(command=['playwright'])}),
                    analysis=dict(deferrals=[], defects=[])) | changes

    def deferred(self, change=CHANGE, **changes):
        """A state of the next run, in which an earlier run deferred this change."""
        earlier = self.state(**changes)
        update_candidate(earlier, select_candidate(earlier, change, FILES), 'defer', 'shared fixture')
        return self.state(analysis=dict(deferrals=[earlier['candidates'][-1]], defects=[]))

    def test_renamed_attempt_is_blocked_until_a_relevant_input_changes(self):
        renamed = dict(CHANGE, id='night-2', change='remove the duplicate')
        state = self.deferred()
        with self.assertRaisesRegex(ValueError, 'night-1'):
            select_candidate(state, renamed, FILES)
        with self.assertRaisesRegex(ValueError, 'night-1'):
            select_candidate(state, renamed, FILES | {'docs/readme.md': 'c2', 'src/new.py': 'd1'})
        for change in (renamed, dict(CHANGE, candidate='night-1', id='night-2')):
            picked = select_candidate(state, change, FILES | {'tests/pay.py': 'a2'})
            self.assertEqual(picked['id'], change.get('candidate', 'night-2'))
        other = dict(renamed, reductions={'unit::limit': CHANGE['reductions']['unit::copy']})
        self.assertEqual(select_candidate(state, other, FILES)['status'], 'open')

    def test_only_the_selected_suites_are_conditions_of_a_deferral(self):
        change = dict(CHANGE, suites=['unit'])
        state = self.deferred(change)
        state['plan']['suites']['e2e'] = dict(command=['playwright', '--workers=1'])
        with self.assertRaises(ValueError):
            select_candidate(state, dict(change, id='night-2'), FILES)
        state['plan']['suites']['unit'] = dict(command=['pytest', 'unit', '-n2'])
        self.assertEqual(select_candidate(state, dict(change, id='night-2'), FILES)['id'], 'night-2')

    def test_new_evidence_reopens_the_recorded_candidate_not_a_copy_of_it(self):
        manual = dict(HELD, id='night-1', fingerprint='fixture-v1', status='open', frequency=3)
        state = self.deferred(candidates=[manual])
        for change in (CHANGE, dict(CHANGE, id='night-2')):
            with self.subTest(change['id']), self.assertRaises(ValueError):
                select_candidate(state, change, FILES)
        state['candidates'] = [dict(manual, id='night-2', fingerprint='fixture-v2')]
        with self.assertRaisesRegex(ValueError, 'night-1'):
            select_candidate(state, dict(CHANGE, id='night-2'), FILES)
        state['candidates'] = [dict(manual, fingerprint='fixture-v2')]
        picked = select_candidate(state, dict(CHANGE, id='night-2', candidate='night-1'), FILES)
        self.assertEqual((picked['fingerprint'], picked['frequency']), ('fixture-v2', 3))

    def test_version_1_deferral_needs_evidence_instead_of_expiring_on_upgrade(self):
        old = dict(HELD, id='night-1', fingerprint='auto:' + digest(['whole tree']))
        state = self.state(analysis=dict(deferrals=[old], defects=[]))
        with self.assertRaises(ValueError):
            select_candidate(state, CHANGE, FILES)

    def test_repair_is_confirmed_only_for_the_recorded_counterexample_and_keeps_its_input(self):
        change = dict(decision='keep', change=dict(goal='repair'), candidate=dict(id='fix'),
                      result=dict(before={'unit::refund': 'failed'}, after={'unit::refund': 'passed'}))
        state = self.state(changes=[change], defects=[dict(DEFECT, replay='sha256-of-input')],
                           analysis=dict(deferrals=[], defects=[dict(DEFECT, replay='sha256-of-input')]))
        with self.assertRaises(ValueError):
            update_notes(state, dict(defects=[dict(DEFECT, status='verified_in_trial', repro='refund --seed 8')]))
        self.assertEqual(state['defects'][0]['status'], 'open')
        update_notes(state, dict(defects=[dict(DEFECT, status='verified_in_trial')]))
        self.assertEqual(state['defects'], [dict(DEFECT, status='verified_in_trial', replay='sha256-of-input')])


if __name__ == '__main__':
    unittest.main()
