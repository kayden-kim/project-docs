# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check that the operational report never calls unknown zero, never offers needed evidence, and never writes."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from evidence import checksum, digest, write
from ledger import RECENT, VERSION, archive
from operations import REPORTS, STORE, inspect_runs, metrics
from operations_view import lines


SCOPE = 'checkout'
START = datetime(2027, 1, 1, tzinfo=timezone.utc)
DEFECT = dict(id='D-1', test='unit::refund', status='open', repro='refund --seed 7')
HELD = dict(id='browser', kind='cost', fingerprint='chromium-v1', status='defer', reason='shared fixture')


def change(name, decision, **fields):
    return dict(change=dict(id=name, **fields), candidate=dict(id=name), decision=decision, runs=[])


def spent(name, decision, goal, number, begin, end, command=0):
    """A change of run `number` that took from `begin` to `end`, in milliseconds after the run started."""
    started, decided = ((START + timedelta(days=number, milliseconds=at)).isoformat() for at in (begin, end))
    return change(name, decision, goal=goal) | dict(started=started, decided=decided,
                                                    runs=[[dict(sequence=1, path='raw/unit-1', files={}, elapsed_ms=command)]])


def incident(name, outcome):
    return dict(id=name, outcome=outcome, evidence=f'ticket {name}')


def saving(saved, first, last, evidence='CI log', changes=('run-001/a',)):
    """Savings measured from the close of a run on day `first` until day `last`. Run N starts on day N for 900 ms."""
    start, end = START + timedelta(days=first, milliseconds=900), START + timedelta(days=last)
    return dict(saved_ms=saved, evidence=evidence, start=start.isoformat(), end=end.isoformat(), changes=list(changes))


def purpose(name, **fields):
    return dict(scope=SCOPE, purpose=name, **fields)


