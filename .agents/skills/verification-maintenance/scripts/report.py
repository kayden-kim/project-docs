"""Render one verification optimization comparison without running the tests."""

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import sys


DECISIONS = {'keep': '채택', 'revert': '기각', 'defer': '보류'}
GOALS = {'speed': '실행 시간 단축', 'simplify': '검사 간소화'}


def unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'중복된 비교 항목: {key}')
        data[key] = value
    return data


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('비어 있지 않은 설명이 필요합니다.')
    return value.strip().replace('|', r'\|').replace('\n', ' ')


def mappings(items):
    if not isinstance(items, dict):
        raise ValueError('검사 대응은 ID와 근거를 담은 객체여야 합니다.')
    return unique_keys((text(key), text(value)) for key, value in items.items())


def snapshot(root, data):
    if data is None:
        return None
    row = {k: text(data[k]) for k in ('revision', 'command', 'conditions')}
    row['base'] = text(data['base']) if 'base' in data else None
    for key in ('passed', 'failed', 'skipped'):
        if type(data[key]) is not int or data[key] < 0:
            raise ValueError(f'{key}: 0 이상의 정수가 필요합니다.')
        row[key] = data[key]
    times = data['wall_ms']
    if not isinstance(times, list) or any(type(t) is not int or t <= 0 for t in times):
        raise ValueError('wall_ms: 양의 정수(밀리초) 배열이 필요합니다.')
    row['times'] = times
    row['coverage'] = mappings(data['coverage'])
    path = (root / data['evidence']).resolve(strict=True)
    relative = path.relative_to(root)
    if not path.is_file() or not path.stat().st_size or relative.as_posix() in ('comparison.json', 'comparison.md'):
        raise ValueError(f'실행 근거 파일이 필요합니다: {relative}')
    row['path'] = path
    with path.open('rb') as source:
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
    row['evidence'] = f'{text(relative.as_posix())} (SHA-256: {digest})'
    return row


def render(root, data):
    goal, decision = data['goal'], data['decision']
    before, after = (snapshot(root, data[side]) for side in ('before', 'after'))
    reductions = mappings(data['reductions'])
    issues = []
    delta = None
    if not before or not after:
        issues.append('전후 실행 근거 미확보')
    else:
        if before['path'].samefile(after['path']):
            issues.append('동일한 실행 근거 파일 재사용')
        if before['conditions'] != after['conditions']:
            issues.append('비교 조건 불일치')
        if goal == 'speed':
            if not before['base'] or before['base'] != after['base']:
                issues.append('기준 버전 누락 또는 불일치')
            if before['command'] != after['command'] or before['passed'] != after['passed']:
                issues.append('명령 또는 판정 건수 불일치: 속도 비교 불가')
        if not before['coverage'] or not before['coverage'].keys() <= after['coverage'].keys():
            issues.append('기존 보장 범위 확인 불가')
        if after['passed'] < before['passed'] and not reductions:
            issues.append('줄어든 검사에 대한 대체 근거 누락')
        for label, side in [('변경 전', before), ('변경 후', after)]:
            if not side['passed'] or side['failed'] or side['skipped']:
                issues.append(f'{label} 실패·미실행 또는 통과 0건')
        a, b = before['times'], after['times']
        if not a or len(a) != len(b):
            issues.append('측정 누락 또는 회차 수 불일치')
        elif not issues:
            delta = median(b) - median(a)
            if goal == 'speed' and (len(a) < 3 or delta >= 0):
                issues.append('각 3회 이상 측정한 중앙값 단축 근거 없음')

    verdict = '보류' if issues and decision == 'keep' else DECISIONS[decision]
    lines = [f"# 검증 최적화 비교: {text(data['scope'])}", '', f'**{verdict}** · {GOALS[goal]}', '',
             f"변경: {text(data['change'])}", '', f"판단 근거: {text(data['reason'])}", '']
    if issues:
        lines += ['비교 제한: ' + ' / '.join(issues), '']
    lines += ['| 항목 | 변경 전 | 변경 후 |', '| --- | --- | --- |']
    if goal == 'speed':
        bases = [s['base'] if s and s['base'] else '미확인' for s in (before, after)]
        lines.append(f'| 공통 기준 버전 | {bases[0]} | {bases[1]} |')
    for label, field in [('버전·변경 식별자', 'revision'), ('명령', 'command'), ('환경·입력 조건', 'conditions'),
                         ('통과', 'passed'), ('실패', 'failed'), ('건너뜀', 'skipped'), ('원본', 'evidence')]:
        values = [s[field] if s else '미확인' for s in (before, after)]
        lines.append(f'| {label} | {values[0]} | {values[1]} |')
    timings = []
    for side in (before, after):
        t = side['times'] if side else []
        timings.append(f'{median(t):g} ({min(t)}–{max(t)}, {len(t)}회)' if t else '미측정')
    lines += [f'| 경과 ms 중앙값 (범위, 회차) | {timings[0]} | {timings[1]} |', '']
    if delta is not None:
        lines += [f'대상 묶음 경과 시간 변화: {delta:+g} ms ({100 * delta / median(a):+.1f}%)', '']
    left, right = [s['coverage'] if s else {} for s in (before, after)]
    lines += ['| 보장할 조건 | 변경 전 검사·관찰 결과 | 변경 후 검사·관찰 결과 |', '| --- | --- | --- |']
    for key in sorted(left.keys() | right.keys()):
        lines.append(f"| {key} | {left.get(key, '미확인')} | {right.get(key, '미확인')} |")
    if reductions:
        lines += ['', '## 삭제·축소·이관 근거', '']
        lines += [f'- {key}: {value}' for key, value in reductions.items()]
    return '\n'.join(lines) + '\n', decision == 'keep' and not issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--check', action='store_true', help='Compare the existing report without writing it.')
    args = parser.parse_args()
    root = args.directory.resolve()
    report = root / 'comparison.md'
    try:
        if report.is_symlink() or (report.exists() and report.stat().st_nlink > 1):
            raise ValueError('보고서 파일은 다른 경로와 공유할 수 없습니다.')
        data = json.loads((root / 'comparison.json').read_text(encoding='utf-8'), object_pairs_hook=unique_keys)
        content, accepted = render(root, data)
        if args.check:
            if report.read_text(encoding='utf-8') != content:
                raise ValueError('보고서가 현재 입력·실행 근거와 다릅니다.')
        else:
            report.write_text(content, encoding='utf-8')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'comparison: {exc}', file=sys.stderr)
        return 2
    print(report)
    return 0 if accepted else 1


if __name__ == '__main__':
    sys.exit(main())
