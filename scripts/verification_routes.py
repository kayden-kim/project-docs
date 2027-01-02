# /// script
# requires-python = ">=3.11"
# ///
"""Score which verification skills independent sessions really read, and judged answers, separately.

  --prompts [--case N ...]            one JSON line per session to run: case, repeat, prompt. Nothing else
                                      about the case is printed. Deliver only `prompt`.
  --fingerprint PATH ...              SHA-256 of the files and folders that decide selection (skills, AGENTS.md)
  RUNS.jsonl ... --sheet              answers with empty verdicts for a judge. Selection is not shown.
  RUNS.jsonl ... [--judgments FILE.jsonl] [--case N ...]      score; reads only

RUNS, one line per session:
  {"run":"c28-r1", "case":28, "repeat":1, "given":[], "trace":"c28-r1.jsonl",
   "conditions":{"model":"provider/name", "tool":"omp 19.9.0", "skills":"<fingerprint>"}}
`given` names what the session received besides the prompt: "skill" (name or text), "rubric", "reference".
`conditions` may have more keys, such as effort or a fixed wrapper text. Different conditions are never summed.
`trace` is the untouched session log, relative to RUNS, or null when it was lost. Reads come from it alone;
there is no field to claim them. Rendered transcripts shorten calls, so they are not accepted. Known logs are
omp and Claude Code session JSONL. Convert other logs to lines of
  {"message":{"role":"user"|"assistant", "model":..., "content":[BLOCK, ...]}}
with the blocks {"type":"text","text":...}, {"type":"tool_use","id":...,"name":"read","input":{"path":...}}
and {"type":"tool_result","tool_use_id":...,"is_error":...}.

JUDGMENTS, one line per run, is the filled sheet:
  {"run":"c28-r1", "expectations":[{"text":"<criterion>", "passed":true, "evidence":"<quote or reason>"}]}
`passed` null or an absent criterion is unjudged. A kept `answer` must equal the one in the log.

Selection of a run:
  match      a complete log shows exactly the expected verification skills
  mismatch   `extra` was read without need, or a complete log shows that `missing` was not read
  unknown    the log is absent or cut off, a read has no result, or a shell command or subagent may have read a
             skill (`unconfirmed`). Neither a success nor a failure.
Other skills are not scored. A run that saw the rubric or was told a skill is `excluded`. Invalid and duplicate
records are listed in `invalid` and none of the duplicates is counted. `missing_runs` are sessions not recorded.

Exit code: 1 for a confirmed mismatch or failed criterion, otherwise 2 when anything is invalid, missing,
unknown or unjudged, otherwise 0. The report goes to stdout.
"""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import sys


ROUTES = Path(__file__).resolve().parents[1] / 'tests/verification_routes.json'
FIELDS = {'run', 'case', 'repeat', 'given', 'trace', 'conditions'}
GIVEN = {'skill', 'rubric', 'reference'}
SKILL = re.compile(r'skill://([\w-]+)(?:/SKILL\.md)?(?![\w/\\-])|skills[\\/]+([\w-]+)[\\/]+SKILL\.md', re.I)
SKILL_PART = re.compile(r'skill://[\w-]+/[\w./-]+', re.I)
# A skill file whose name is not written out: a wildcard, a bare SKILL.md or a listing.
UNNAMED = re.compile(r'skill://|SKILL\.md|skills[\\/]+[^\s"\']*[*?{\[]', re.I)
REMINDER = re.compile(r'<system-reminder>.*?</system-reminder>', re.S)


class Invalid(ValueError):
    """The record cannot be counted at all, unlike a valid record whose reads are unknown."""


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in ('i', 'description'):
                yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def blocks(message):
    content = message.get('content')
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    return [block for block in content or [] if isinstance(block, dict)]


def spoken(message):
    return '\n'.join(block['text'] for block in blocks(message)
                     if block.get('type') == 'text' and isinstance(block.get('text'), str))


