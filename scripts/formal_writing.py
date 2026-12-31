# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.25.1"]
# ///
"""Grade reviewed verification code on the template's point-credit example, not on product data."""

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import traceback


ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / 'tests/verification_writing.json'
# Each implementation defect changes one observable effect, not the submitted test.
FAULTS = {
    'concurrent-overwrite': ('WHERE points = ?1', 'WHERE ?1 IS NOT NULL'),
    'retry-forgotten': ('return None if stored else points', 'return points'),
    'close-loses-balance': ('self.db.close()', 'self.db.execute("UPDATE balance SET points = 0")\n        self.db.close()'),
    'phantom-request': ('self.db.close()', '''self.db.execute("INSERT OR IGNORE INTO applied VALUES ('phantom')")
        self.db.close()'''),
}


def changed(original, old, new):
    if original.count(old) != 1:
        raise ValueError(f'변형을 적용할 원본이 바뀌었습니다: {old}')
    return original.replace(old, new)


def code_only(source):
    """Python source without docstrings and comment lines, which would coach the submission."""
    explained = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(node) is not None:
            explained.update(range(node.body[0].lineno, node.body[0].end_lineno + 1))
    return '\n'.join(line for number, line in enumerate(source.splitlines(), 1)
                     if number not in explained and not line.lstrip().startswith('#'))


def exercise():
    """Child process only. Witness real calls, not a count claimed by the submitted check."""
    base = runpy.run_path('point_credit.py')['Worker']
    schedules, live, events, reached = {}, set(), [], set()

    class Observed(base):
        def __init__(self, path):
            self.path = Path(path).resolve()
            self.number = len(events)
            super().__init__(path)
            if self.path not in schedules:
                schedules[self.path] = {'reads': {}, 'writes': [], 'replay': set(), 'stale': False,
                                        'balance': 0, 'values': set()}
            self.record = schedules[self.path]
            self.restarted = bool(self.record['writes']) and not any(w.path == self.path for w in live)
            live.add(self)
            events.append(['open', self.number, self.restarted])

        def read(self, request):
            value = super().read(request)
            events.append(['read', self.number, request, value])
            self.record['values'].add(value)
            if not self.record['writes'] and value == 0:
                self.record['reads'][request] = self.number
            if request in self.record['writes']:
                if value is not None:
                    reached.add('retry-forgotten')
                elif self.restarted:
                    self.record['replay'].add(request)
            return value

        def write(self, request, seen):
            ok = super().write(request, seen)
            events.append(['write', self.number, request, seen, ok])
            row = self.record
            # A save from an outdated balance was accepted, whatever keys and connections were used.
            if ok and request not in row['writes'] and seen in row['values'] and seen != row['balance']:
                reached.add('concurrent-overwrite')
            if (len(row['writes']) == 1 and request not in row['writes'] and seen == 0
                    and row['reads'].get(request) == self.number
                    and row['reads'].get(row['writes'][0]) not in (None, self.number)):
                row['stale'] = not ok
            if ok:
                row['writes'].append(request)
                row['balance'] = seen + 1
            return ok

        def close(self):
            super().close()
            live.discard(self)
            events.append(['close', self.number])
            if self.record['writes']:
                db = sqlite3.connect(self.path)
                try:
                    if db.execute('SELECT points FROM balance').fetchone() == (0,):
                        reached.add('close-loses-balance')
                    if db.execute("SELECT request FROM applied WHERE request='phantom'").fetchone():
                        reached.add('phantom-request')
                finally:
                    db.close()

    verify = runpy.run_path('candidate.py')['verify']
    directory = Path('data').resolve()
    directory.mkdir()
    failure = None
    try:
        verify(Observed, directory)
    except AssertionError as exc:
        # A caught import, SQL or application error wrapped as an assertion is not a detection.
        cause = exc
        while isinstance(cause, AssertionError):
            cause = cause.__cause__ or cause.__context__
        if cause is not None:
            raise
        traceback.print_exc()
        failure = str(exc)
    orders = {tuple(row['writes']) for row in schedules.values()
              if row['stale'] and row['replay'] == {'a', 'b'}}
    result = dict(failure=failure, reached=sorted(reached), events=events, closed=not live,
                  both_orders={('a', 'b'), ('b', 'a')} <= orders,
                  stored=any(row['writes'] for row in schedules.values()))
    Path('observations.json').write_text(json.dumps(result), encoding='utf-8')


