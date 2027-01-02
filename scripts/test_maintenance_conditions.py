# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check that a later run cannot quietly lose an adopted condition or reuse a review of different input."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from continuity import compare_conditions, condition_lines, condition_map, coverage_status


SHARED, EDGE, POLICY = 'unit::Cart.limit', 'unit::Cart.edge', 'unit::Policy.owner'
RULE, SCREEN = 'rules::cart/floor', 'web::cart'
PLAN = dict(
    suites={'unit': dict(layer='unit'), 'rules': dict(layer='property'), 'web': dict(layer='e2e')},
    protected=[SHARED, POLICY, RULE], minimums={RULE: dict(cases=1000, class_hits=dict(retry=30))},
    coverage={
        # One test witnesses two conditions of the same scenario.
        'total': dict(scenario='cart:01', layer='unit', observe='total after discount', tests=[SHARED]),
        'floor': dict(scenario='cart:01', layer='unit', observe='never negative', tests=[SHARED, EDGE],
                      regressions=[SHARED]),
        'generated': dict(scenario='cart:01', layer='property', observe='any order', tests=[RULE]),
        'shown': dict(scenario='cart:02', layer='e2e', observe='total on screen', tests=[SCREEN])})


def compare(edit, approvals=None):
    plan = deepcopy(PLAN)
    edit(plan)
    previous = json.loads(json.dumps(condition_map(PLAN)))  # As the archive of the earlier run returns it.
    return compare_conditions(previous, condition_map(plan), approvals or {})


def drop(key):
    return lambda plan: plan['coverage'].pop(key)


def condition(key, **fields):
    return lambda plan: plan['coverage'][key].update(fields)


def brief(changes):
    return [(row['id'], row['kind'], row['blocked']) for row in changes]


class ConditionHistoryTest(unittest.TestCase):
    def test_same_conditions_in_another_order_are_unchanged(self):
        def reorder(plan):
            plan['coverage'] = dict(reversed(plan['coverage'].items()))
            plan['coverage']['floor']['tests'].reverse()
            plan['protected'].reverse()
        self.assertEqual(compare(reorder), [])

    def test_a_run_without_recorded_conditions_is_not_a_loss(self):
        self.assertEqual(compare_conditions(None, condition_map(PLAN), {}), [])

    def test_a_shared_passing_test_does_not_hide_the_loss_of_one_condition(self):
        for approvals, blocked in [({}, True), ({'floor': 'ADR-7'}, True), ({'total': 'ADR-7'}, False)]:
            with self.subTest(approvals=approvals):
                self.assertEqual(brief(compare(drop('total'), approvals)), [('total', 'dropped', blocked)])

    def test_every_weakening_of_a_protected_condition_needs_its_approval(self):
        def relabel(plan):
            plan['suites']['rules']['layer'] = 'formal'
            plan['coverage']['generated']['layer'] = 'formal'

        for name, edit, key, kind in [
            ('expectation', condition('total', observe='total before discount'), 'total', 'changed'),
            ('scenario', condition('total', scenario='cart:09'), 'total', 'changed'),
            ('layer', relabel, 'generated', 'moved'),
            ('unprotected witness', condition('floor', tests=[SHARED]), 'floor', 'linked'),
            # `floor` still names the same test as its regression, so only `total` loses its protection.
            ('protection', lambda plan: plan['protected'].remove(SHARED), 'total', 'linked'),
            ('lower count', lambda plan: plan['minimums'][RULE].update(cases=10), 'generated', 'weakened'),
            ('lost class', lambda plan: plan['minimums'][RULE].pop('class_hits'), 'generated', 'weakened'),
            ('lost floors', lambda plan: plan['minimums'].clear(), 'generated', 'weakened'),
            ('unlinked protected test', lambda plan: plan['protected'].remove(POLICY), 'protected:' + POLICY, 'dropped'),
        ]:
            with self.subTest(name):
                self.assertEqual(brief(compare(edit)), [(key, kind, True)])
                approved = compare(edit, {key: 'ADR-7'})
                self.assertEqual(brief(approved), [(key, kind, False)])
                self.assertEqual(approved[0]['approval'], 'ADR-7')

    def test_minimum_without_explicit_protection_survives_relinking(self):
        plan = deepcopy(PLAN)
        plan['protected'].remove(RULE)
        previous = json.loads(json.dumps(condition_map(plan)))
        plan['minimums'][RULE]['cases'] = 100
        self.assertEqual(brief(compare_conditions(previous, condition_map(plan), {})), [('generated', 'weakened', True)])
        plan['coverage'].pop('generated')
        prior = json.loads(json.dumps(condition_map(plan)))
        self.assertEqual(brief(compare_conditions(prior, condition_map(PLAN), {})), [('generated', 'added', False)])
        plan['coverage']['generated'] = PLAN['coverage']['generated']
        plan['minimums'][RULE]['cases'] = 10
        self.assertIn(('protected:' + RULE, 'weakened', True),
                      brief(compare_conditions(prior, condition_map(plan), {})))

    def test_losing_both_links_of_a_shared_test_needs_both_approvals(self):
        def replace(plan):
            plan['coverage']['total']['tests'] = [EDGE]
            plan['coverage']['floor'].update(tests=[EDGE], regressions=[])
        self.assertEqual(brief(compare(replace, {'floor': 'ADR-7'})),
                         [('floor', 'linked', False), ('total', 'linked', True)])

    def test_unprotected_changes_and_additions_are_reported_without_blocking(self):
        def extend(plan):
            plan['coverage']['total']['tests'].append(EDGE)
            plan['coverage']['refund'] = dict(scenario='cart:03', layer='unit', observe='refund once', tests=[])
            plan['minimums'][RULE]['cases'] = 2000

        self.assertEqual(brief(compare(drop('shown'))), [('shown', 'dropped', False)])
        self.assertEqual(brief(compare(condition('shown', observe='total is visible'))), [('shown', 'changed', False)])
        self.assertEqual(brief(compare(extend)), [('total', 'linked', False), ('refund', 'added', False)])

    def test_linking_a_protected_test_to_a_condition_keeps_its_protection(self):
        self.assertEqual(brief(compare(condition('total', tests=[SHARED, POLICY]))), [('total', 'linked', False)])

    def test_an_approval_needs_a_condition_and_a_written_reference(self):
        for approvals in (['total'], 'total', {'total': ''}, {'total': '  '}, {'total': True}, {'': 'ADR-7'}):
            for previous in (None, condition_map(PLAN)):
                with self.subTest(approvals=approvals, measured=previous is not None), self.assertRaises(ValueError):
                    compare_conditions(previous, condition_map(PLAN), approvals)

    def test_report_separates_blocked_approved_and_harmless_changes(self):
        def edit(plan):
            del plan['coverage']['total'], plan['coverage']['shown']
            plan['coverage']['floor']['scenario'] = 'cart:09'
        floor, shown, total = condition_lines(compare(edit, {'floor': 'ADR-7'}))
        for line, present, absent in [(total, ['total', '승인 필요', SHARED], 'ADR-7'),
                                      (floor, ['floor', 'ADR-7', 'cart:01 → cart:09'], '승인 필요'),
                                      (shown, ['shown', SCREEN], '승인')]:
            with self.subTest(line):
                self.assertTrue(line.startswith('- '))
                for part in present:
                    self.assertIn(part, line)
                self.assertNotIn(absent, line)