def observe(path, skills):
    """What the session log proves, without the expected answer."""
    data = path.read_bytes()
    rows, reasons = [], []
    # Not splitlines(): JSON strings may hold U+2028.
    for line in data.decode('utf-8-sig', 'replace').split('\n'):
        if line.strip():
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                rows.append(row)
            else:
                reasons.append('읽을 수 없는 줄이 있음')
    session = next((row['id'] for row in rows if row.get('type') == 'session' and row.get('id')), None)
    session = session or next((row['sessionId'] for row in rows if row.get('sessionId')), None)
    messages = [row['message'] for row in rows
                if isinstance(row.get('message'), dict) and not row.get('isSidechain')]
    opening, models, calls, results, started = [], set(), [], {}, False
    for message in messages:
        role = message.get('role')
        if role == 'assistant':
            started = True
            if message.get('model') not in (None, '<synthetic>'):
                models.add(message['model'])
        elif role == 'user' and not started:
            opening.append(spoken(message))
        if role == 'toolResult':
            results[message.get('toolCallId')] = not message.get('isError')
        for block in blocks(message):
            if block.get('type') in ('toolCall', 'tool_use'):
                calls.append(block)
            elif block.get('type') == 'tool_result':
                results[block.get('tool_use_id')] = not block.get('is_error')

    confirmed, unconfirmed = set(), set()
    for call in calls:
        tool = str(call.get('name', '')).strip('_').lower()
        arguments = call.get('arguments', call.get('input'))
        succeeded = results.get(call.get('id'))
        if tool in ('task', 'agent'):
            reasons.append('하위 에이전트의 읽기는 이 기록에 없음')
        if tool == 'glob':
            continue
        text = '\n'.join(strings(arguments))
        if tool == 'skill':
            named, unnamed = {str((arguments or {}).get('skill', '')).rpartition(':')[2]}, False
        else:
            named = {(a or b).lower() for a, b in SKILL.findall(text)}
            unnamed = UNNAMED.search(SKILL_PART.sub('', SKILL.sub('', text)))
        if tool in ('read', 'view', 'read_file', 'skill'):
            if succeeded is False:
                continue
            (confirmed if succeeded else unconfirmed).update(named & skills)
        else:
            unconfirmed |= named & skills
        if unnamed:
            unconfirmed |= skills
    unconfirmed -= confirmed

    final = messages[-1] if messages else {}
    answer = spoken(final) if final.get('role') == 'assistant' else ''
    stop = final.get('stopReason', final.get('stop_reason'))
    if (not answer.strip() or stop in ('error', 'aborted', 'length', 'max_tokens')
            or any(block.get('type') in ('toolCall', 'tool_use') for block in blocks(final))):
        reasons.append('최종 답변까지 기록되지 않음')
    shown = '\n'.join(text for row in rows
                      if not (isinstance(row.get('message'), dict) and row['message'].get('role') == 'assistant')
                      for text in strings(row))
    return {'identity': session or hashlib.sha256(data).hexdigest(), 'opening': '\n'.join(opening),
            'models': models, 'confirmed': confirmed, 'unconfirmed': unconfirmed, 'answer': answer,
            'shown': shown, 'reasons': list(dict.fromkeys(reasons))}


def lines(path, invalid):
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').split('\n'), 1):
        if line.strip():
            source = f'{path}:{number}'
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise Invalid('JSON 객체가 아님')
                yield source, record
            except ValueError as error:
                invalid.append({'source': source, 'reason': str(error)})


def filled(value):
    return isinstance(value, str) and bool(value.strip())


