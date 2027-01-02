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

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from evidence import checksum, digest, write
from ledger import VERSION, archive
from operations import REPORTS, STORE, inspect_runs, lines, metrics


SCOPE = 'checkout'
START = datetime(2027, 1, 1, tzinfo=timezone.utc)
DEFECT = dict(id='D-1', test='unit::refund', status='open', repro='refund --seed 7')
HELD = dict(id='browser', kind='cost', fingerprint='chromium-v1', status='defer', reason='shared fixture')


def change(name, decision, **fields):
    return dict(change=dict(id=name, **fields), candidate=dict(id=name), decision=decision, runs=[])


def incident(name, outcome):
    return dict(id=name, outcome=outcome, evidence=f'ticket {name}')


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
        state = dict(version=VERSION, id=name, plan=dict(scope=scope), complete=complete, started=started.isoformat(),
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

    def inspect(self):
        data = inspect_runs(self.project, SCOPE)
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
        for number, source, saved in [(1, 'week 1', 250), (2, 'week 1', 250), (32, 'week 2', 130)]:
            self.close(number, complete=True, realized=dict(saved_ms=saved, evidence=source),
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

        def contents():
            return {path.relative_to(self.project): path.read_bytes() if path.is_file() else None
                    for path in self.project.rglob('*')}

        before = contents()
        data = self.inspect()
        lines(data)
        self.assertEqual(contents(), before)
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