class ReviewReuseTest(unittest.TestCase):
    def setUp(self):
        self.plan = dict(suites={name: PLAN['suites'][name] for name in ('unit', 'web')},
                         coverage={key: PLAN['coverage'][key] for key in ('total', 'shown')})
        self.reviewed = self.run_once('first', 't0', 't1', {}, 'total', 'shown')[1]

    def run_once(self, name, initial, target, previous, *reviewed):
        runs = [dict(suite=suite, side='final', tree=target, cases={case: 'passed'}, workload={}, elapsed_ms=1)
                for suite, case in (test.split('::') for test in (SHARED, SCREEN))]
        coverage = {key: self.plan['coverage'][key] for key in reviewed}
        changes = [dict(decision='keep', change={'id': 'edit'}, result={'coverage': coverage},
                        suites=[row['tests'][0].split('::')[0] for row in coverage.values()],
                        review={key: {'evidence': 'read the assertion'} for key in reviewed})] if reviewed else []
        state = dict(id=name, complete=True, initial=initial, changes=changes, finals=[{'runs': runs}])
        coverage, proofs = coverage_status(state, self.plan, runs, target, previous)
        return {row['scenario']: row['status'] for row in coverage}, proofs

    def test_earlier_review_survives_only_on_the_input_it_read(self):
        for name, target, reviewed, status, sources in [
            ('unchanged', 't1', (), 'direct', {'total': 'first', 'shown': 'first'}),
            ('unrelated change', 't2', ('shown',), 'partial', {'shown': 'next'}),
            ('fresh review', 't2', ('total', 'shown'), 'direct', {'total': 'next', 'shown': 'next'}),
        ]:
            with self.subTest(name):
                coverage, proofs = self.run_once('next', 't1', target, self.reviewed, *reviewed)
                self.assertEqual(coverage, {'cart:01': status, 'cart:02': 'direct'})
                self.assertEqual({key: proof['run'] for key, proof in proofs.items()}, sources)
                self.assertEqual({proof['tree'] for proof in proofs.values()}, {target})


if __name__ == '__main__':
    unittest.main()