def read_run(record, path, cases, skills):
    """Validate one record against its log. Raises Invalid; unknown reads are kept as reasons."""
    if set(record) != FIELDS:
        raise Invalid(f'필드가 다름: {sorted(set(record) ^ FIELDS)}. 읽은 스킬은 적지 않고 trace에서 확인함')
    if not filled(record['run']) or type(record['case']) is not int or record['case'] not in cases:
        raise Invalid('run 또는 case를 확인할 수 없음')
    if type(record['repeat']) is not int or record['repeat'] < 1:
        raise Invalid('repeat는 1 이상의 정수')
    given = record['given']
    if not isinstance(given, list) or not all(isinstance(item, str) and item in GIVEN for item in given):
        raise Invalid(f'given은 {sorted(GIVEN)}의 배열. 없으면 []')
    conditions = record['conditions']
    if not isinstance(conditions, dict) or not all(filled(conditions.get(key)) for key in ('model', 'tool', 'skills')) \
            or any(value is None for value in conditions.values()):
        raise Invalid('conditions의 model·tool·skills 또는 추가 조건을 알 수 없음')
    if record['trace'] is not None and not filled(record['trace']):
        raise Invalid('trace는 파일 경로 또는 null')

    case = cases[record['case']]
    seen = None
    reasons = ['호출 기록 없음']
    if record['trace'] is not None:
        try:
            seen = observe(path.parent / record['trace'], skills)
            reasons = seen['reasons']
        except OSError:
            reasons = ['호출 기록 파일을 읽을 수 없음']
    exposed = set(given)
    if seen:
        if not seen['opening']:
            reasons.append('전달한 요청이 기록에 없음')
        elif case['prompt'] not in seen['opening']:
            raise Invalid('기록의 첫 요청이 이 과제의 prompt와 다름')
        if seen['models'] and seen['models'] != {conditions['model'].rpartition('/')[2]} \
                and seen['models'] != {conditions['model']}:
            raise Invalid(f'기록의 모델이 conditions와 다름: {sorted(seen["models"])}')
        if any(criterion in seen['shown'] for criterion in case['criteria']):
            exposed.add('rubric')
        wrapper = REMINDER.sub('', seen['opening'].replace(case['prompt'], ''))
        if any(skill in wrapper for skill in skills):
            exposed.add('skill')
    return dict(record, seen=seen, reasons=reasons, exposed=sorted(exposed))


def load_runs(paths, cases, skills, selected):
    """Countable runs, excluded runs, rejected records and every run ID that was mentioned."""
    invalid, excluded, runs, mentioned = [], [], [], set()
    for path in paths:
        for source, record in lines(path, invalid):
            if filled(record.get('run')):
                mentioned.add(record['run'])
            if type(record.get('case')) is int and record['case'] in cases and record['case'] not in selected:
                continue
            try:
                runs.append(dict(read_run(record, path, cases, skills), source=source))
            except Invalid as error:
                invalid.append({'source': source, 'run': record.get('run'), 'reason': str(error)})

    def reject_repeated(runs, key, reason):
        counts = Counter(key(run) for run in runs)
        kept = []
        for run in runs:
            if key(run) is not None and counts[key(run)] > 1:
                invalid.append({'source': run['source'], 'run': run['run'], 'reason': reason})
            else:
                kept.append(run)
        return kept

    runs = reject_repeated(runs, lambda run: run['run'], '같은 run이 중복됨')
    runs = reject_repeated(runs, lambda run: run['seen'] and run['seen']['identity'],
                           '같은 세션 기록을 여러 실행에 사용함. 독립된 반복이 아님')
    # An exposed run does not occupy its repeat, so a clean session can replace it.
    for run in runs:
        if run['exposed']:
            excluded.append({'run': run['run'], 'case': run['case'], 'repeat': run['repeat'],
                             'given': run['exposed']})
    runs = reject_repeated([run for run in runs if not run['exposed']],
                           lambda run: (condition_key(run), run['case'], run['repeat']),
                           '같은 조건·과제·회차가 중복됨')
    return runs, excluded, invalid, mentioned


def condition_key(run):
    return json.dumps(run['conditions'], sort_keys=True, ensure_ascii=False)


