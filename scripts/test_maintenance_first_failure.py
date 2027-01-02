# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Register original CI reports and decide which first failures stay open. Repairs are real runs of a small project."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.agents/skills/verification-maintenance/scripts'))
from comparison import evaluate
from evidence import collect, digest
from first_failure import blockers, lines, register, summary, verify
from replay import replay_specs, verify_repairs
from runtime import tree


FIRST, RETRY = '.work/reports/nightly/first.xml', '.work/reports/nightly/retry.xml'
NEGATIVE = '<failure type="AssertionError" message="negative charge"/>'
OTHER = '<failure type="AssertionError" message="wrong currency"/>'
CRASH = '<error type="ConnectionError" message="no database"/>'
FLAKY = '<flakyFailure type="AssertionError" message="negative charge"/>'
# Judges the amounts through the price implementation of its own checkout.
RUNNER = '''import json
import sys
from price import charge
failed = charge(*json.load(open('case.json'))) < 0
with open(sys.argv[1], 'w') as report:
    report.write('<testsuite><testcase classname="Cart" name="limit">%s</testcase></testsuite>'
                 % ('<failure type="AssertionError" message="negative charge"/>' if failed else ''))
sys.exit(failed)
'''
COMMAND = [sys.executable, '-B', 'run.py', '{result}']


def junit(**cases):
    rows = ''.join(f'<testcase classname="Cart" name="{name}">{child}</testcase>' for name, child in cases.items())
    return f'<testsuite name="cart">{rows}</testsuite>'


def playwright(*attempts):
    """One test that passed in its last attempt, as Playwright reports a retry inside the run."""
    results = [dict(status=status, duration=5, errors=[dict(message=message)] if message else [])
               for status, message in attempts]
    test = dict(projectName='chromium', expectedStatus='passed', status='flaky', results=results)
    spec = dict(title='pays', file='cart.spec.ts', tests=[test])
    return json.dumps(dict(config={}, errors=[], suites=[dict(title='cart.spec.ts', specs=[spec])],
                           stats=dict(expected=0, unexpected=0, flaky=1, skipped=0)))


class FirstFailureTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.project = self.base / 'project'
        self.project.mkdir()

    def put(self, name, data):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding='utf-8')

    def state(self, key='night-2', **plan):
        suites = {'unit': dict(layer='unit', format='junit', command=COMMAND),
                  'web': dict(layer='e2e', format='playwright', command=['web'], result='web.json')}
        coverage = {'floor': dict(layer='unit', tests=['unit::Cart.limit'], observe='잔액 하한')}
        return dict(id=key, plan=dict(suites=suites, required={}, coverage=coverage) | plan, changes=[], complete=False)

    def start(self, first, retry=None, key='night-2', previous=(), **fields):
        self.put(FIRST, first)
        source = dict(suite='unit', first=FIRST) | fields
        if retry is not None:
            self.put(RETRY, retry)
            source['retry'] = RETRY
        state = self.state(key)
        register(self.project, state, [source], previous=previous)
        # The journal is JSON, so nothing may depend on a type that it loses.
        return json.loads(json.dumps(state))

    def rejects(self, function, *args, **fields):
        with self.assertRaises(ValueError) as caught:
            function(*args, **fields)
        return str(caught.exception)

    def repair(self, violation='negative charge'):
        """Run the defect and its fix for real, as --before, --after and --accept record them."""
        folder = self.base / 'report'
        (folder / 'raw').mkdir(parents=True, exist_ok=True)
        clock = dict(sequence=0, deadline=time.time() + 60, reserve=0)
        plan = self.state()['plan']
        plan['suites'].pop('web')
        replay = dict(rule='floor', input='case.json', repro='charge(10, 12)', violation=violation,
                      command=[*COMMAND, '{input}'])
        change = dict(id='floor', goal='repair', files=['price.py'], rounds=1, warmups=0,
                      replays={'unit::Cart.limit': replay})
        row = dict(change=change, decision='keep', repair_kind='product', replays=[], runs=[])
        for side, body, tag in (('before', 'total - amount', 'base'), ('after', 'max(0, total - amount)', 'target')):
            root = self.base / side
            shutil.rmtree(root, ignore_errors=True)
            root.mkdir()
            subprocess.run(['git', 'init', '-q', root], check=True)
            for name, data in (('price.py', f'def charge(total, amount):\n    return {body}\n'),
                               ('run.py', RUNNER), ('case.json', '[10, 12]')):
                (root / name).write_text(data, encoding='utf-8')
            files = tree(root)
            row[tag] = digest(files)
            for test, spec, witness in replay_specs(plan, change, files):
                run = collect(folder, clock, root, 'unit', spec, side) | dict(tree=row[tag])
                row['replays'].append(dict(test=test, side=side, witness=witness, run=run))
            row['runs'].append([collect(folder, clock, root, 'unit', plan['suites']['unit'], side) | dict(tree=row[tag])])
        row['result'] = evaluate(plan, change, row['runs'])
        return row

    def test_passing_retry_is_shown_but_does_not_close_the_first_failure(self):
        for child, label in ((NEGATIVE, '실패 (negative charge)'), (CRASH, '오류'), (FLAKY, '불안정')):
            with self.subTest(label=label):
                state = self.start(junit(limit=child, copy=''), junit(limit=''))
                verify(self.project, state)
                issue, = blockers(state)
                self.assertIn(f'첫 실행 {label}', issue)
                self.assertIn('unit::Cart.limit', issue)
                self.assertIn('재시도 통과 관찰', issue)
                self.assertIn('미해결', '\n'.join(lines(state)))

    def test_failure_or_result_that_only_the_retry_has_stays_open(self):
        state = self.start(junit(limit='', copy='<skipped/>'), junit(limit=NEGATIVE, copy='', late=''))
        found = '\n'.join(blockers(state))
        self.assertEqual(len(blockers(state)), 2)
        self.assertIn('Cart.limit', found)
        self.assertIn('Cart.late', found)
        self.assertEqual(blockers(self.start(junit(limit='', copy='<skipped/>'), junit(limit=''))), [])

    def test_playwright_retry_inside_the_first_run_stays_open(self):
        self.put('ci/web.json', playwright(('failed', 'Error: expect(received).toBe(expected)'), ('passed', None)))
        state = self.state()
        register(self.project, state, [dict(suite='web', first='ci/web.json')])
        issue, = blockers(state)
        self.assertIn('web::chromium::cart.spec.ts::pays', issue)
        self.assertIn('불안정', issue)

    def test_only_the_issuer_classifies_and_only_what_the_original_shows(self):
        state = self.start(junit(limit=CRASH), resolutions={'Cart.limit': 'environment: OPS-31'})
        self.assertEqual(blockers(state), [])
        self.assertIn('OPS-31', '\n'.join(lines(state)))
        for resolutions in ({'Cart.copy': 'environment: OPS-31'}, {'unit::Cart.limit': 'environment: OPS-31'},
                            {'Cart.limit': ''}, {'Cart.limit': True}, ['Cart.limit']):
            with self.subTest(resolutions=resolutions):
                self.rejects(self.start, junit(limit=CRASH, copy=''), resolutions=resolutions)
        state = self.start(junit(limit=NEGATIVE))
        state['plan']['known_failures'] = {'unit::Cart.limit': 'negative charge'}
        state['defects'] = [dict(id='D-1', test='unit::Cart.limit', status='fixed', repro='manual')]
        self.assertEqual(len(blockers(state)), 1)

    def test_accepted_repair_closes_only_the_violation_it_reproduced(self):
        row = self.repair()
        verify_repairs(row)
        state = self.start(junit(limit=NEGATIVE), junit(limit=''))
        for decision, expected in (('open', 1), ('revert', 1), ('defer', 1), ('keep', 0)):
            state['changes'] = [row | dict(decision=decision)]
            self.assertEqual(len(blockers(state)), expected, decision)
        self.assertIn('최종 대조 전: night-2/floor', '\n'.join(lines(state)))
        broken = deepcopy(row)
        broken['replays'].pop()
        for first, retry, change in ((OTHER, '', row), (NEGATIVE, OTHER, row), (CRASH, NEGATIVE, row),
                                     (FLAKY, '', row), (NEGATIVE, '', broken)):
            with self.subTest(first=first, retry=retry):
                state = self.start(junit(limit=first), junit(limit=retry))
                state['changes'] = [change]
                self.assertEqual(len(blockers(state)), 1)

    def test_changed_original_or_record_is_detected(self):
        state = self.start(junit(limit=NEGATIVE), junit(limit=''))
        verify(self.project, state)
        edited = deepcopy(state)
        edited['external']['failures'].clear()
        self.rejects(verify, self.project, edited)
        # A consistent record still has to agree with the originals.
        edited['external']['sha'] = digest({k: v for k, v in edited['external'].items() if k != 'sha'})
        self.rejects(verify, self.project, edited)
        self.put(RETRY, junit(limit='', copy=''))
        self.assertIn(RETRY, self.rejects(verify, self.project, state))
        self.put(RETRY, junit(limit=''))
        verify(self.project, state)
        (self.project / FIRST).unlink()
        self.rejects(verify, self.project, state)
        legacy = self.state()
        verify(self.project, legacy)
        self.assertEqual((blockers(legacy), list(lines(legacy)), summary(legacy)), ([], [], {'failures': []}))

    def test_issuer_can_pin_the_content_of_an_original(self):
        sha = hashlib.sha256(junit(limit=NEGATIVE).encode()).hexdigest()
        self.assertEqual(len(blockers(self.start(junit(limit=NEGATIVE), first_sha256=sha))), 1)
        for first, fields in ((junit(limit=''), dict(first_sha256=sha)), (junit(limit=NEGATIVE), dict(retry_sha256=sha)),
                              (junit(limit=NEGATIVE), dict(first_sha256=sha[:12]))):
            with self.subTest(fields=fields):
                self.rejects(self.start, first, **fields)

    def test_folder_of_junit_files_is_one_original(self):
        self.put('ci/first/a.xml', junit(limit=NEGATIVE))
        self.put('ci/first/b.xml', junit(copy=''))
        state = self.state()
        register(self.project, state, [dict(suite='unit', first='ci/first')])
        self.assertEqual(len(blockers(state)), 1)
        self.put('ci/first/c.xml', junit(late=''))
        self.rejects(verify, self.project, state)

    def test_originals_stay_out_of_reach_of_the_run(self):
        data = junit(limit=NEGATIVE)
        for name in ('ci/first.xml', 'web.json', 'tests/first.xml', 'src/price.py', 'ci/copy.xml',
                     '.work/reports/verification-maintenance/night-1/raw/result'):
            self.put(name, data)
        outside = self.base / 'outside.xml'
        outside.write_text(data, encoding='utf-8')
        permissions = dict(tests=['tests/'], product=['src/price.py'], approval='REQ-1')
        good = dict(suite='unit', first='ci/first.xml')
        for sources in ([good | dict(first='web.json')], [good | dict(first='tests/first.xml')],
                        [good | dict(first='src/price.py')], [good | dict(first='../outside.xml')],
                        [good | dict(first=str(outside))], [good | dict(first='ci/absent.xml')],
                        [good | dict(first='.work/reports/verification-maintenance/night-1/raw/result')],
                        [good | dict(retry='ci/first.xml')], [good | dict(retry='ci/copy.xml')], [good, good],
                        [good | dict(suite='other')], [good | dict(status='passed')], [dict(suite='unit')], good):
            with self.subTest(sources=sources):
                state = self.state(permissions=permissions)
                with self.assertRaises((ValueError, OSError)):
                    register(self.project, state, sources)
                self.assertNotIn('external', state)
        state = self.state(permissions=permissions)
        register(self.project, state, [good])
        self.assertEqual(len(blockers(state)), 1)

    def test_next_run_keeps_what_is_still_open(self):
        one = self.start(junit(limit=NEGATIVE, copy=CRASH), key='night-1')
        one['changes'] = [self.repair()]
        # An unfinished run did not apply its repair to the original checkout.
        self.assertEqual(['resolution' in row for row in summary(one)['failures']], [False, False])
        one['complete'] = True
        kept = json.loads(json.dumps(summary(one)))
        # The next nightly run passes and replaces the file, which says nothing about the earlier crash.
        two = self.start(junit(limit='', copy=''), previous=[kept])
        verify(self.project, two)
        issue, = blockers(two)
        self.assertIn('Cart.copy', issue)
        report = '\n'.join(lines(two))
        self.assertIn('night-1', report)
        self.assertIn('기록한 지문과 위반만 유지', report)
        key = next(row['id'] for row in summary(two)['failures'] if row['test'] == 'Cart.copy')
        self.assertIn(key, issue)
        for resolutions in ({'Cart.copy': 'environment: OPS-31'}, {'0' * 16: 'environment: OPS-31'}):
            self.rejects(register, self.project, self.state('night-3'),
                         [dict(suite='unit', resolutions=resolutions)], previous=[summary(two)])
        three = self.state('night-3')
        register(self.project, three, [dict(suite='unit', resolutions={key: 'environment: OPS-31'})],
                 previous=[summary(two)])
        verify(self.project, three)
        self.assertEqual(blockers(three), [])
        four = self.state('night-4')
        register(self.project, four, [], previous=[summary(three)])
        self.assertEqual(summary(four), {'failures': []})
        # Joining a scope that has not resolved the same evidence opens it again.
        register(self.project, four, [], previous=[summary(three), summary(two)])
        self.assertEqual(len(blockers(four)), 1)

    def test_same_original_keeps_its_resolution_and_its_first_run(self):
        one = self.start(junit(limit=CRASH), key='night-1', resolutions={'Cart.limit': 'environment: OPS-31'})
        two = self.start(junit(limit=CRASH), junit(limit=''), previous=[summary(one)])
        self.assertEqual(blockers(two), [])
        self.assertEqual(summary(two)['failures'][0]['run'], 'night-1')
        # The retry now shows a violation that nobody has classified.
        two = self.start(junit(limit=CRASH), junit(limit=NEGATIVE), previous=[summary(one)])
        self.assertEqual(len(blockers(two)), 1)


if __name__ == '__main__':
    unittest.main()