def link_folder(link, target):
    """A junction needs no privilege on Windows, where creating a symlink may."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class OperationsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.store, self.reports = self.project / STORE, self.project / REPORTS

    def run_files(self, number, *, complete=False, recorded=True, scope=SCOPE, changes=(), summary=None, **fields):
        """Write the journal and report folder of a run, as the maintenance tool leaves them before sealing."""
        name = f'run-{number:03}'
        started = START + timedelta(days=number)
        folder = self.reports / name
        write(folder / 'raw/unit-1/output.log', f'log of {name}')
        write(folder / 'summary.md', f'# {name}')
        receipt = dict(sequence=1, path='raw/unit-1', files={'output.log': checksum(folder / 'raw/unit-1/output.log')})
        state = dict(version=VERSION, id=name, plan=dict(scope=scope, purpose='operation'), complete=complete,
                     started=started.isoformat(),
                     updated=(started + timedelta(hours=1)).isoformat(), reserve=300,
                     deadline=(started + timedelta(hours=6)).timestamp(), changes=list(changes), probes=[receipt],
                     finals=[], outputs={'summary.md': checksum(folder / 'summary.md')}) | fields
        state['summary'] = dict(
            id=name, environment='linux', started=state['started'], elapsed_ms=900, command_ms=400, candidates=[],
            coverage=[], observations=[], defects=[], measurements=[], attestations={}) | (summary or {})
        if recorded:
            state['summary']['operations'] = metrics(state)
        write(self.store / (name + '.json'), state)
        return state

    def close(self, number, **fields):
        archive(self.store, self.run_files(number, **fields))

    def contents(self):
        return {path.relative_to(self.project): path.read_bytes() if path.is_file() else None
                for path in self.project.rglob('*')}

    def inspect(self, **options):
        data = inspect_runs(self.project, SCOPE, **options)
        self.assertEqual(json.loads(json.dumps(data, allow_nan=False)), data)
        return data

    def runs(self):
        return {row['id']: row for row in self.inspect()['runs']}

    def test_a_kept_trial_is_deployed_only_by_a_complete_run(self):
        self.close(1, changes=[change('a', 'keep'), change('b', 'revert')])
        self.close(2, complete=True, changes=[change('c', 'keep'), change('d', 'defer')])
        decisions = self.inspect()['indicators']['decisions']
        self.assertEqual(decisions['counts'], dict(deployed=1, unconfirmed=1, rejected=1, deferred=1))
        self.assertEqual(decisions['rates']['deployed'], .25)

    def test_unrecorded_values_stay_unknown_and_recorded_zeros_stay_zero(self):
        self.close(1, recorded=False)
        found = self.inspect()['indicators']
        self.assertEqual(found['unrecorded'], ['run-001'])
        self.assertIsNone(found['decisions'])
        self.assertEqual([found['runs'][key] for key in ('interrupted', 'resumed', 'out_of_time')], [None] * 3)
        self.assertEqual([found['defects'][key] for key in ('detected', 'missed')], [None] * 2)
        self.assertIsNone(found['reductions']['tests'])

        self.close(2, realized=dict(saved_ms=0, evidence='CI log for one week'), incidents=[incident('I-1', 'detected')])
        data = self.inspect()
        found = data['indicators']
        self.assertEqual((found['decisions']['total'], found['decisions']['rates']['deployed']), (0, None))
        self.assertEqual([found['runs'][key] for key in ('interrupted', 'resumed', 'out_of_time')], [0] * 3)
        self.assertEqual(found['savings'][0]['realized']['saved_ms'], 0)
        # One detected defect says nothing about how many were missed.
        self.assertEqual(([row['id'] for row in found['defects']['detected']], found['defects']['missed']), (['I-1'], None))
        text = '\n'.join(lines(data))
        self.assertIn('놓친 결함: 미확인', text)
        self.assertIn('| run-002 | 미확인 | 0 ms |', text)

    def test_interruptions_resumes_and_exhausted_time_are_counted_per_run(self):
        late = (START + timedelta(days=1, hours=1, minutes=5)).timestamp()
        self.close(1, deadline=late, interruptions=2, resumes=1)
        self.close(2, interruptions=1)
        self.close(3, complete=True)
        runs = self.inspect()['indicators']['runs']
        self.assertEqual(runs, dict(complete=1, incomplete=2, interrupted=2, interruptions=3, resumed=1, resumes=1,
                                    out_of_time=1))

    def test_metrics_accept_a_state_without_a_deadline(self):
        facts = metrics(dict(changes=[]))
        self.assertEqual((facts['remaining_ms'], facts['realized'], facts['incidents']), (None, None, []))

    def test_the_cost_of_a_change_includes_every_command_it_caused(self):
        def run(cost, second):
            return dict(elapsed_ms=cost, ended=(START + timedelta(seconds=second)).isoformat())

        row = change('a', 'keep', goal='speed') | dict(
            started=START.isoformat(), runs=[[run(1, 1)], [run(2, 2)]], red_runs=[run(4, 3)], replays=[dict(run=run(8, 4))],
            rechecks=[dict(runs=[run(16, 5)], replays=[dict(run=run(32, 6))])])
        # An older journal has no decision time, so the last command ends the change.
        for decided, wall in ((None, 6000), ((START + timedelta(seconds=9)).isoformat(), 9000)):
            with self.subTest(decided):
                found = metrics(dict(changes=[row | (dict(decided=decided) if decided else {})]))['changes'][0]
                self.assertEqual((found['command_ms'], found['wall_ms']), (63, wall))

    def test_a_regression_lists_only_reductions_deployed_before_it(self):
        reductions = {'unit::copy': dict(to='unit::pay', reason='same input')}
        self.close(1, changes=[change('a', 'keep', reductions=reductions)])
        self.close(2, complete=True, changes=[change('b', 'keep', reductions=reductions)])
        self.close(3, complete=True, changes=[change('c', 'keep', reductions=reductions)],
                   incidents=[incident('R-1', 'reduction_regression')])
        found = self.inspect()['indicators']['reductions']
        self.assertEqual((found['runs'], found['tests']), (['run-002', 'run-003'], 2))
        self.assertEqual([(row['run'], row['earlier_reductions']) for row in found['regressions']], [('run-003', ['run-002'])])

    def test_candidates_repeat_across_runs_or_within_one(self):
        self.close(1, changes=[change('twice', 'revert'), change('twice', 'revert'), change('once', 'revert')])
        for number in (2, 3):
            self.close(number, summary=dict(candidates=[HELD]))
        repeated = {row['id']: row for row in self.inspect()['indicators']['repeated']}
        self.assertEqual(repeated.keys(), {'twice', 'browser'})
        self.assertEqual(repeated['twice']['attempts'], 2)
        self.assertEqual([repeated['browser'][key] for key in ('runs', 'conditions', 'deferred', 'attempts')],
                         [['run-002', 'run-003'], 1, 2, 0])

    def test_measured_savings_use_distinct_evidence_and_storage_excludes_shared_index(self):
        for number, first, source, saved in [(1, 1, 'week 1', 250), (2, 1, 'week 1', 250), (32, 2, 'week 2', 130)]:
            self.close(number, complete=True, realized=saving(saved, first, first + 1, source, ['run-001/same']),
                       changes=[change('same', 'keep')], deadline=START.timestamp() if number == 1 else START.timestamp() + 50 * 86400)
        data = self.inspect()
        self.assertEqual(data['indicators']['realized_ms'], 380)
        self.assertEqual(data['indicators']['overdue'], 1)
        self.assertAlmostEqual(data['indicators']['repeat_rate'], 2 / 3)
        self.assertEqual(set(data['monthly']), {'2027-01', '2027-02'})
        self.assertEqual(data['monthly']['2027-02'], data['runs'][-1]['bytes']['total'])
        self.assertEqual(sum(data['monthly'].values()), data['totals']['total'] - data['index']['bytes'])

    def test_conflicting_savings_block_the_total_without_losing_either_report(self):
        for n, source, saved in [(1, 'week 1', 250), (2, 'week 2', 100), (3, 'week 1', -30), (4, 'week 1', 250)]:
            self.close(n, complete=True, realized=dict(saved_ms=saved, evidence=source))
        data = self.inspect()
        indicators = data['indicators']
        self.assertIsNone(indicators['realized_ms'])
        self.assertEqual(indicators['realized_conflicts'], ['week 1'])
        self.assertEqual([s['realized']['saved_ms'] for s in indicators['savings']], [250, 100, -30, 250])
        self.assertIn('합산 보류: week 1', '\n'.join(lines(data)))

    def test_only_an_intact_run_that_nothing_rests_on_can_be_compressed(self):
        self.close(1, summary=dict(defects=[DEFECT]))
        self.close(2, summary=dict(candidates=[HELD]))
        self.close(3, complete=True)
        self.close(4, complete=True)
        self.close(5, summary=dict(observations=[dict(test='unit::pay', mode='suite', status='failed', tree='t1')]))
        self.close(6, complete=True, summary=dict(attestations={'floor': dict(run='run-003', change='a')}))
        self.run_files(7)
        self.run_files(8)
        write(self.store / 'active', 'run-008')
        found = self.runs()
        self.assertEqual({name: list(row['preserve']) for name, row in found.items()}, {
            'run-001': ['defect'], 'run-002': ['deferral'], 'run-003': ['attestation'], 'run-004': [],
            'run-005': ['failure'], 'run-006': ['reference'], 'run-007': ['unsealed'], 'run-008': ['active']})
        self.assertEqual([name for name, row in found.items() if row['compressible']], ['run-004'])

        self.close(9, summary=dict(defects=[dict(DEFECT, status='fixed')], candidates=[dict(HELD, status='done')]))
        found = self.runs()
        self.assertTrue(found['run-001']['compressible'] and found['run-002']['compressible'])

    def test_missing_and_altered_evidence_are_told_apart(self):
        for number in range(1, 6):
            self.close(number)
        (self.reports / 'run-001/raw/unit-1/output.log').unlink()
        write(self.reports / 'run-002/raw/unit-1/output.log', 'another log')
        (self.store / 'run-003.json').unlink()
        journal = self.store / 'run-004.json'
        write(journal, json.loads(journal.read_text(encoding='utf-8')) | dict(complete=True))
        found = self.runs()
        self.assertEqual({name: (row['evidence']['journal'], row['evidence']['report']) for name, row in found.items()}, {
            'run-001': ('verified', 'missing'), 'run-002': ('verified', 'corrupt'), 'run-003': ('missing', 'unverified'),
            'run-004': ('corrupt', 'unverified'), 'run-005': ('verified', 'verified')})
        self.assertIsNone(found['run-003']['bytes']['journal'])
        self.assertEqual([name for name, row in found.items() if row['compressible']], ['run-005'])

    def test_an_unreadable_or_lost_archive_leaves_every_dependency_undecided(self):
        history = self.store / 'history' / digest(SCOPE)
        for damage in ('altered', 'lost'):
            with self.subTest(damage):
                self.close(1, summary=dict(defects=[DEFECT]))
                self.close(2)
                source = history / 'run-001.json'
                if damage == 'altered':
                    source.write_text(source.read_text(encoding='utf-8').replace('seed 7', 'seed 8'), encoding='utf-8')
                else:
                    source.unlink()
                data = self.inspect()
                found = {row['id']: row for row in data['runs']}
                self.assertEqual(found['run-001']['evidence']['history'], 'corrupt' if damage == 'altered' else 'missing')
                self.assertFalse(found['run-001']['compressible'])
                self.assertIsNone(found['run-002']['compressible'])
                self.assertEqual(data['indicators']['sealed'], 1)
                self.assertIn('run-001', data['warnings'][0])
                source.unlink(missing_ok=True)
                history.with_suffix('.json').unlink()

    def test_inspection_changes_nothing_even_without_an_index(self):
        self.close(1, complete=True)
        self.run_files(2)
        (self.store / 'history' / (digest(SCOPE) + '.json')).unlink()
        before = self.contents()
        for options in ({}, dict(quick=True), dict(limit=1)):
            with self.subTest(options):
                data = self.inspect(**options)
                lines(data)
                self.assertEqual(self.contents(), before)
                self.assertEqual((data['index']['status'], data['index']['bytes']), ('missing', None))

    def test_an_empty_project_has_no_runs_and_gains_no_folders(self):
        data = self.inspect()
        self.assertEqual((data['runs'], data['totals']['total'], data['indicators']['cost']), ([], 0, None))
        self.assertIn('유지보수 전체 경과 미확인', '\n'.join(lines(data)))
        self.assertEqual(list(self.project.iterdir()), [])

    def test_other_scopes_are_left_out_and_unattributable_records_are_kept_apart(self):
        self.close(1)
        self.close(2, scope='search')
        write(self.store / 'run-003.json', '{"version":')
        write(self.reports / 'run-003/interrupted.md', 'damaged')
        write(self.reports / 'notes/after.log', 'manual')
        data = self.inspect()
        self.assertEqual([row['id'] for row in data['runs']], ['run-001'])
        self.assertEqual({row['id']: row['bytes']['journal'] is None for row in data['unidentified']},
                         {'notes': True, 'run-003': False})
        self.assertEqual(data['totals']['total'], data['runs'][0]['bytes']['total'] + data['index']['bytes'])

    def test_a_quick_view_reports_the_same_outcomes_without_judging_any_original(self):
        self.close(1, complete=True, changes=[change('a', 'keep'), change('b', 'revert')], summary=dict(defects=[DEFECT]))
        self.close(2, incidents=[incident('I-1', 'detected')], resumes=1)
        full = self.inspect()['indicators']
        write(self.store / 'run-001.json', 'damaged')
        (self.reports / 'run-002/summary.md').unlink()
        data = self.inspect(quick=True)
        self.assertEqual({key for key in full if full[key] != data['indicators'][key]}, {'repeated', 'recovery'})
        self.assertEqual(data['indicators']['recovery'], full['recovery'] | dict(abandoned=None))
        self.assertEqual([data[key] for key in ('runs', 'monthly', 'growth')], [None] * 3)
        self.assertEqual([data['totals'][key] for key in ('report', 'total')], [None] * 2)
        self.assertEqual(data['selection']['latest']['run'], 'run-002')
        text = '\n'.join(lines(data))
        self.assertIn('실행 원본은 대조하지 않았다', text)
        for offer in ('압축 후보', '삭제 전 확인', '실행 기록이 없다'):
            self.assertNotIn(offer, text)

    def test_a_quick_view_names_what_the_index_no_longer_holds(self):
        self.close(1, complete=True, changes=[change('a', 'keep')], summary=dict(defects=[DEFECT]))
        for number in range(2, RECENT + 3):
            self.close(number, realized=saving(9_000_000, 1, number, 'whole period') if number == RECENT + 2 else None)
        found = self.inspect(quick=True)
        self.assertEqual((found['selection']['included'], found['selection']['omitted']), (RECENT + 1, ['run-001']))
        # Neither the open defect nor the missing cost of the omitted run may disappear silently.
        self.assertEqual(found['indicators']['defects']['unresolved'], ['D-1'])
        self.assertIsNone(found['indicators']['net']['net_ms'])
        self.assertIn(['run-001'], [row['items'] for row in found['indicators']['net']['gaps']])
        self.assertEqual(self.inspect()['indicators']['net']['net_ms'], 9_000_000 - 900 * (RECENT + 1))

    def test_a_quick_view_survives_a_damaged_index_and_a_damaged_summary(self):
        self.close(1, changes=[change('a', 'revert')])
        self.close(2)
        history = self.store / 'history' / digest(SCOPE)
        index = history.with_suffix('.json')
        original = index.read_text(encoding='utf-8')
        for damage in ('{"version":', original.replace('run-001', 'run-009')):
            index.write_text(damage, encoding='utf-8')
            data = self.inspect(quick=True)
            self.assertEqual((data['index']['status'], data['indicators']['sealed']), ('unusable', 2))
            self.assertEqual(data['indicators']['decisions']['counts']['rejected'], 1)
        write(history / 'run-002.json', 'damaged')
        data = self.inspect(quick=True)
        self.assertEqual(data['indicators']['sealed'], 1)
        self.assertIn('run-002', data['warnings'][0])

        # A listed summary that is gone still counts from the index, but its absence is reported.
        index.write_text(original, encoding='utf-8')
        (history / 'run-002.json').unlink()
        data = self.inspect(quick=True)
        self.assertEqual((data['indicators']['sealed'], data['index']['lost']), (2, ['run-002']))
        self.assertIn('run-002', data['warnings'][0])

    def test_a_limited_view_checks_only_the_latest_runs_and_offers_nothing_for_storage(self):
        for number in range(1, 5):
            self.close(number, complete=True)
        self.close(9, scope='search')
        self.run_files(5)
        for name in ('run-001', 'run-004'):
            write(self.reports / name / 'summary.md', 'altered')
        data = self.inspect(limit=3)
        found = {row['id']: row for row in data['runs']}
        self.assertEqual({name: row['evidence']['report'] for name, row in found.items()},
                         {'run-003': 'verified', 'run-004': 'corrupt', 'run-005': 'verified'})
        self.assertEqual(data['selection']['omitted'], ['run-001', 'run-002'])
        self.assertEqual((data['selection']['closed'], data['indicators']['sealed']), (4, 2))
        self.assertIsNone(found['run-003']['compressible'])
        self.assertTrue(self.runs()['run-003']['compressible'])
        text = '\n'.join(lines(data))
        self.assertNotIn('압축 후보', text)
        self.assertNotIn('삭제 전 확인', text)
        self.assertIn('나머지 2회', text)

    def test_the_kinds_of_view_cannot_be_mixed(self):
        for options in (dict(limit=0), dict(limit=True), dict(quick=True, limit=1)):
            with self.subTest(options), self.assertRaises(ValueError):
                inspect_runs(self.project, SCOPE, **options)

    def test_net_savings_pay_for_every_run_of_the_measured_period(self):
        self.close(1, complete=True, changes=[change('a', 'keep')])
        self.close(2, changes=[change('b', 'revert')])
        self.close(3, realized=saving(1000, 1, 2.5))
        data = self.inspect()
        net = data['indicators']['net']
        self.assertEqual((net['saved_ms'], net['elapsed_ms'], net['net_ms']), (1000, 1800, -800))
        self.assertEqual((net['runs'], net['later'], net['gaps']), (['run-001', 'run-002'], ['run-003'], []))
        self.assertIn('순절감 시간 -800 ms', '\n'.join(lines(data)))

        # The omitted run may have cost anything, and so may one that never closed.
        self.assertIsNone(self.inspect(limit=2)['indicators']['net']['net_ms'])
        self.run_files(2.25)
        net = self.inspect()['indicators']['net']
        self.assertIsNone(net['net_ms'])
        self.assertEqual([row['items'] for row in net['gaps']], [['run-2.25']])

    def test_net_savings_stay_unknown_unless_the_periods_are_dated_distinct_and_unbroken(self):
        self.close(1, complete=True, changes=[change('a', 'keep')])
        self.close(5, realized=dict(saved_ms=5000, evidence='week 1'))
        found = self.inspect()['indicators']
        self.assertEqual((found['realized_ms'], found['net']['net_ms']), (None, None))
        self.assertEqual([row['reason'] for row in found['unattributed']], ['undated'])

        # Dating the same source later settles it.
        self.close(6, realized=saving(5000, 1, 3, 'week 1'))
        found = self.inspect()['indicators']
        self.assertEqual((found['realized_ms'], found['net']['net_ms']), (5000, 4100))

        self.close(7, realized=saving(700, 4, 4.5, 'week 2'))
        found = self.inspect()['indicators']
        self.assertEqual((found['realized_ms'], found['net']['net_ms'], len(found['net']['gaps'])), (5700, None, 1))

        self.close(8, realized=saving(300, 2, 4, 'week 1 and 2'))
        found = self.inspect()['indicators']
        self.assertEqual((found['realized_ms'], found['realized_overlaps'], found['net']['net_ms']), (None, ['week 1 and 2'], None))

    def test_time_before_the_deployment_never_counts_as_saved(self):
        self.close(1, complete=True, changes=[change('a', 'keep')])
        early = saving(5000, 1, 3, 'week 1') | dict(start=(START + timedelta(days=1)).isoformat())
        self.close(5, realized=early)
        net = self.inspect()['indicators']['net']
        self.assertEqual((net['net_ms'], [row['items'] for row in net['gaps']]), (None, [['week 1']]))
        self.assertEqual(net['deployed'], (START + timedelta(days=1, milliseconds=900)).isoformat())

        # A later documented deployment explains a later start, but not one before the final check.
        for day, known in ((2, True), (.5, False)):
            with self.subTest(day):
                moment = (START + timedelta(days=day)).isoformat()
                self.close(5, realized=saving(5000, 1, 3) | dict(
                    start=(START + timedelta(days=2)).isoformat(), deployed=moment))
                self.assertEqual(self.inspect()['indicators']['net']['net_ms'] is not None, known)

    def test_the_optimization_balance_leaves_out_repairs_and_shared_time_but_the_whole_one_does_not(self):
        self.close(1, complete=True, changes=[spent('fix', 'keep', 'repair', 1, 0, 300, 50),
                                              spent('fast', 'keep', 'speed', 1, 300, 500, 100),
                                              spent('worse', 'revert', 'simplify', 1, 500, 600, 40)])
        period = saving(2000, 1, 3)
        self.close(4, realized=period | dict(changes=['run-001/fast']))
        data = self.inspect()
        net, goals = data['indicators']['net'], data['indicators']['cost']['by_goal']
        self.assertEqual((net['net_ms'], net['optimization']['net_ms']), (1100, 1700))
        self.assertEqual((net['optimization']['cost_ms'], net['optimization']['shared_ms']), (300, 300))
        self.assertEqual(goals['repair'], dict(changes=1, wall_ms=300, command_ms=50, rejected_wall_ms=0))
        self.assertEqual(goals['optimization'], dict(changes=2, wall_ms=300, command_ms=140, rejected_wall_ms=100))
        # Nothing is lost: the second run has no change, so all of it is shared.
        self.assertEqual(goals['shared'], dict(wall_ms=300 + 900, command_ms=210 + 400))
        self.assertIn('최적화 작업만의 수지 1,700 ms', '\n'.join(lines(data)))

        # The repair may have changed the same total, and only an adopted optimization can be credited.
        for name, whole in (('fix', 1100), ('worse', None)):
            with self.subTest(name):
                self.close(4, realized=period | dict(changes=['run-001/' + name]))
                net = self.inspect()['indicators']['net']
                self.assertEqual((net['net_ms'], net['optimization']['net_ms']), (whole, None))

    def test_time_without_a_recorded_purpose_is_reported_apart_instead_of_shared(self):
        self.close(1, complete=True, changes=[spent('fast', 'keep', 'speed', 1, 0, 500)])
        self.close(2, changes=[change('old', 'revert', goal='speed')])
        self.close(4, realized=saving(2000, 1, 3, changes=['run-001/fast']))
        found = self.inspect()['indicators']
        self.assertEqual(found['cost']['by_goal']['unclassified'], dict(runs=['run-002'], elapsed_ms=900, command_ms=400))
        self.assertEqual((found['net']['net_ms'], found['net']['optimization']['net_ms']), (200, None))

    def test_exercises_cost_time_but_prove_no_saving_deployment_or_detection(self):
        self.close(1, complete=True, plan=purpose('exercise'), changes=[change('a', 'keep')],
                   incidents=[incident('I-1', 'detected')])
        self.close(4, plan=purpose('exercise'), realized=saving(9000, 1, 3))
        found = self.inspect()['indicators']
        self.assertEqual((found['realized_ms'], found['net']['start'], found['defects']['detected']), (None, None, None))
        self.assertEqual([row['id'] for row in found['other_purposes']['exercise']['defects']['detected']], ['I-1'])

        self.close(5, complete=True, plan=purpose('operation'), changes=[change('b', 'keep')])
        self.close(7, plan=purpose('exercise'))
        self.close(9, plan=purpose('operation'), realized=saving(9000, 5, 8, 'week 2', ['run-005/b']))
        net = self.inspect()['indicators']['net']
        self.assertEqual((net['net_ms'], net['exercises']), (9000 - 4 * 900, ['run-001', 'run-004', 'run-007']))

    def test_runs_without_a_purpose_cost_time_but_prove_nothing_about_real_use(self):
        reductions = {'unit::copy': dict(to='unit::pay', reason='same input')}
        self.close(1, complete=True, changes=[change('a', 'keep', reductions=reductions)])
        for number, plan in ((2, dict(scope=SCOPE)), (3, purpose('exercise'))):
            self.close(number, complete=True, plan=plan, changes=[change('a', 'keep', reductions=reductions)],
                       incidents=[incident('R-1', 'reduction_regression'), incident('I-1', 'detected')],
                       realized=saving(7000, 3.5, 3.75, f'claim {number}', [f'run-{number:03}/a']),
                       summary=dict(defects=[DEFECT]))
        self.close(4, incidents=[incident('R-1', 'reduction_regression')], summary=dict(defects=[DEFECT]))
        # Only the run that saw the defect in real use can settle it there.
        self.close(5, complete=True, plan=purpose('exercise'), summary=dict(defects=[dict(DEFECT, status='fixed')]))
        for options in ({}, dict(quick=True)):
            with self.subTest(options):
                data = self.inspect(**options)
                found, text = data['indicators'], '\n'.join(lines(data))
                self.assertEqual((found['decisions']['counts']['deployed'], found['reductions']['tests']), (1, 1))
                self.assertEqual((found['defects']['detected'], found['defects']['unresolved']), (None, ['D-1']))
                self.assertEqual([(row['run'], row['earlier_reductions'], row['unclassified_reductions'])
                                  for row in found['reductions']['regressions']], [('run-004', ['run-001'], ['run-002'])])
                self.assertEqual([(row['evidence'], row['reason']) for row in found['unattributed']],
                                 [('claim 2', 'unknown_purpose')])
                self.assertEqual((found['realized_ms'], found['cost']['elapsed_ms']), (None, 5 * 900))
                others = found['other_purposes']
                self.assertEqual({kind: (row['decisions']['counts']['deployed'], row['defects']['unresolved'])
                                  for kind, row in others.items()}, dict(exercise=(1, []), unknown=(1, ['D-1'])))
                self.assertIn('목적 미기록 1회: 완료 1회 · 채택한 변경 1건', text)
        self.assertIn('defect', self.runs()['run-004']['preserve'])

    def test_a_saving_is_credited_only_to_a_change_named_with_its_run(self):
        """A change ID repeats across runs, so a short one is never resolved by guessing."""
        self.close(1, complete=True, changes=[change('a', 'keep')])
        self.close(2, changes=[change('b', 'keep')])
        self.close(3, complete=True, plan=purpose('exercise'), changes=[change('a', 'keep')])
        for names, reason in ((['a'], 'short_changes'), (None, 'missing_changes'), (['run-002/b'], 'not_deployed'),
                              (['run-003/a'], 'not_deployed'), (['run-009/a'], 'not_deployed'),
                              (['run-001/a', 'run-002/b'], 'not_deployed'), (['run-001/a'], None)):
            with self.subTest(names):
                claim = saving(5000, 1, 4, 'week 1', names or ())
                self.close(5, realized=claim if names else {key: claim[key] for key in claim if key != 'changes'})
                data = self.inspect()
                found = data['indicators']
                self.assertEqual([row['reason'] for row in found['unattributed']], [reason] if reason else [])
                self.assertEqual((found['realized_ms'], found['net']['net_ms']),
                                 (None, None) if reason else (5000, 5000 - 3 * 900))
                if reason == 'short_changes':
                    self.assertEqual(found['unattributed'][0]['candidates'], ['run-001/a'])
                    self.assertIn('가능한 변경 run-001/a', '\n'.join(lines(data)))

        # Restating the same evidence with the run completes an old record, and another change contradicts it.
        self.close(5, realized=saving(5000, 1, 4, 'week 1', ['a']))
        self.close(6, realized=saving(5000, 1, 4, 'week 1'))
        found = self.inspect()['indicators']
        self.assertEqual((found['realized_ms'], found['unattributed'], found['realized_conflicts']), (5000, [], []))
        self.close(7, complete=True, changes=[change('c', 'keep')])
        self.close(6, realized=saving(5000, 1, 4, 'week 1', ['run-007/c']))
        self.assertEqual(self.inspect()['indicators']['realized_conflicts'], ['week 1'])

    def weekly(self, day, **options):
        with mock.patch('operations.now', return_value=(START + timedelta(days=day)).isoformat()):
            data = self.inspect(**options)
        return data['weekly'], '\n'.join(lines(data))

    def test_weeks_follow_real_operation_and_keep_three_kinds_of_time_apart(self):
        """Day 0 is a Friday, so the first full week is that of days 3 to 9."""
        reductions = {'unit::copy': dict(to='unit::pay', reason='same input')}
        suite = dict(workload='all tests', elapsed_ms=300)
        self.close(1, complete=True, changes=[change('a', 'keep', reductions=reductions)], summary=dict(
            final_sample=suite, defects=[DEFECT]))
        self.close(4, changes=[change('b', 'revert'), change('c', 'defer')], interruptions=1, resumes=1)
        self.close(5, complete=True, plan=purpose('exercise'), changes=[change('x', 'keep')],
                   incidents=[incident('X-1', 'detected')], summary=dict(final_sample=suite | dict(elapsed_ms=1)))
        self.close(11, complete=True, changes=[change('b', 'keep')], resumes=1, realized=saving(5000, 1, 10, 'CI to day 10'),
                   incidents=[incident('I-1', 'detected')], summary=dict(
                       final_sample=suite | dict(elapsed_ms=200), defects=[dict(DEFECT, status='fixed')]))
        self.close(18, incidents=[incident('R-1', 'reduction_regression'), incident('I-1', 'detected')])
        found, text = self.weekly(20)
        weeks = found['weeks']
        self.assertEqual([week['partial'] for week in weeks], ['first', None, None, 'current'])
        self.assertEqual([week['start'][:10] for week in weeks], ['2026-12-28', '2027-01-04', '2027-01-11', '2027-01-18'])
        self.assertEqual(weeks[1]['maintenance_ms'], dict(operation=900, exercise=900, unknown=0, total=1800))
        self.assertEqual([week['decisions']['deployed'] for week in weeks], [1, 0, 1, 0])
        self.assertEqual([week['repeated'] for week in weeks], [0, 0, 1, 0])
        self.assertEqual([(week['resumed'], week['recovered']) for week in weeks], [(0, 0), (1, 0), (1, 1), (0, 0)])
        # The exercise detected nothing real, and the repeated report is not a second detection.
        self.assertEqual([week['detected'] for week in weeks], [None, None, ['I-1'], None])
        self.assertEqual([week['regressions'] for week in weeks], [None, None, None, ['R-1']])
        self.assertEqual([week['defects'] for week in weeks[::2]],
                         [dict(registered=['D-1'], fixed=[]), dict(registered=[], fixed=['D-1'])])
        self.assertEqual([[row['median_ms'] for row in week['suites']] for week in weeks], [[300], [], [200], []])
        measured = [[(row['saved_ms'], row['net_ms'], row['days']) for row in week['savings']] for week in weeks]
        self.assertEqual(measured, [[], [(5000, 5000 - 3 * 900, 9.0)], [], []])
        self.assertTrue(all(week['added_bytes'] for week in weeks))
        self.assertEqual((found['long_term'], found['observed_weeks'], found['recent']), (False, 2, None))
        self.assertTrue({'short_term', 'ci_latency'} <= {row['code'] for row in found['limits']})
        self.assertIn('장기 추세를 판단하지 않음', text)
        self.assertIn('| 2027-01-04 | 0 / 1 | 1,800 ms (연습 900 포함) |', text)

        for number in (25, 32):
            self.close(number, complete=True)
        found, text = self.weekly(45)
        self.assertEqual((found['long_term'], found['observed_weeks'], len(found['weeks'])), (True, 5, 8))
        # Four full weeks end before the week under way: days 17 to 44. The last one recorded nothing.
        recent = found['recent']
        self.assertEqual((recent['observed'], recent['maintenance_ms'], recent['regressions'], recent['missed']), (3, 2700, 1, None))
        self.assertIsNone(recent['net_ms'])
        self.assertIn('최근 4주 (2027-01-18 ~ 2027-02-15, 운영 기록이 있는 주 3/4)', text)
        self.assertIn('없는 주 2주', text)

    def test_weeks_never_turn_unread_or_unpriced_runs_into_zero(self):
        self.close(1, complete=True, changes=[change('a', 'keep')], incidents=[incident('I-1', 'missed')])
        self.close(8, realized=saving(5000, 1, 7))
        self.close(15, recorded=False)
        self.run_files(16)
        found, text = self.weekly(20)
        self.assertEqual([week['unpriced'] for week in found['weeks']], [[], [], ['run-016'], []])
        self.assertEqual([week['runs']['unknown'] for week in found['weeks']], [0, 0, 1, 0])
        # The run that never closed began after this period, so it cannot change its balance.
        self.assertEqual([row['net_ms'] for week in found['weeks'] for row in week['savings']], [5000 - 900])
        self.assertIn('900 ms (목적 미기록 900 포함) (하한)', text)

        found, _ = self.weekly(20, limit=3)
        first = found['weeks'][0]
        self.assertEqual((first['unread'], first['maintenance_ms']['total'], first['decisions']['deployed']), (['run-001'], 900, 1))
        self.assertEqual([first[key] for key in ('missed', 'repeated', 'reduced_tests', 'suites', 'added_bytes')], [None] * 5)
        self.assertEqual([week['savings'] for week in found['weeks']], [[]] * 4)
        self.assertTrue({'partial_view', 'unread_runs', 'unattributed_savings'} <= {row['code'] for row in found['limits']})

        # A quick view does not date the open run, so no balance is certain.
        found, _ = self.weekly(20, quick=True)
        self.assertEqual([row['net_ms'] for week in found['weeks'] for row in week['savings']], [None])
        self.assertEqual({week['added_bytes'] for week in found['weeks']}, {None})
        self.assertIn('unpriced_runs', [row['code'] for row in found['limits']])

    def test_samples_keep_cohorts_apart_and_count_attempts_that_never_closed(self):
        self.close(1, complete=True, plan=purpose('operation'), incidents=[incident('I-1', 'missed')])
        self.close(2, plan=purpose('exercise'))
        self.close(9, plan=purpose('operation'), interruptions=2,
                   probes=[dict(sequence=1, path='raw/unit-1', files={}, code=1, elapsed_ms=5),
                           dict(sequence=2, path='raw/unit-1', files={}, code=None, interruption='timeout', elapsed_ms=5)])
        self.close(10, recorded=False)
        self.run_files(11, plan=purpose('operation'))
        write(self.reports / 'run-011/interrupted.md', 'damaged')
        data = self.inspect()
        found = data['samples']['operation']
        self.assertEqual([found[key] for key in ('closed', 'complete', 'incomplete', 'unfinished_streak', 'days')], [2, 1, 1, 2, 3])
        self.assertEqual(found['unclosed'], [dict(id='run-011', status='abandoned')])
        self.assertEqual(found['longest_gap'], dict(after='run-001', before='run-009', days=8.0))
        self.assertEqual(found['commands'], dict(interrupted=1, nonzero=1, total=3, unusable=0))
        self.assertEqual((found['incidents'], found['interruptions']), (dict(missed=1), 2))
        self.assertEqual((data['samples']['exercise']['closed'], data['samples']['unknown']['commands']), (1, None))
        text = '\n'.join(lines(data))
        self.assertIn('| 실제 정기 운영 | 3 | 1 / 1 | 1 |', text)
        self.assertIn('| 목적 미기록 | 1 |', text)
        self.assertIn('변경 판정 1회 · 사건 1회 · 명령 결과 1회', text)
        # Nobody looked for unclosed runs in a quick view, which is not the same as none.
        self.assertIsNone(self.inspect(quick=True)['samples']['operation']['unclosed'])

    def test_bounded_views_follow_every_run_while_opening_only_the_latest(self):
        self.close(1, complete=True, plan=purpose('operation'), summary=dict(defects=[DEFECT], candidates=[HELD]))
        for number in range(2, RECENT + 9):
            self.close(number, plan=purpose('operation'))
        full = self.inspect()
        for options, opened in ((dict(limit=2), dict(index=1, history=2, journal=2, report=4)),
                                (dict(quick=True), dict(index=1, history=0, journal=0, report=0))):
            with self.subTest(options):
                data = self.inspect(**options)
                self.assertEqual({kind: row['files'] for kind, row in data['reads']['kinds'].items()}, opened)
                self.assertEqual(data['samples']['operation'] | dict(unclosed=[]), full['samples']['operation'])
                self.assertEqual(data['indicators']['defects']['unresolved'], ['D-1'])
                self.assertIsNone(data['selection']['recovery'])
                self.assertIn('읽은 자료: 파일', '\n'.join(lines(data)))
        self.assertEqual(full['reads']['kinds']['history']['files'], RECENT + 8)
        self.assertEqual(full['reads']['bytes'], sum(row['bytes'] for row in full['reads']['kinds'].values()))

        # A seal that no longer matches still shows within the limit, and the index keeps its open work.
        source = self.store / 'history' / digest(SCOPE) / f'run-{RECENT + 8:03}.json'
        source.write_text(source.read_text(encoding='utf-8').replace('900', '901'), encoding='utf-8')
        data = self.inspect(limit=1)
        self.assertEqual(data['runs'][0]['evidence']['history'], 'corrupt')

    def test_bounded_views_read_every_summary_when_the_index_cannot_answer(self):
        for number in (1, 2, 3):
            self.close(number, summary=dict(candidates=[dict(HELD, status='done')] if number == 2 else []))
        folder = self.store / 'history' / digest(SCOPE)
        index = folder.with_suffix('.json')
        current = json.loads(index.read_text(encoding='utf-8'))
        old = {key: value for key, value in current.items() if key != 'digest'} | dict(
            version=2, runs={name: row['seal'] for name, row in current['runs'].items()})
        for reason, content in (('outdated', dict(old, digest=digest(old))), ('unusable', 'damaged'), ('missing', None),
                                ('late', current)):
            index.unlink(missing_ok=True)
            if content is not None:
                write(index, content)
            if reason == 'late':
                # The index already dropped the settled candidate. Alone, the older deferral would look open again.
                self.run_files(0, summary=dict(candidates=[HELD]))
                item = json.loads((folder / 'run-001.json').read_text(encoding='utf-8'))
                state = json.loads((self.store / 'run-000.json').read_text(encoding='utf-8'))
                item.pop('digest')
                item.update(id='run-000', summary=state['summary'])
                write(folder / 'run-000.json', dict(item, digest=digest(item)))
            for options in (dict(limit=1), dict(quick=True)):
                with self.subTest(reason, **options):
                    data = self.inspect(**options)
                    self.assertEqual(data['selection']['recovery'], reason)
                    self.assertEqual(data['reads']['kinds']['history']['files'], 4 if reason == 'late' else 3)
                    self.assertEqual(data['samples']['operation']['closed'], 4 if reason == 'late' else 3)
                    self.assertIn('종료 요약을 모두 읽었다', '\n'.join(lines(data)))
        self.assertTrue(self.runs()['run-000']['compressible'])

    def test_a_run_sealed_before_the_upgrade_still_matches_its_originals(self):
        with mock.patch('ledger.VERSION', 3):
            self.close(1, version=3)
        self.assertEqual(self.runs()['run-001']['evidence'], dict(history='verified', journal='verified', report='verified'))

    def test_a_guard_keeps_the_run_that_proved_it_even_from_another_scope(self):
        guards = {'unit::refund': dict(run='run-001')}
        self.close(1)
        self.close(2, complete=True)
        self.assertTrue(self.runs()['run-001']['compressible'])
        self.close(3, scope='renamed', complete=True, summary=dict(regression_guards=guards))
        found = self.runs()['run-001']
        self.assertEqual((found['preserve'], found['compressible']), (dict(guard=['renamed: unit::refund']), False))
        warnings = inspect_runs(self.project, 'renamed')['warnings']
        self.assertTrue(any('다른 범위' in row and 'run-001' in row for row in warnings))
        self.assertFalse(any('유효한 종료 요약이 없음' in row for row in warnings))

        # Without its index the other scope may rely on anything.
        (self.store / 'history' / (digest('renamed') + '.json')).unlink()
        self.assertIsNone(self.runs()['run-001']['compressible'])

    def test_savings_without_a_deployment_have_no_net_value(self):
        self.close(1, changes=[change('a', 'keep')])
        self.close(3, realized=saving(5000, 1, 2))
        self.assertIsNone(self.inspect()['indicators']['net']['net_ms'])

    def test_a_detection_rate_needs_reports_of_both_outcomes(self):
        self.close(1, incidents=[incident('I-1', 'detected'), incident('I-2', 'detected'), incident('R-1', 'reduction_regression')])
        self.assertIsNone(self.inspect()['indicators']['defects']['detection_rate'])
        self.close(2, incidents=[incident('I-3', 'missed')])
        self.assertAlmostEqual(self.inspect()['indicators']['defects']['detection_rate'], 2 / 3)

    def test_recovery_counts_completion_after_a_resume(self):
        self.close(1, interruptions=1)
        self.assertIsNone(self.inspect()['indicators']['recovery']['rate'])
        self.close(2, interruptions=1, resumes=1)
        self.close(3, complete=True, resumes=1)
        self.run_files(4)
        write(self.reports / 'run-004/interrupted.md', 'damaged')
        self.assertEqual(self.inspect()['indicators']['recovery'], dict(
            completed=1, rate=.5, closed_without_resume=['run-001'], abandoned=['run-004']))

    def test_agent_costs_stay_apart_by_currency_and_partial_when_a_run_has_none(self):
        def cost(micros, currency, evidence):
            return dict(amount_micros=micros, currency=currency, evidence=evidence)

        self.close(1, agent_cost=cost(1_500_000, 'USD', 'usage 1'))
        self.close(2, agent_cost=cost(0, 'KRW', 'usage 2'))
        found = self.inspect()['indicators']['agent_cost']
        self.assertEqual((found['recorded_micros'], found['complete']), (dict(USD=1_500_000, KRW=0), True))
        self.close(3)
        data = self.inspect()
        found = data['indicators']['agent_cost']
        self.assertEqual((found['missing'], found['complete']), (['run-003'], False))
        self.assertIn('(기록된 금액만, 하한): KRW 0.0000 · USD 1.5000', '\n'.join(lines(data)))
        self.close(4, agent_cost=cost(2, 'USD', 'usage 1'))
        found = self.inspect()['indicators']['agent_cost']
        self.assertEqual((found['recorded_micros'], found['conflicts']), (None, ['usage 1']))

    def test_storage_growth_is_measured_between_intact_runs_only(self):
        self.close(1)
        self.assertIsNone(self.inspect()['growth']['added_bytes'])
        self.close(70)
        data = self.inspect()
        added = data['runs'][1]['bytes']['total']
        self.assertEqual([data['growth'][key] for key in ('added_bytes', 'daily_bytes', 'empty_months', 'unmeasured')],
                         [added, round(added / 69), ['2027-02'], []])
        (self.reports / 'run-001/summary.md').unlink()
        growth = self.inspect()['growth']
        self.assertEqual((growth['added_bytes'], growth['daily_bytes'], growth['unmeasured']), (None, None, ['run-001']))

    def test_links_are_neither_measured_nor_trusted(self):
        outside = self.project / 'outside'
        write(outside / 'large.bin', 'x' * 100_000)
        self.close(1)
        self.close(2)
        link_folder(self.reports / 'run-001/raw/shared', outside)
        link_folder(self.reports / 'run-003', outside)
        data = self.inspect()
        found = {row['id']: row for row in data['runs']}
        self.assertEqual(found['run-001']['bytes']['report'], found['run-002']['bytes']['report'])
        self.assertEqual((found['run-001']['evidence']['report'], found['run-001']['compressible']), ('corrupt', False))
        self.assertEqual([(row['id'], row['bytes']['report']) for row in data['unidentified']], [('run-003', None)])


if __name__ == '__main__':
    unittest.main()