def select(expected, run):
    seen = run['seen'] or {'confirmed': set(), 'unconfirmed': set()}
    extra = seen['confirmed'] - expected
    # Only a complete log can show that something was not read.
    missing = set() if run['reasons'] else expected - seen['confirmed'] - seen['unconfirmed']
    if extra or missing:
        verdict = 'mismatch'
    elif run['reasons'] or seen['unconfirmed']:
        verdict = 'unknown'
    else:
        verdict = 'match'
    return {'run': run['run'], 'repeat': run['repeat'], 'selection': verdict, 'extra': sorted(extra),
            'missing': sorted(missing), 'unconfirmed': sorted(seen['unconfirmed']), 'reasons': run['reasons']}


def load_judgments(path, runs, mentioned, cases, invalid):
    """Verdicts by run and criterion. A repeated run or criterion has no usable verdict."""
    known = {run['run']: run for run in runs}
    records = list(lines(path, invalid))
    counts = Counter(record['run'] for _, record in records if filled(record.get('run')))
    judged = {}
    for source, record in records:
        name = record.get('run')
        try:
            if not filled(name) or name not in mentioned:
                raise Invalid('실행 기록에 없는 run')
            if counts[name] > 1:
                raise Invalid('같은 run의 채점이 중복됨')
            if name not in known:
                continue
            run = known[name]
            if run['seen'] and record.get('answer', run['seen']['answer']) != run['seen']['answer']:
                raise Invalid('채점한 답변이 세션 기록과 다름')
            rows = record.get('expectations')
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise Invalid('expectations 배열이 없음')
            texts = [row.get('text') for row in rows]
            if any(text not in cases[run['case']]['criteria'] for text in texts) or \
                    any(texts.count(text) > 1 for text in texts):
                raise Invalid('과제에 없거나 중복된 채점 기준')
            for row in rows:
                if not isinstance(row.get('passed'), (bool, type(None))):
                    raise Invalid('passed는 true·false·null')
                if row.get('passed') is not None and not filled(row.get('evidence')):
                    raise Invalid('판정 근거가 없음')
            judged[name] = {row['text']: row for row in rows if row.get('passed') is not None}
        except Invalid as error:
            invalid.append({'source': source, 'run': name, 'reason': str(error)})
    return judged


def score(routes, selected, runs, judged):
    groups = {}
    for run in runs:
        groups.setdefault(condition_key(run), []).append(run)
    report = []
    for members in groups.values():
        rows, total, answers = [], Counter(match=0, mismatch=0, unknown=0), Counter(passed=0, failed=0, unjudged=0)
        for number in selected:
            case = routes['cases'][number]
            tally, results = Counter(match=0, mismatch=0, unknown=0), []
            for run in sorted((run for run in members if run['case'] == number), key=lambda run: run['repeat']):
                result = select(set(case['skills']), run)
                tally[result['selection']] += 1
                if judged is not None:
                    verdicts = judged.get(run['run'], {})
                    failed = [verdicts[text] for text in case['criteria'] if text in verdicts
                              and not verdicts[text]['passed']]
                    count = {'passed': len(verdicts) - len(failed), 'failed': len(failed),
                             'unjudged': len(case['criteria']) - len(verdicts)}
                    answers.update(count)
                    result['answer'] = dict(count, failures=[{'text': row['text'], 'evidence': row['evidence']}
                                                             for row in failed])
                results.append(result)
            total.update(tally)
            if results:
                rows.append({'case': number, 'expected': case['skills'], **tally, 'runs': results})
        present = {(run['case'], run['repeat']) for run in members}
        report.append({'conditions': members[0]['conditions'], 'selection': dict(total),
                       'answers': None if judged is None else dict(answers),
                       'missing_runs': [{'case': number, 'repeat': repeat} for number in selected
                                        for repeat in range(1, routes['repetitions'] + 1)
                                        if (number, repeat) not in present],
                       'cases': rows})
    return report


