# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""A valid artifact needs real reachability and specific detections, not just a green normal run."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/formal_writing.py'


class WritingTest(unittest.TestCase):
    def grade(self, skill, filename, source, expected):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'run'
            outputs = directory / 'outputs'
            outputs.mkdir(parents=True)
            (outputs / filename).write_text(source, encoding='utf-8')
            proc = subprocess.run([sys.executable, '-B', SCRIPT, skill, '--grade', directory], cwd=tmp,
                                  env=dict(os.environ, PYTHONUTF8='1'), capture_output=True, timeout=200)
            self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
            return {row['text']: row['passed'] for row in json.loads((directory / 'grading.json').read_bytes())['expectations']}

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
            with self.subTest(body):
                result = self.grade('property-testing', 'check_credit.py', 'def verify(Worker, directory): ' + body, 1)
                self.assertFalse(any(result.values()))


if __name__ == '__main__':
    unittest.main()
