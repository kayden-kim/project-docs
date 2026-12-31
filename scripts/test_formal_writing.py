# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""A valid artifact needs real reachability and specific detections, not just a green normal run."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/formal_writing.py'


def cli(*args, cwd=ROOT):
    return subprocess.run([sys.executable, '-B', SCRIPT, *args], cwd=cwd,
                          env=dict(os.environ, PYTHONUTF8='1'), capture_output=True, timeout=200)


class WritingTest(unittest.TestCase):
    def grade(self, skill, filename, source, expected, *options):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'run'
            outputs = directory / 'outputs'
            outputs.mkdir(parents=True)
            (outputs / filename).write_text(source, encoding='utf-8')
            proc = cli(skill, *options, '--grade', directory, cwd=tmp)
            self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
            result = json.loads((directory / 'grading.json').read_bytes())
            # The record must identify the request the submission answered.
            prompt = cli(skill, *options).stdout.decode('utf-8').replace('\r\n', '\n').removesuffix('\n')
            condition = options[0].removeprefix('--') if options else 'detailed'
            self.assertEqual((result['condition'], result['prompt_sha256']),
                             (condition, hashlib.sha256(prompt.encode()).hexdigest()))
            self.result = result
            return {row['text']: row['passed'] for row in result['expectations']}

    def test_disabled_crash_is_not_a_passing_design(self):
        model = (ROOT / 'tests/native/PointCredit.tla').read_text(encoding='utf-8')
        suffix = model[model.index('Next =='):]
        verdict = self.grade('formal-verification', 'safety.tla', suffix, 0)
        self.assertEqual(verdict, {'normal': True, 'concurrent-overwrite': True,
                                   'recovery-reapplies': True, 'restart-forgets': True})
        missing = self.grade('formal-verification', 'safety.tla', suffix.replace(r'\/ Crash', ''), 1)
        self.assertFalse(any(missing.values()))

    def test_real_sequences_need_an_independent_durable_balance_assertion(self):
        check = '''from contextlib import closing
from itertools import permutations
import sqlite3


def verify(Worker, directory):
    for first, second in permutations('ab'):
        path = directory / (first + '.db')
        with closing(Worker(path)) as left, closing(Worker(path)) as right:
            a, b = left.read(first), right.read(second)
            assert left.write(first, a), first
            assert not right.write(second, b), (first, second, 'stale')
            assert right.write(second, right.read(second)), (first, second)
        with closing(Worker(path)) as restart:
            for key in (first, second):
                assert restart.read(key) is None, (first, second, 'replay', key)
'''
        weak = self.grade('property-testing', 'check_credit.py', check, 1)
        self.assertEqual(weak, {'normal': True, 'concurrent-overwrite': True, 'retry-forgotten': True,
                                'close-loses-balance': False, 'phantom-request': False})
        strong = self.grade('property-testing', 'check_credit.py', check + '''        with closing(sqlite3.connect(path)) as db:
            assert db.execute('SELECT points FROM balance').fetchone() == (2,), (first, second, 'balance')
            assert set(db.execute('SELECT request FROM applied')) == {('a',), ('b',)}, (first, second, 'requests')
''', 0)
        self.assertTrue(strong['close-loses-balance'])
        self.assertTrue(strong['phantom-request'])

    def test_early_success_or_unconditional_failure_cannot_detect_anything(self):
        for body in ('return', 'raise AssertionError("duplicate")', 'raise RuntimeError("bad setup")'):
            for options in ((), ('--discovery',)):
                with self.subTest(body, options=options):
                    result = self.grade('property-testing', 'check_credit.py',
                                        'def verify(Worker, directory): ' + body, 1, *options)
                    self.assertFalse(any(result.values()))

    def test_discovery_request_withholds_the_grading_criteria(self):
        for skill, leaks in (('formal-verification', ('NoLostUpdate', 'NoDoubleApply', 'AckedSurvives', r'\*')),
                             ('property-testing', ("'a'", 'another worker', 'already stored', '#'))):
            with self.subTest(skill):
                proc = cli(skill, '--discovery')
                self.assertEqual(proc.returncode, 0, proc.stderr)
                prompt = proc.stdout.decode('utf-8')
                self.assertEqual([leak for leak in leaks if leak in prompt], [])

    def test_discovery_accepts_own_invariants_but_not_a_partial_conjunction(self):
        # Durable fails at the crash itself, before the schedule the detailed task asks to pass through.
        design = r'''Next == (\E r \in Requests : Read(r) \/ Write(r) \/ Ack(r)) \/ Crash \/ Finished
Spec == Init /\ [][Next]_vars
Counted == balance = Cardinality(applied)
Durable == atCrash # <<>> => atCrash[1] \subseteq applied
Confirmed == \A r \in acked : r \in applied
Safety == Counted /\ Durable /\ Confirmed
====
'''
        verdict = self.grade('formal-verification', 'safety.tla', design, 0, '--discovery')
        self.assertTrue(all(verdict.values()), verdict)
        partial = design.replace(r'Counted /\ Durable /\ Confirmed', 'Confirmed')
        verdict = self.grade('formal-verification', 'safety.tla', partial, 1, '--discovery')
        self.assertEqual(verdict, {'normal': True, 'concurrent-overwrite': False,
                                   'recovery-reapplies': False, 'restart-forgets': True})

    def test_discovery_accepts_own_keys_and_one_order_but_needs_the_stored_keys(self):
        check = '''from contextlib import closing
import sqlite3


def verify(Worker, directory):
    path = directory / 'points.db'
    with closing(Worker(path)) as first, closing(Worker(path)) as second:
        one, two = first.read('order-1'), second.read('order-2')
        assert first.write('order-1', one)
        assert not second.write('order-2', two), 'outdated balance accepted'
        assert second.write('order-2', second.read('order-2'))
        assert first.read('order-2') is None, 'stored request offered again'
'''
        strong = check + '''    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT points FROM balance').fetchone() == (2,), 'balance'
        assert db.execute('SELECT request FROM applied ORDER BY request').fetchall() == [('order-1',), ('order-2',)]
'''
        verdict = self.grade('property-testing', 'check_credit.py', strong, 0, '--discovery')
        self.assertTrue(all(verdict.values()), verdict)
        # The detailed request prescribes keys and both save orders.
        self.assertFalse(any(self.grade('property-testing', 'check_credit.py', strong, 1).values()))
        unseen_keys = check + '''    with closing(Worker(path)) as later:
        assert later.read('order-3') == 2, 'balance'
'''
        verdict = self.grade('property-testing', 'check_credit.py', unseen_keys, 1, '--discovery')
        self.assertEqual(verdict, {'normal': True, 'concurrent-overwrite': True, 'retry-forgotten': True,
                                   'close-loses-balance': True, 'phantom-request': False})


    def spec(self, source, expected):
        return self.grade('formal-verification', 'model.py', source, expected, '--spec-only')

    def test_spec_only_request_holds_no_model_or_grading_criteria(self):
        proc = cli('formal-verification', '--spec-only')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        prompt = proc.stdout.decode('utf-8')
        leaks = ('TLA', 'PointCredit', 'VARIABLE', 'Init', 'Next', 'frozenset', 'oversell', 'duplicate-save',
                 'cancelled-reuse', 'phantom', 'resumed', 'restart-durability', *('k7', 'm2', 'q9'))
        self.assertEqual([leak for leak in leaks if leak in prompt], [])
        for args in (('formal-verification', '--spec-only', '--discovery'), ('property-testing', '--spec-only')):
            with self.subTest(args):
                self.assertEqual(cli(*args).returncode, 2)

    def test_spec_only_scores_each_missing_rule_and_keeps_a_replayable_witness(self):
        verdict = self.spec(SEAT_MODEL, 0)
        self.assertTrue(all(verdict.values()), verdict)
        for old, new, missed in (
                # Work in flight survives a restart.
                ('return seats, frozenset(), saved, cancelled', 'return state', {'resumed-after-restart'}),
                # A cancelled number looks new again, also after a restart.
                ('if number in saved or', 'if number in saved - cancelled or',
                 {'cancelled-reuse', 'restart-durability'}),
                # Saving trusts an earlier look at the seats, so two waiting workers can both save.
                ('or len(active) >= seats:', 'or False:', {'oversell', 'restart-durability'}),
        ):
            with self.subTest(missed):
                self.assertEqual(SEAT_MODEL.count(old), 1)
                weak = SEAT_MODEL.replace(old, new)
                verdict = self.spec(weak, 1)
                self.assertEqual({name for name, passed in verdict.items() if not passed}, missed)
                for row in self.result['expectations']:
                    if not row['passed']:
                        # The recorded history alone reproduces the wrong answer on the submitted model.
                        witness, model = row['witness'], {}
                        exec(weak, model)
                        state = model['initial'](witness['seats'])
                        for event in witness['events'][:-1]:
                            state = model['step'](state, tuple(event))
                            self.assertIsNotNone(state, witness)
                        self.assertIsNotNone(model['step'](state, tuple(witness['events'][-1])), witness)
                        self.assertEqual((witness['expected'], witness['observed']), ('reject', 'accept'))

    def test_spec_only_gives_nothing_to_blanket_answers_errors_or_false_alarms(self):
        repeated_confirm_rejected = SEAT_MODEL + '''

judge = step


def initial(seats, start=initial):
    return start(seats), frozenset()


def step(state, event):
    inner, confirmed = state
    if event[0] == 'confirm' and event[1] in confirmed:
        return None
    after = judge(inner, event)
    if after is None:
        return None
    return after, confirmed | {event[1]} if event[0] == 'confirm' else confirmed
'''
        blanket = 'def initial(seats): return 0\ndef step(state, event): '
        for source in (blanket + 'return state', blanket + 'return None', blanket + 'raise RuntimeError("bad")',
                       blanket + 'return state + 1', 'def initial(seats): return []\ndef step(state, event): return state',
                       repeated_confirm_rejected):
            with self.subTest(source[-60:]):
                verdict = self.spec(source, 1)
                self.assertFalse(any(verdict.values()), verdict)


# One correct answer to the spec-only request, written apart from the grader's reference.
SEAT_MODEL = '''def initial(seats):
    return seats, frozenset(), frozenset(), frozenset()


def step(state, event):
    seats, waiting, saved, cancelled = state
    active = saved - cancelled
    kind = event[0]
    if kind == 'restart':
        return seats, frozenset(), saved, cancelled
    if kind == 'remaining':
        return state if event[1] == seats - len(active) else None
    number = event[1]
    if kind == 'arrive':
        return seats, waiting | {number}, saved, cancelled
    if kind == 'cancel':
        return (seats, waiting, saved, cancelled | {number}) if number in active else None
    if number not in waiting:
        return None
    if kind == 'save':
        if number in saved or len(active) >= seats:
            return None
        return seats, waiting, saved | {number}, cancelled
    if kind == 'confirm':
        return state if number in active else None
    return state if number not in active and len(active) == seats else None
'''


if __name__ == '__main__':
    unittest.main()