def fingerprint(paths):
    """Names are relative to each argument, so a snapshot with the same content has the same value."""
    digest = hashlib.sha256()
    for path in paths:
        files = [path]
        if path.is_dir():
            files = sorted((Path(folder) / name for folder, folders, names in os.walk(path)
                            if '__pycache__' not in Path(folder).parts for name in names),
                           key=lambda file: file.relative_to(path).as_posix())
        for file in files:
            name = file.relative_to(path).as_posix() if path.is_dir() else file.name
            content = file.read_bytes()
            digest.update(f'{name}\0{len(content)}\0'.encode())
            digest.update(content)
    return digest.hexdigest()


def load_routes():
    data = json.loads(ROUTES.read_bytes())
    cases = {case['id']: case for case in data['evals']}
    if len(cases) != len(data['evals']):
        raise ValueError('평가 입력의 과제 ID가 중복됩니다')
    return {'repetitions': data['repetitions'], 'cases': cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs', nargs='*', type=Path, help='실행 기록 JSONL')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prompts', action='store_true', help='독립 세션에 전달할 요청만 출력')
    mode.add_argument('--fingerprint', nargs='+', type=Path, metavar='PATH', help='스킬·지침 구성의 지문')
    mode.add_argument('--sheet', action='store_true', help='선택 결과를 뺀 답변 채점표 출력')
    mode.add_argument('--judgments', type=Path, help='채운 채점표 JSONL')
    parser.add_argument('--case', nargs='+', type=int, metavar='N', help='이 과제만 다룸')
    args = parser.parse_args()
    if bool(args.runs) == bool(args.prompts or args.fingerprint):
        parser.error('실행 기록, --prompts, --fingerprint 중 하나를 지정합니다')
    try:
        if args.fingerprint:
            print(fingerprint(args.fingerprint))
            return 0
        routes = load_routes()
        cases = routes['cases']
        selected = list(dict.fromkeys(args.case or cases))
        if not set(selected) <= set(cases):
            parser.error(f'없는 과제: {sorted(set(selected) - set(cases))}')
        if args.prompts:
            for repeat in range(1, routes['repetitions'] + 1):
                for number in selected:
                    print(json.dumps({'case': number, 'repeat': repeat, 'prompt': cases[number]['prompt']},
                                     ensure_ascii=False))
            return 0
        skills = {skill for case in cases.values() for skill in case['skills']}
        runs, excluded, invalid, mentioned = load_runs(args.runs, cases, skills, selected)
        if args.sheet:
            for run in runs:
                if run['seen'] and run['seen']['answer'].strip():
                    case = cases[run['case']]
                    print(json.dumps({'run': run['run'], 'prompt': case['prompt'], 'answer': run['seen']['answer'],
                                      'expectations': [{'text': text, 'passed': None, 'evidence': ''}
                                                       for text in case['criteria']]}, ensure_ascii=False))
                else:
                    print(f'verification-routes: 답변 기록 없음: {run["run"]}', file=sys.stderr)
            for row in invalid:
                print(f'verification-routes: {row["source"]}: {row["reason"]}', file=sys.stderr)
            return 2 if invalid else 0
        judged = load_judgments(args.judgments, runs, mentioned, cases, invalid) if args.judgments else None
        groups = score(routes, selected, runs, judged)
    except (OSError, ValueError, KeyError) as error:
        print(f'verification-routes: {error}', file=sys.stderr)
        return 2
    keys = sorted({key for group in groups for key in group['conditions']})
    print(json.dumps({
        'routes_sha256': hashlib.sha256(ROUTES.read_bytes()).hexdigest(),
        'repetitions': routes['repetitions'],
        'groups': groups,
        'differing_conditions': [key for key in keys if len({json.dumps(group['conditions'].get(key), sort_keys=True)
                                                             for group in groups}) > 1],
        'excluded': excluded, 'invalid': invalid,
    }, ensure_ascii=False, indent=2))
    if any(group['selection']['mismatch'] or (group['answers'] or {}).get('failed') for group in groups):
        return 1
    return 2 if invalid or not groups or any(
        group['selection']['unknown'] or group['missing_runs'] or (group['answers'] or {}).get('unjudged')
        for group in groups) else 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
