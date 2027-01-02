# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check that a later plan, also one under another scope, cannot quietly lose what completed runs required."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
import policy
from continuity import condition_map
from evidence import digest
from ledger import archive, history
from portfolio import analyze


START = datetime(2027, 1, 1, tzinfo=timezone.utc)
LIMIT, REFUND, RULE = 'unit::Cart.limit', 'unit::Refund.once', 'rules::cart/floor'
LINT = dict(kind='command', command=['just', 'lint'])
API = dict(kind='tests', format='junit', command=['pytest', '{result}'], tests=['Api.pay', 'Api.refund'])
PROOF = dict(kind='properties', command=['just', 'formal-verify'], completion=True,
             result='.work/reports/formal/properties.json', tests=['cart/floor'])
PLAN = dict(
    scope='checkout', conditions='fixed cart', protected=[LIMIT], minimums={RULE: dict(cases=1000)},
    suites={'unit': dict(layer='unit', command=['pytest']), 'rules': dict(layer='property', command=['formal'])},
    required={'lint': LINT, 'release': dict(kind='group', steps={'api': API, 'proof': PROOF})},
    coverage={'limit': dict(scenario='cart:01', layer='unit', observe='never negative', tests=[LIMIT]),
              'order': dict(scenario='cart:02', layer='property', observe='any order', tests=[RULE])})
# A product area that shares nothing with PLAN but the linter.
OTHER = dict(
    scope='account', conditions='fixed user', suites={'account': dict(layer='unit', command=['pytest', 'account'])},
    protected=['account::Login.lock'], required={'lint': LINT},
    coverage={'lock': dict(scenario='login:01', layer='unit', observe='locks', tests=['account::Login.lock'])})
DEFECT = dict(id='D-1', test=LIMIT, status='open', repro='charge 10,12')
HELD = dict(id='browser', kind='cost', fingerprint='chromium-1', status='defer', reason='shared fixture')


def changed(plan=PLAN, **fields):
    return deepcopy(plan) | fields


def without(plan, field, key):
    plan = deepcopy(plan)
    del plan[field][key]
    return plan


def guard(run, change, *tests):
    return dict(run=run, change=change, fingerprints={test: 'sha-' + test for test in tests},
                witnesses={test: dict(replay=dict(rule='floor')) for test in tests})


class StepTest(unittest.TestCase):
    """Only what a step promised counts, not how the runner is called."""

    def compare(self, before, after, *, approve=False, replace=False):
        name = 'new' if replace else 'old'
        rows = policy.compare_required(policy.required_map(dict(required={'old': before})),
                                       policy.required_map(dict(required={name: after})) if after else {},
                                       {'old': 'ADR-7'} if approve else {}, {'old': 'new'} if replace else {})
        return [(row['kind'], row['blocked']) for row in rows]

    def test_loss_or_downgrade_needs_an_approval_also_when_another_step_takes_over(self):
        moved = ['just', 'api', '{result}']
        for name, before, after in [
            ('one test less', API, API | dict(tests=['Api.pay'])),
            ('another result format', API, API | dict(format='go', command=moved)),
            ('only an exit code', API, dict(kind='command', command=API['command'])),
            ('no completion decision', PROOF, PROOF | dict(completion=False)),
            ('design check instead of the product', PROOF, PROOF | dict(kind='formal')),
            ('another command behind the same name', LINT, dict(kind='command', command=['true'])),
            ('tests that never ran this command', LINT, API),
        ]:
            for replace in (False, True):
                with self.subTest(name, replace=replace):
                    self.assertEqual(self.compare(before, after, replace=replace), [('weakened', True)])
                    self.assertEqual(self.compare(before, after, replace=replace, approve=True), [('weakened', False)])
        self.assertEqual(self.compare(LINT, None), [('dropped', True)])

    def test_equal_or_stronger_steps_need_no_approval(self):
        for name, before, after, kind in [
            ('tests in another order', API, API | dict(tests=API['tests'][::-1]), []),
            ('another runner command', API, API | dict(command=['just', 'api', '{result}']), [('rerouted', False)]),
            ('one test more', API, API | dict(tests=[*API['tests'], 'Api.void']), []),
            ('named tests of the same command', dict(kind='command', command=API['command']), API, []),
            ('completion decision added', PROOF | dict(completion=False), PROOF, []),
        ]:
            with self.subTest(name):
                self.assertEqual(self.compare(before, after), kind)
                self.assertEqual(self.compare(before, after, replace=True), [('replaced', False)])


class PolicyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name).resolve()
        self.runs = 0

    def begin(self, plan):
        self.runs += 1
        state = dict(version=4, id=f'run-{self.runs:02}', plan=deepcopy(plan), complete=False, defects=[], candidates=[],
                     started=(START + timedelta(days=self.runs)).isoformat())
        policy.validate(state['plan'])
        policy.start(self.store, state, history(self.store, plan['scope'], state['id']))
        return json.loads(json.dumps(state))  # As each later command reads it from the journal.

    def close(self, state, complete=True, **changes):
        if complete:
            policy.guard(state)
        state.update(complete=complete)
        state['summary'] = dict(
            id=state['id'], environment='linux', started=state['started'], elapsed_ms=9, command_ms=4, measurements=[],
            coverage=[dict(scenario=row['scenario'], layer=row['layer'], status='partial', tests=row['tests'])
                      for row in state['plan']['coverage'].values()],
            observations=[], conditions=condition_map(state['plan']), defects=state['defects'],
            candidates=state['candidates']) | policy.summary(state) | changes
        archive(self.store, state)
        return state

    def finished(self, plan, **changes):
        return self.close(self.begin(plan), **changes)

    def blocked(self, state):
        return [row['id'] for row in state['policy']['changes'] if row['blocked']]

    def paths(self, scope, run):
        folder = self.store / 'history' / digest(scope)
        return folder / (run + '.json'), folder.with_name(folder.name + '.json')

    def write_v3(self, plan, *, journal=True, **changes):
        """A run that version 3 closed: its seal never covered the plan, and its summary never named the steps."""
        self.runs += 1
        run = f'run-{self.runs:02}'
        summary = dict(id=run, environment='linux', started=(START + timedelta(days=self.runs)).isoformat(), elapsed_ms=9,
                       command_ms=4, coverage=[], observations=[], defects=[], candidates=[], measurements=[],
                       conditions=condition_map(plan)) | changes
        item = dict(version=3, id=run, scope=plan['scope'], complete=True, summary=summary)
        source = self.paths(plan['scope'], run)[0]
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(json.dumps(item | dict(digest=digest(item))), encoding='utf-8')
        if journal:
            (self.store / (run + '.json')).write_text(json.dumps(dict(
                version=3, id=run, plan=plan, complete=True, summary=summary)), encoding='utf-8')
        return run

    def test_last_complete_run_sets_the_steps_and_an_unfinished_one_does_not_lower_them(self):
        self.finished(PLAN)
        weaker = changed(required={'lint': LINT})
        self.close(self.begin(weaker), complete=False)
        state = self.begin(weaker)
        self.assertEqual(self.blocked(state), ['api', 'proof'])
        self.assertEqual({row['run'] for row in state['policy']['changes']}, {'run-01'})
        with self.assertRaisesRegex(ValueError, 'api, proof'):
            policy.guard(state)
        approved = changed(weaker, required_approvals=dict(api='ADR-7', proof='ADR-8'))
        self.finished(approved)
        self.assertEqual(self.blocked(self.begin(weaker)), [])

    def test_regrouped_steps_are_unchanged_and_a_renamed_one_names_its_successor(self):
        self.finished(PLAN)
        flat = changed(required={'lint': LINT, 'api': API, 'proof': PROOF})
        self.assertEqual(self.begin(flat)['policy']['changes'], [])
        renamed = changed(required={'style': LINT, 'api': API, 'proof': PROOF})
        self.assertEqual(self.blocked(self.begin(renamed)), ['lint'])
        state = self.begin(changed(renamed, required_replacements=dict(lint='style')))
        self.assertEqual([(row['id'], row['kind'], row['blocked']) for row in state['policy']['changes']],
                         [('lint', 'replaced', False)])

    def test_version_3_steps_come_only_from_a_journal_that_its_seal_still_matches(self):
        run = self.write_v3(PLAN)
        weaker = changed(required={'lint': LINT})
        self.assertEqual(self.blocked(self.begin(weaker)), ['api', 'proof'])
        journal = self.store / (run + '.json')
        original = json.loads(journal.read_text(encoding='utf-8'))
        for name, content in [
            ('another summary', json.dumps(original | dict(summary=original['summary'] | dict(elapsed_ms=1)))),
            ('another run', json.dumps(original | dict(id='run-99'))), ('truncated', '{'), ('missing', None)]:
            with self.subTest(name):
                journal.unlink()
                if content is not None:
                    journal.write_text(content, encoding='utf-8')
                state = self.begin(weaker)
                self.assertEqual(self.blocked(state), [])
                self.assertIsNone(state['policy']['base']['steps_run'])
                self.assertTrue(any(run in line for line in state['policy']['warnings']))
                if content is None:
                    journal.write_text('{}', encoding='utf-8')

    def test_unrecorded_steps_fall_back_to_the_previous_complete_run_and_say_so(self):
        older = self.write_v3(PLAN)
        latest = self.write_v3(PLAN, journal=False)
        state = self.begin(changed(required={'lint': LINT}))
        self.assertEqual(self.blocked(state), ['api', 'proof'])
        self.assertEqual((state['policy']['base']['run'], state['policy']['base']['steps_run']), (latest, older))
        self.assertTrue(any(latest in line and older in line for line in state['policy']['warnings']))

    def test_new_scope_id_keeps_every_protection_until_one_of_its_runs_completes(self):
        self.finished(PLAN)
        moved = without(changed(scope='night', scope_sources=['checkout'], scope_approval='ADR-7'), 'coverage', 'limit')
        moved['protected'], moved['minimums'] = [], {RULE: dict(cases=10)}
        moved['required'] = {'lint': LINT}
        expected = ['api', 'proof', 'limit', 'order']
        state = self.begin(moved)
        self.assertEqual(self.blocked(state), expected)
        self.close(state, complete=False)
        # The next plan does not mention the earlier scope any more. That must not forget what is still owed.
        again = {key: value for key, value in moved.items() if key not in ('scope_sources', 'scope_approval')}
        state = self.begin(again)
        self.assertEqual(self.blocked(state), expected)
        self.assertEqual([link['scope'] for link in state['policy']['links']], ['checkout'])
        self.close(state, complete=False)
        approved = again | dict(required_approvals=dict(api='ADR-7', proof='ADR-7'),
                                condition_approvals=dict(limit='ADR-8', order='ADR-9'))
        closed = self.finished(approved)
        self.assertEqual(closed['summary']['policy']['owed'], [])
        state = self.begin(moved)
        self.assertEqual((self.blocked(state), policy.sources(state)), ([], []))
        self.assertEqual([link['scope'] for link in state['policy']['links']], ['checkout'])

    def test_source_that_never_completed_passes_on_what_it_still_owed(self):
        self.finished(PLAN)
        self.close(self.begin(changed(scope='middle', scope_sources=['checkout'], scope_approval='ADR-7')), complete=False)
        state = self.begin(changed(scope='last', scope_sources=['middle'], scope_approval='ADR-8', required={'lint': LINT}))
        self.assertEqual(self.blocked(state), ['api', 'proof'])
        self.assertTrue(any('middle' in line for line in state['policy']['warnings']))

    def test_later_results_of_a_connected_scope_are_taken_over_once(self):
        self.finished(PLAN)
        night = changed(scope='night', scope_sources=['checkout'], scope_approval='ADR-7')
        self.finished(night)
        self.finished(changed(required=PLAN['required'] | {'audit': dict(kind='command', command=['just', 'audit'])}))
        self.assertEqual(self.blocked(self.begin(night)), ['audit'])
        self.finished(night | dict(required_approvals=dict(audit='ADR-8')))
        self.assertEqual(self.blocked(self.begin(night)), [])

    def test_merged_scopes_with_one_id_for_two_things_need_the_scope_in_the_entry(self):
        web = changed(OTHER, scope='web', required={'check': dict(kind='command', command=['just', 'web'])})
        app = changed(OTHER, scope='app', required={'check': dict(kind='command', command=['just', 'app'])},
                      scope_approval='another product')
        self.finished(web)
        self.finished(app)
        merged = changed(OTHER, scope='clients', scope_sources=['web', 'app'], scope_approval='ADR-7', required={
            'check': web['required']['check'], 'app-check': app['required']['check']})
        self.assertEqual(self.blocked(self.begin(merged)), ['check'])
        state = self.begin(merged | dict(required_approvals=dict(check='ADR-8')))
        self.assertEqual(self.blocked(state), ['check'])
        self.assertEqual([row['approve']['key'] for row in state['policy']['changes'] if row['blocked']], ['app::check'])
        named = merged | dict(required_replacements={'app::check': 'app-check'})
        self.assertEqual(self.blocked(self.begin(named)), [])

    def test_open_work_moves_once_without_hiding_or_certifying_another_defect(self):
        state = self.begin(PLAN)
        state['defects'] = [DEFECT, DEFECT | dict(id='D-2', test=REFUND, status='verified_in_trial', repro='refund twice')]
        state['candidates'] = [HELD]
        self.close(state, complete=False)
        state = self.begin(changed(scope='refund', scope_approval='another product'))
        state['defects'] = [DEFECT | dict(test=REFUND, repro='refund once')]
        state['candidates'] = [HELD | dict(fingerprint='firefox-1')]
        self.close(state, complete=False)

        merged = changed(scope='night', scope_sources=['checkout', 'refund'], scope_approval='ADR-7')
        state = self.begin(merged)
        self.assertEqual({row['id']: (row['test'], row['status']) for row in state['defects']},
                         {'D-1': (LIMIT, 'open'), 'D-2': (REFUND, 'open'), 'refund/D-1': (REFUND, 'open')})
        self.assertEqual({row['fingerprint'] for row in state['candidates']}, {'chromium-1', 'firefox-1'})
        self.assertEqual(len({row['id'] for row in state['candidates']}), 2)
        self.assertEqual([row['defects'] for row in policy.sources(state)],
                         [state['defects'][:2], state['defects'][2:]])
        state['defects'][0]['status'] = 'fixed'
        self.close(state, complete=False)

        state = self.begin(merged)
        self.assertEqual((state['defects'], state['candidates']), ([], []))
        known = analyze(dict(state['plan'], id='now', environment='linux', started=state['started'], elapsed_ms=1,
                             command_ms=1, candidates=[], coverage=[], observations=[], defects=[], measurements=[],
                             conditions={}), history(self.store, 'night', 'now'))
        self.assertEqual(known['unresolved'], ['D-2', 'refund/D-1'])
        self.assertEqual(len(known['deferred']), 2)

    def test_defect_reopened_in_the_connected_scope_returns_to_the_one_that_fixed_it(self):
        state = self.begin(PLAN)
        state['defects'] = [DEFECT]
        self.close(state)
        night = changed(scope='night', scope_sources=['checkout'], scope_approval='ADR-7')
        state = self.begin(night)
        state['defects'][0]['status'] = 'fixed'
        self.close(state)
        state = self.begin(PLAN)
        state['defects'] = [DEFECT | dict(status='reopened')]
        self.close(state, complete=False)
        self.assertEqual([(row['id'], row['status']) for row in self.begin(night)['defects']], [('D-1', 'reopened')])

    def test_split_cannot_leave_a_defect_without_its_test_unless_approved(self):
        fixed = DEFECT | dict(status='fixed', replay=dict(regression=RULE))
        state = self.begin(PLAN)
        state['defects'] = [fixed]
        self.close(state)
        part = changed(OTHER, scope='part', scope_sources=['checkout'], scope_approval='ADR-7',
                       required=PLAN['required'], condition_approvals=dict(limit='ADR-8', order='ADR-8'))
        state = self.begin(part)
        self.assertEqual((self.blocked(state), state['defects']), (['defect:D-1'], []))
        self.close(state, complete=False)
        self.assertEqual(self.blocked(self.begin(part)), ['defect:D-1'])
        part['condition_approvals']['defect:D-1'] = 'stays in checkout'
        self.finished(part)
        excused = changed(scope='whole', scope_sources=['checkout'], scope_approval='ADR-7', protected=[], coverage={},
                          minimums={}, exceptions={RULE: dict(status='skipped', reason='slow')})
        with self.assertRaisesRegex(ValueError, '회귀 검사'):
            self.begin(excused)

    def test_regression_guards_keep_their_key_and_lose_only_tests_of_absent_suites(self):
        key = 'run-01/fix'
        full = guard('run-01', 'fix', LIMIT, RULE)
        self.finished(PLAN, regression_guards={key: full})
        whole = self.begin(changed(scope='night', scope_sources=['checkout'], scope_approval='ADR-7'))
        self.assertEqual(policy.sources(whole)[0]['regression_guards'], {key: full})
        part = without(changed(scope='part', scope_sources=['checkout'], scope_approval='ADR-7', minimums={},
                               condition_approvals=dict(order='ADR-8')), 'suites', 'rules')
        del part['coverage']['order']
        state = self.begin(part)
        self.assertEqual(self.blocked(state), [f'guard:{key}:{RULE}'])
        self.assertEqual(policy.sources(state)[0]['regression_guards'], {key: guard('run-01', 'fix', LIMIT)})
        part['condition_approvals'] |= {f'guard:{key}:{name}': 'stays in checkout' for name in (LIMIT, RULE)}
        state = self.begin(part)
        self.assertEqual((self.blocked(state), policy.sources(state)[0]['regression_guards']), ([], {}))

    def test_similar_scope_must_be_connected_or_explained_until_a_run_completes(self):
        self.finished(PLAN)
        self.close(self.begin(OTHER))
        for name, plan, similar in [
            ('another wording', changed(scope='checkout at night'), True),
            ('same protected test in a renamed suite', changed(
                OTHER, scope='cart', suites={'cart': dict(layer='unit')}, protected=['cart::Cart.limit'],
                coverage={'x': dict(scenario='new:1', layer='unit', observe='x', tests=['cart::Cart.limit'])}), True),
            ('same mandatory tests', changed(OTHER, scope='gate', protected=[], required={'pay': API}, coverage={
                'x': dict(scenario='new:1', layer='unit', observe='x', tests=['account::New.case'])}), True),
            ('only the same linter', changed(OTHER, scope='search', protected=[], coverage={
                'x': dict(scenario='new:1', layer='unit', observe='x', tests=['account::New.case'])}), False),
            ('same scenario seen from another layer', changed(OTHER, scope='ui', protected=[], coverage={
                'x': dict(scenario='cart:01', layer='e2e', observe='x', tests=['account::New.case'])}), False),
        ]:
            with self.subTest(name):
                self.assertEqual(self.blocked(self.begin(plan)), ['scope:checkout'] if similar else [])
        again = changed(scope='again')
        self.close(self.begin(again), complete=False)
        self.assertEqual(self.blocked(self.begin(again)), ['scope:checkout'])
        explained = again | dict(scope_approval='measures another product')
        state = self.finished(explained)
        self.assertIn('measures another product', '\n'.join(policy.lines(state)))
        self.assertEqual(self.blocked(self.begin(again)), [])
        connected = changed(scope='connected', scope_sources=['checkout'], scope_approval='ADR-7')
        self.assertEqual(self.blocked(self.begin(connected)), [])

    def test_scope_that_was_taken_over_is_represented_by_its_successor(self):
        self.finished(PLAN)
        self.finished(changed(scope='night', scope_sources=['checkout'], scope_approval='ADR-7'))
        self.assertEqual(self.blocked(self.begin(changed(scope='new'))), ['scope:night'])
        next_name = changed(scope='next', scope_sources=['night'], scope_approval='ADR-8')
        self.assertEqual([row['id'] for row in self.begin(next_name)['policy']['changes']], [])
        # The earlier scope went on by itself, so it is a scope of its own again.
        self.finished(PLAN)
        self.assertEqual(self.blocked(self.begin(changed(scope='new'))), ['scope:checkout', 'scope:night'])

    def test_overlap_reads_no_archive_that_an_index_lists_and_never_repairs_another_scope(self):
        for _ in range(3):
            self.finished(PLAN)
        source, index = self.paths('checkout', 'run-03')
        with mock.patch.object(policy, '_archived', wraps=policy._archived) as reads:
            self.assertEqual(self.blocked(self.begin(changed(scope='new'))), ['scope:checkout'])
            self.assertEqual(reads.call_count, 0)
            index.unlink()
            self.assertEqual(self.blocked(self.begin(changed(scope='new'))), ['scope:checkout'])
            self.assertEqual(reads.call_count, 1)
        self.assertFalse(index.exists())
        for path in source.parent.iterdir():
            path.write_text('{', encoding='utf-8')
        state = self.begin(changed(scope='new'))
        self.assertEqual(self.blocked(state), [])
        self.assertTrue(any(digest('checkout')[:12] in line for line in state['policy']['warnings']))

    def test_overlap_is_seen_in_archives_of_earlier_versions(self):
        self.write_v3(PLAN, journal=False)
        self.assertEqual(self.blocked(self.begin(changed(scope='new'))), ['scope:checkout'])

    def test_display_name_changes_without_starting_another_history(self):
        self.finished(changed(scope_name='Checkout'))
        state = self.begin(changed(scope_name='Checkout, nightly', required={'lint': LINT}))
        self.assertEqual(self.blocked(state), ['api', 'proof'])
        self.assertEqual(policy.summary(state)['scope_name'], 'Checkout, nightly')
        self.assertIn('Checkout → Checkout, nightly', '\n'.join(policy.lines(state)))

    def test_report_names_the_field_that_answers_each_blocked_change(self):
        self.finished(PLAN)
        state = self.begin(changed(scope='night', scope_sources=['checkout'], scope_approval='ADR-7', protected=[],
                                   required={'lint': LINT, 'proof': PROOF}))
        report = '\n'.join(policy.lines(state))
        for part in ('required_approvals에 api', 'condition_approvals에 limit', '보호 해제 ' + LIMIT, 'checkout', 'ADR-7'):
            self.assertIn(part, report)

    def test_unusable_declarations_are_rejected_before_anything_runs(self):
        for fields in [dict(scope_sources=['old']), dict(scope_sources=[], scope_approval='ADR-7'),
                       dict(scope_sources=['checkout'], scope_approval='ADR-7'), dict(scope_sources='old', scope_approval='x'),
                       dict(scope_approval=' '), dict(scope_name=''), dict(required_approvals=['api']),
                       dict(required_approvals=dict(api='')), dict(required_replacements=dict(old='absent')),
                       dict(required_replacements=dict(old='release')), dict(required_replacements=dict(lint='api'))]:
            with self.subTest(fields), self.assertRaises(ValueError):
                policy.validate(changed(**fields))
        policy.validate(PLAN)
        with self.assertRaisesRegex(ValueError, 'typo'):
            self.begin(changed(scope='night', scope_sources=['typo'], scope_approval='ADR-7'))


if __name__ == '__main__':
    unittest.main()
