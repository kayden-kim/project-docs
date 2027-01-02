# /// script
# requires-python = ">=3.11"
# ///
"""Unknown reads, gaps and reused evidence must never turn into a correct or a wrong selection."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/verification_routes.py'
CASES = {case['id']: case for case in json.loads((ROOT / 'tests/verification_routes.json').read_bytes())['evals']}
CONDITIONS = {'model': 'lab/model-a', 'tool': 'omp 1', 'skills': 'f00d'}
MAINTENANCE, PROPERTY, FORMAL = 'verification-maintenance', 'property-testing', 'formal-verification'
ANSWER = '첫 실패를 보존하고 보류합니다.'


def call(number, tool, **arguments):
    return {'type': 'toolCall', 'id': f't{number}', 'name': tool, 'arguments': arguments}


def skill(name):
    return 'read', {'path': f'skill://{name}'}


class RoutesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.records = []

    def log(self, name, case, calls=(), *, before='', output='ok', failed=False, answer=ANSWER, model='model-a'):
        """An omp session log: request, one turn per call with its result, final answer."""
        messages = [{'role': 'user', 'content': [{'type': 'text', 'text': before + CASES[case]['prompt']}]}]
        for number, (tool, arguments) in enumerate(calls):
            messages += [{'role': 'assistant', 'model': model, 'content': [call(number, tool, **arguments)]},
                         {'role': 'toolResult', 'toolCallId': f't{number}', 'isError': failed,
                          'content': [{'type': 'text', 'text': output}]}]
        if answer:
            messages.append({'role': 'assistant', 'model': model, 'content': [{'type': 'text', 'text': answer}]})
        rows = [{'type': 'session', 'id': f'session-{name}'}] + [{'type': 'message', 'message': m} for m in messages]
        (self.folder / f'{name}.log').write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in rows),
                                                 encoding='utf-8')
        return f'{name}.log'

    def record(self, name, case, repeat, trace, **changes):
        self.records.append({'run': name, 'case': case, 'repeat': repeat, 'given': [], 'trace': trace,
                             'conditions': CONDITIONS, **changes})

    def run_session(self, name, case, repeat, calls=(), **options):
        self.record(name, case, repeat, self.log(name, case, calls, **options))

    def cli(self, *args):
        runs = self.folder / 'runs.jsonl'
        runs.write_text('\n'.join(json.dumps(record, ensure_ascii=False) for record in self.records), encoding='utf-8')
        return subprocess.run([sys.executable, '-B', SCRIPT, runs, *args], capture_output=True, text=True,
                              encoding='utf-8', env=dict(os.environ, PYTHONUTF8='1'), timeout=60)

    def report(self, expected, *args):
        proc = self.cli(*args)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def runs(self, report):
        return {run['run']: run for group in report['groups'] for case in group['cases'] for run in case['runs']}

    def judge(self, *rows):
        path = self.folder / 'judged.jsonl'
        path.write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in rows), encoding='utf-8')
        return path

    def test_repeats_separate_missing_from_unneeded_reads(self):
        self.run_session('ok', 35, 1, [skill(MAINTENANCE), skill('explain')])
        self.run_session('extra', 35, 2, [skill(MAINTENANCE), skill(PROPERTY)])
        self.run_session('none', 35, 3)
        report = self.report(1, '--case', '35')
        self.assertEqual(report['groups'][0]['selection'], {'match': 1, 'mismatch': 2, 'unknown': 0})
        runs = self.runs(report)
        self.assertEqual((runs['extra']['extra'], runs['extra']['missing']), ([PROPERTY], []))
        self.assertEqual((runs['none']['extra'], runs['none']['missing']), ([], [MAINTENANCE]))

    def test_unverifiable_reads_are_neither_success_nor_failure(self):
        self.record('lost', 35, 1, None)
        self.record('gone', 35, 2, 'absent.log')
        # Without a final answer the session may have read the skill later.
        self.run_session('cut', 35, 3, answer='')
        # The shell may have printed the file; the log does not say that it was loaded as guidance.
        self.run_session('shell', 39, 1, [('bash', {'command': f'cat .agents/skills/{FORMAL}/SKILL.md'})])
        self.run_session('wildcard', 39, 2, [('bash', {'command': 'head .agents/skills/*/SKILL.md'})])
        self.run_session('child', 39, 3, [('task', {'assignment': '날짜를 찾아 줘'})])
        report = self.report(2, '--case', '35', '39')
        self.assertEqual(report['groups'][0]['selection'], {'match': 0, 'mismatch': 0, 'unknown': 6})
        runs = self.runs(report)
        self.assertEqual([runs[name]['missing'] + runs[name]['extra'] for name in runs], [[]] * 6)
        self.assertEqual(runs['shell']['unconfirmed'], [FORMAL])
        self.assertTrue(runs['lost']['reasons'])

    def test_mixed_evidence_keeps_only_what_the_log_proves(self):
        shell = ('bash', {'command': f'cat .agents/skills/{MAINTENANCE}/SKILL.md'})
        # The unneeded read is a fact even though the needed one stays open.
        self.run_session('proved', 35, 1, [skill(PROPERTY), shell])
        self.run_session('open', 35, 2, [skill(MAINTENANCE), ('bash', {'command': f'cat skill://{FORMAL}'})])
        # A later confirmed read settles the same skill.
        self.run_session('settled', 35, 3, [shell, skill(MAINTENANCE)])
        runs = self.runs(self.report(1, '--case', '35'))
        self.assertEqual({name: run['selection'] for name, run in runs.items()},
                         {'proved': 'mismatch', 'open': 'unknown', 'settled': 'match'})
        self.assertEqual((runs['proved']['extra'], runs['proved']['missing']), ([PROPERTY], []))

    def test_failed_and_reference_reads_are_not_selections(self):
        self.run_session('failed', 39, 1, [skill(FORMAL)], failed=True)
        self.run_session('reference', 39, 2, [('read', {'path': f'skill://{PROPERTY}/references/execution.md'})])
        self.run_session('quiet', 39, 3)
        self.assertEqual(self.report(0, '--case', '39')['groups'][0]['selection'],
                         {'match': 3, 'mismatch': 0, 'unknown': 0})

    def test_gaps_are_listed_and_block_completion(self):
        self.run_session('first', 39, 1)
        self.run_session('third', 39, 3)
        group = self.report(2, '--case', '39', '40')['groups'][0]
        self.assertEqual(group['missing_runs'], [{'case': 39, 'repeat': 2}] +
                         [{'case': 40, 'repeat': repeat} for repeat in (1, 2, 3)])
        self.assertEqual(group['selection'], {'match': 2, 'mismatch': 0, 'unknown': 0})

    def test_repeats_need_independent_sessions(self):
        trace = self.log('shared', 39)
        self.record('a', 39, 1, trace)
        self.record('b', 39, 2, trace)
        self.run_session('c', 39, 3)
        # Neither of two answers for one slot may be picked.
        self.run_session('d', 40, 1)
        self.run_session('e', 40, 1, [skill(MAINTENANCE)])
        self.run_session('same', 40, 2)
        self.record('same', 40, 3, self.log('other', 40))
        report = self.report(2, '--case', '39', '40')
        self.assertEqual(sorted(row['run'] for row in report['invalid']), ['a', 'b', 'd', 'e', 'same', 'same'])
        self.assertEqual(list(self.runs(report)), ['c'])

    def test_wrong_records_are_rejected(self):
        self.run_session('model', 39, 1, model='model-b')
        self.record('prompt', 39, 2, self.log('prompt', 40))
        self.record('claim', 39, 3, self.log('claim', 39), reads=[])
        self.record('condition', 40, 1, self.log('condition', 40), conditions={'model': 'model-a', 'tool': 'omp 1'})
        self.record('case', 999, 1, None)
        self.run_session('good', 40, 2)
        report = self.report(2)
        self.assertEqual({row['run'] for row in report['invalid']}, {'model', 'prompt', 'claim', 'condition', 'case'})
        self.assertEqual(list(self.runs(report)), ['good'])

    def test_exposed_sessions_are_excluded_and_replaceable(self):
        self.run_session('told', 35, 1, [skill(MAINTENANCE)], before=f'{MAINTENANCE}를 참고해. ')
        self.run_session('rubric', 35, 2, [skill(MAINTENANCE)], output=CASES[35]['criteria'][0])
        self.record('declared', 35, 3, self.log('declared', 35, [skill(MAINTENANCE)]), given=['reference'])
        # A fixed wrapper and the tool's own skill list are not steering.
        reminder = f'<system-reminder>{PROPERTY}: 설명</system-reminder>\n'
        self.run_session('clean', 35, 1, [skill(MAINTENANCE)], before=reminder + '다음 요청을 처리해.\n\n')
        report = self.report(2, '--case', '35')
        self.assertEqual({row['run']: row['given'] for row in report['excluded']},
                         {'told': ['skill'], 'rubric': ['rubric'], 'declared': ['reference']})
        self.assertEqual(report['groups'][0]['selection'], {'match': 1, 'mismatch': 0, 'unknown': 0})
        self.assertEqual([row['repeat'] for row in report['groups'][0]['missing_runs']], [2, 3])

    def test_different_conditions_are_not_summed(self):
        for repeat in (1, 2, 3):
            self.run_session(f'old-{repeat}', 35, repeat)
            self.record(f'new-{repeat}', 35, repeat, self.log(f'new-{repeat}', 35, [skill(MAINTENANCE)]),
                        conditions=dict(CONDITIONS, skills='beef'))
        report = self.report(1, '--case', '35')
        self.assertEqual({group['conditions']['skills']: group['selection'] for group in report['groups']},
                         {'f00d': {'match': 0, 'mismatch': 3, 'unknown': 0},
                          'beef': {'match': 3, 'mismatch': 0, 'unknown': 0}})
        self.assertEqual(report['differing_conditions'], ['skills'])

    def test_answers_are_judged_apart_from_selection(self):
        self.run_session('wrong-skill', 40, 1, [skill(MAINTENANCE)])
        self.run_session('right-skill', 40, 2)
        self.record('no-log', 40, 3, None)
        sheet = self.cli('--case', '40', '--sheet')
        self.assertEqual(sheet.returncode, 0, sheet.stderr)
        rows = {row['run']: row for row in map(json.loads, sheet.stdout.splitlines())}
        self.assertEqual(set(rows), {'wrong-skill', 'right-skill'})
        self.assertEqual(set(rows['right-skill']), {'run', 'prompt', 'answer', 'expectations'})
        for row in rows['wrong-skill']['expectations']:
            row.update(passed=True, evidence=ANSWER)
        rows['right-skill']['expectations'][0].update(passed=False, evidence='시각 고정이 없음')
        group = self.report(1, '--case', '40', '--judgments', self.judge(*rows.values()))['groups'][0]
        self.assertEqual(group['selection'], {'match': 1, 'mismatch': 1, 'unknown': 1})
        size = len(CASES[40]['criteria'])
        self.assertEqual(group['answers'], {'passed': size, 'failed': 1, 'unjudged': 2 * size - 1})

    def test_unusable_judgments_stay_unjudged(self):
        for repeat in (1, 2, 3):
            self.run_session(f'r{repeat}', 40, repeat)
        text = CASES[40]['criteria'][0]
        verdict = {'text': text, 'passed': True, 'evidence': '근거'}
        report = self.report(2, '--case', '40', '--judgments', self.judge(
            {'run': 'r1', 'expectations': [dict(verdict, evidence='')]},
            {'run': 'r2', 'expectations': [verdict]}, {'run': 'r2', 'expectations': [verdict]},
            {'run': 'r3', 'answer': '다른 답변', 'expectations': [verdict]},
            {'run': 'nobody', 'expectations': [verdict]}))
        self.assertEqual([row['run'] for row in report['invalid']], ['r1', 'r2', 'r2', 'r3', 'nobody'])
        self.assertEqual(report['groups'][0]['answers'],
                         {'passed': 0, 'failed': 0, 'unjudged': 3 * len(CASES[40]['criteria'])})

    def test_claude_log_reads(self):
        rows = [
            {'type': 'user', 'sessionId': 's1', 'message': {'role': 'user', 'content': CASES[35]['prompt']}},
            {'type': 'assistant', 'message': {'role': 'assistant', 'model': 'model-a', 'content': [
                {'type': 'tool_use', 'id': 'x', 'name': 'Skill', 'input': {'skill': MAINTENANCE}},
                {'type': 'tool_use', 'id': 'y', 'name': 'Read',
                 'input': {'file_path': f'C:\\work\\.claude\\skills\\{PROPERTY}\\SKILL.md'}}]}},
            {'type': 'user', 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'x', 'content': 'ok'},
                {'type': 'tool_result', 'tool_use_id': 'y', 'content': 'ok'}]}},
            {'type': 'assistant', 'message': {'role': 'assistant', 'model': 'model-a',
                                              'content': [{'type': 'text', 'text': ANSWER}]}}]
        (self.folder / 'claude.jsonl').write_text('\n'.join(map(json.dumps, rows)), encoding='utf-8')
        self.record('claude', 35, 1, 'claude.jsonl')
        run = self.runs(self.report(1, '--case', '35'))['claude']
        self.assertEqual((run['extra'], run['missing'], run['unconfirmed']), ([PROPERTY], [], []))

    def test_prompts_do_not_reveal_the_rubric(self):
        proc = subprocess.run([sys.executable, '-B', SCRIPT, '--prompts', '--case', '35', '39'], capture_output=True,
                              text=True, encoding='utf-8', env=dict(os.environ, PYTHONUTF8='1'), timeout=60)
        rows = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([(row['case'], row['repeat']) for row in rows],
                         [(35, 1), (39, 1), (35, 2), (39, 2), (35, 3), (39, 3)])
        self.assertEqual({frozenset(row) for row in rows}, {frozenset({'case', 'repeat', 'prompt'})})


if __name__ == '__main__':
    unittest.main()