def run(directory, argv, env, log):
    with log.open('xb') as stream:
        proc = subprocess.run(argv, cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                              stderr=subprocess.STDOUT, timeout=45)
    return proc.returncode


def evaluate_python(original, candidate, folder, env, discovery):
    for name, edit in [('normal', None), *FAULTS.items()]:
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            root = Path(tmp)
            (root / 'point_credit.py').write_text(changed(original, *edit) if edit else original, encoding='utf-8')
            (root / 'candidate.py').write_bytes(candidate)
            log = folder / f'{name}.log'
            status = run(root, [sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--worker'], env, log)
            observations = root / 'observations.json'
            if status or not observations.exists():
                yield name, False, f'시험 실행 오류: {log.name}'
                if not edit:
                    return
                continue
            data = json.loads(observations.read_bytes())
            observations.replace(folder / f'{name}.json')
            if not edit:
                # Discovery prescribes no keys or schedule; the faults decide what the check tells apart.
                covered, label = ((data['stored'], '실제 적립') if discovery else
                                  (data['both_orders'], '두 저장 순서·오래된 쓰기 거절·재시작 후 재시도'))
                ok = data['failure'] is None and covered and data['closed']
                yield name, ok, f'{label}: {covered}, 연결 정리: {data["closed"]}'
                if not ok:
                    return
            else:
                # Detailed tasks require a trace in the assertion. Discovery permits a bare assert.
                asserted = data['failure'] is not None if discovery else bool(data['failure'])
                ok = name in data['reached'] and asserted and data['closed']
                yield name, ok, f'위반 관찰: {data["reached"]}, 단언: {data["failure"]!r}, 연결 정리: {data["closed"]}'


def evaluate_model(prefix, candidate, folder, env, discovery):
    from test_formal_recovery import CONFIG, DEFECTS, INVARIANTS, NATIVE, REACH, java

    env.update(JAVA=java(), FORMAL_CHECK_ID='credit/safety', FORMAL_COLLECT_PREDICATES='1')
    config, invariants = (ROOT / CONFIG).read_text(encoding='utf-8'), INVARIANTS
    if discovery:
        # The submission names its own invariants; only their conjunction has a fixed name.
        invariants = ['Safety']
        config = changed(config, 'INVARIANTS NoLostUpdate NoDoubleApply AckedSurvives', 'INVARIANT Safety')
    for name, defect in [('normal', None), *DEFECTS.items()]:
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            root = Path(tmp)
            result, workload = root / 'result.json', root / 'workload.json'
            env.update(FORMAL_RESULT=str(result), FORMAL_WORKLOAD=str(workload))
            model = changed(prefix, defect[1], defect[2]) if defect else prefix
            (root / 'PointCredit.tla').write_bytes(model.encode() + candidate)
            (root / 'PointCredit.cfg').write_text(config, encoding='utf-8')
            args = [sys.executable, '-I', '-B', str(NATIVE / 'tlc_check.py'), 'PointCredit.tla', 'PointCredit.cfg']
            for key, value in REACH.items():
                args.extend(['--reach', f'{key}={value}'])
            status = run(root, args, env, folder / f'{name}.log')
            item = json.loads(result.read_bytes())
            if not defect:
                stats = json.loads(workload.read_bytes()) if workload.exists() else {}
                ok = (status == 0 and item['status'] == 'passed'
                      and set(invariants) <= set(stats.get('checked_predicates', []))
                      and all(stats.get('state_hits', {}).get(key, 0) > 0 for key in REACH))
                yield name, ok, f'{item["status"]}: {stats}'
                if not ok:
                    return
            else:
                replay = item.get('replay', '')
                # The normal model satisfies Safety and only the defect differs, so the defect causes any
                # violation. Requiring one schedule would reject invariants that fail earlier or elsewhere.
                invariant, passed_through = ('Safety', ()) if discovery else (defect[3], defect[4])
                violated = f'Invariant {invariant} is violated'
                ok = (status == 1 and item['status'] == 'failed' and violated in replay
                      and all(re.search(pattern, replay) for pattern in passed_through))
                yield name, ok, f'{item["status"]}, 기대 위반과 경로: {violated}, {name}.log'


def grade(task, discovery, prompt, source, directory):
    from test_formal_recovery import DEFECTS

    design = 'until' in task
    evaluate = evaluate_model if design else evaluate_python
    candidate = (directory / 'outputs' / task['output']).read_bytes()
    logs = directory / 'evidence'
    logs.mkdir()
    env = {k: os.environ[k] for k in ('PATH', 'SystemRoot', 'HOME', 'USERPROFILE', 'TLA2TOOLS', 'LANG') if k in os.environ}
    env.update(TMPDIR=str(logs), TEMP=str(logs), TMP=str(logs), PYTHONUTF8='1')
    rows = {}
    try:
        for name, passed, evidence in evaluate(source, candidate, logs, env, discovery):
            rows[name] = (passed, evidence)
    except subprocess.TimeoutExpired as exc:
        print(f'시간 초과: {exc}', file=sys.stderr)
    expectations = []
    for name in ['normal', *(DEFECTS if design else FAULTS)]:
        passed, evidence = rows.get(name, (False, '미실행: 선행 검사 실패 또는 시간 초과'))
        expectations.append(dict(text=name, passed=passed, evidence=evidence))
    passed = sum(entry['passed'] for entry in expectations)
    total = len(expectations)
    condition = 'discovery' if discovery else 'detailed'
    result = dict(skill=task['skill'], task=task['id'], condition=condition,
                  prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                  candidate_sha256=hashlib.sha256(candidate).hexdigest(),
                  expectations=expectations, summary=dict(passed=passed, failed=total-passed, total=total,
                                                        pass_rate=passed/total))
    with (directory / 'grading.json').open('x', encoding='utf-8') as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    print(f"{task['skill']} · {condition} · {directory}: {passed}/{total}")
    return int(passed != total)


def main():
    tasks = json.loads(TASKS.read_bytes())['evals']
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('skill', choices=[task['skill'] for task in tasks])
    parser.add_argument('--discovery', action='store_true',
                        help='성질·순서·채점 기준 없이 목표와 입출력 계약만 주는 요청. 그 응답을 채점할 때도 지정')
    parser.add_argument('--grade', type=Path, help='검토한 코드가 outputs/ 아래에 있는 새 실행 폴더. 생략하면 요청만 출력')
    args = parser.parse_args()
    task = next(task for task in tasks if task['skill'] == args.skill)
    try:
        text = (ROOT / task['file']).read_text(encoding='utf-8')
        if 'until' in task:
            if text.count(task['until']) != 1:
                raise ValueError('평가용 모델의 입력 범위를 확인할 수 없습니다')
            text = text.partition(task['until'])[0]
        if args.discovery:
            shown = re.sub(r'[ \t]*\\\*.*', '', text) if 'until' in task else code_only(text)
            prompt = task['discovery'] + '\n\n' + shown
        else:
            prompt = task['prompt'] + '\n\n' + text
        if args.grade is None:
            print(prompt)
            return 0
        return grade(task, args.discovery, prompt, text, args.grade.resolve())
    except (OSError, ValueError, AssertionError) as error:
        print(f'formal-writing: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    if sys.argv[1:] == ['--worker']:
        exercise()
    else:
        sys.exit(main())
