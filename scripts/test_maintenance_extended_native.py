# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Judge what real property and fuzz runners reported: Kotest, Rapid, Go fuzzing, proptest and dynamic JUnit tests.

Needs none of these tools. tests/maintenance/extended-native holds their output, and captures.json there says how
it was made. Each runner saw the same kinds of test: one that passes, one that refutes its property, one whose
product crashes on a generated input, and one that never generates a valid input.
"""

import json
from pathlib import Path
import re
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from readers import parse_results


CAPTURES = Path(__file__).resolve().parents[1] / 'tests/maintenance/extended-native'


class ExtendedNativeTest(unittest.TestCase):
    def judged(self, kind, name, prefix):
        """The verdict and violation of each test, by its ID without `prefix`. The report has no volume."""
        result = parse_results(kind, CAPTURES / name)
        # The text of a report may name counts, but the reader does not vouch for them as the work that was done.
        self.assertEqual((result['workload'], result['reused']), ({}, False), name)
        self.assertEqual({test[:len(prefix)] for test in result['cases']}, {prefix})
        violations = result.get('violations', {})
        return {test.removeprefix(prefix): (status, violations.get(test)) for test, status in result['cases'].items()}

    def test_kotest_never_takes_a_crash_for_a_counterexample(self):
        # Kotest wraps both in an AssertionFailedError. Only the `Caused by` line inside tells them apart.
        for name in ('report', 'replay'):
            self.assertEqual(self.judged('junit', f'kotest/{name}.xml', 'example.DiscountPropertyTest.'), {
                'passes': ('passed', None), 'violated': ('failed', None), 'crashes': ('failed', None),
                'starved': ('error', None)}, name)

    def test_rapid_replay_shows_the_violation_of_the_first_run(self):
        # The first run failed after 9 inputs and the replay after 0. Only the message says what was violated.
        violated = ('failed', 'discount 51 exceeds 50')
        self.assertEqual(self.judged('go', 'rapid/report.jsonl', 'discount::Test'), {
            'Passes': ('passed', None), 'Violated': violated, 'Crashes': ('error', None), 'Starved': ('error', None)})
        self.assertEqual(self.judged('go', 'rapid/replay.jsonl', 'discount::Test'), {'Violated': violated})

    def test_go_fuzzing_names_its_violation_only_in_the_replay(self):
        # The fuzzing process prints the failure of its worker as plain text, whether it crashed or not.
        for name, verdict in (('passes', 'passed'), ('violated', 'failed'), ('crashes', 'failed')):
            self.assertEqual(self.judged('go', f'fuzz/{name}.jsonl', 'label::'), {
                f'Fuzz{name.title()}': (verdict, None)})
        # An ordinary run repeats the seeds and the saved input. A target that passes here was not fuzzed.
        saved = 'd29f270a982e6001'
        self.assertEqual(self.judged('go', 'fuzz/replay.jsonl', 'label::Fuzz'), {
            'Passes': ('passed', None), 'Passes/seed#0': ('passed', None),
            'Violated': ('failed', None), 'Violated/seed#0': ('passed', None),
            f'Violated/{saved}': ('failed', 'label "000000" is longer than 5'),
            'Crashes': ('error', None), 'Crashes/seed#0': ('passed', None), f'Crashes/{saved}': ('error', None)})

    def test_proptest_failures_stay_unproven(self):
        # Every outcome is a panic of the same line. `Test failed:` precedes an assertion and a crash alike.
        for name in ('report', 'replay'):
            self.assertEqual(self.judged('junit', f'proptest/{name}.xml', 'discount.tests::'), {
                'passes': ('passed', None), **dict.fromkeys(
                    ('violated', 'violated_with_message', 'crashes', 'starved'), ('failed', None))}, name)

    def test_receipts_add_the_volume_and_the_minimal_input(self):
        tests = {'ledger/kotest': 'example.LedgerTest.acceptsEachKeyOnce',
                 'ledger/rapid': 'example/ledger::TestAcceptsEachKeyOnce', 'ledger/proptest': 'repeated_insert'}
        # Judged inputs and how many of them repeat a key, anywhere and at once.
        passed = {'ledger/kotest': (1000, 440, 314), 'ledger/rapid': (100, 62, 49), 'ledger/proptest': (100, 70, 55)}
        # Counting stops at the first failing input, before the runner shrinks it.
        failed = {'ledger/kotest': (1, 1, 1), 'ledger/rapid': (2, 1, 1), 'ledger/proptest': (1, 1, 0)}
        for name, volumes in (('passed', passed), ('failed', failed)):
            result = parse_results('properties', CAPTURES / f'receipts/{name}.json')
            self.assertEqual((result['cases'], result['reused']), (dict.fromkeys(sorted(tests), name), False))
            for check, (cases, duplicate, retry) in volumes.items():
                with self.subTest(name, check=check):
                    work, hits = result['workload'][check], {'duplicate': duplicate, 'retry': retry}
                    self.assertEqual((work['cases'], work['rejected'], work['class_hits']), (cases, 0, hits))
                    self.assertEqual(work['test_cases'], {tests[check]: cases})
                    self.assertEqual(work['test_class_hits'], {tests[check]: hits})
        self.assertEqual(result['violations'], {
            'ledger/kotest': 'keys=[1, 1] seed=20270101',
            'ledger/rapid': 'example/ledger::TestAcceptsEachKeyOnce: seed=41 minimal=[1 1]',
            'ledger/proptest': 'repeated_insert seed=41 minimal=[2, 2]'})

    def test_dynamic_tests_exist_only_after_the_run(self):
        rows = [json.loads(line) for line in
                (CAPTURES / 'factory/platform.jsonl').read_text(encoding='utf-8').splitlines()]

        def leaves(phase):
            """The IDs that Surefire gives to the tests of one phase, and their outcomes."""
            found = {}
            for row in rows:
                if (row['phase'], row['type']) == (phase, 'TEST'):
                    method = re.search(r'\[(?:method|test-factory):(\w+)(\(\))\]', row['id'])
                    places = re.findall(r'\[dynamic-\w+:#(\d+)\]', row['id'])
                    name = method[1] + (method[2] if places else '') + ''.join(f'[{place}]' for place in places)
                    found[name] = row.get('status')
            return found

        # Discovery lists a factory as a container without children. Its tests get their IDs while it runs.
        self.assertEqual(leaves('discovered'), {'fixed': None})
        self.assertEqual([row['name'] for row in rows if row['phase'] == 'discovered' and 'test-factory' in row['id']],
                         ['grouped()', 'prices()'])
        names = {'SUCCESSFUL': 'passed', 'FAILED': 'failed'}
        cases = self.judged('junit', 'factory/report.xml', 'example.DiscountFactoryTest.')
        self.assertEqual({test: status for test, (status, _) in cases.items()},
                         {test: names[status] for test, status in leaves('finished').items()})
        # The report numbers the tests. The input is only in the display name that the Platform prints.
        self.assertEqual({test: violation for test, (_, violation) in cases.items() if violation}, {
            'prices()[3]': 'discount 51 exceeds 50 ==> expected: <true> but was: <false>',
            'grouped()[2][2]': 'discount 99 exceeds 50 ==> expected: <true> but was: <false>'})

    def test_every_capture_has_its_origin_and_no_local_path(self):
        record = json.loads((CAPTURES / 'captures.json').read_text(encoding='utf-8'))
        listed = [name for capture in record['captures']
                  for name in (*capture['sources'], *(name for run in capture['runs'] for name in run['reports']))]
        files = {path.relative_to(CAPTURES).as_posix(): path for path in CAPTURES.rglob('*') if path.is_file()}
        self.assertEqual(sorted(listed), sorted(files.keys() - {'captures.json'}))
        for name, path in files.items():
            self.assertNotRegex(path.read_text(encoding='utf-8'), r'(?i)\b[a-z]:[\\/]+\w|[\\/](?:users|home)[\\/]', name)


if __name__ == '__main__':
    unittest.main()
