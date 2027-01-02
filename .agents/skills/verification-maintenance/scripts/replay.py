"""Tie a repair to one counterexample: the same rule, test, input and command must fail before it and pass after it.

    change['replays'] = {
        'price::shop.Cart.floor': {
            'rule': 'zero', 'input': 'tests/cases/overdraw.json', 'repro': 'charge(10, 12) returns -2',
            'violation': 'negative balance',
            'command': ['python', 'tests/replay.py', '{result}', '--case={input}', '--seed={seed}'], 'seed': 7}}

`rule` is a key of plan['coverage'] that lists the test. `input` is a file of the snapshot that the change does not
touch. `seed` and `path` (a shrink path) are optional, and the command must use exactly the tokens that have a value.
`regression` names the test that keeps the counterexample, when it is not the replayed test itself.

The report is read in the format of the suite. A property or formal suite whose report always covers every rule can
set `format` to `junit`, and `case` to the ID that the replay has in that report.
"""

import hashlib
import json
import re

from comparison import layer, propagated_failures, text
from gates import command


NEEDED = {'rule', 'input', 'command', 'repro', 'violation'}
OPTIONAL = {'seed', 'path', 'regression', 'format', 'case'}
TOKEN = re.compile(r'\{(input|seed|path)\}')


def validate_replays(plan, change):
    """Raise ValueError unless every counterexample of a repair is fixed before the first command runs."""
    if change['goal'] != 'repair':
        if 'replays' in change:
            raise ValueError('replays는 결함 수정(repair)에만 지정합니다.')
        return
    replays = change.get('replays')
    if not isinstance(replays, dict) or not replays:
        raise ValueError('결함 수정에는 실패한 검사별 재현 명세(replays)가 필요합니다.')
    for test, replay in replays.items():
        kind = layer(plan, test)
        if not isinstance(replay, dict) or not NEEDED <= replay.keys() or replay.keys() - NEEDED - OPTIONAL:
            raise ValueError(f'{test}: 재현 명세의 필수 항목은 {sorted(NEEDED)}, 선택 항목은 {sorted(OPTIONAL)}입니다.')
        if test not in plan['coverage'].get(text(replay['rule']), {}).get('tests', ()):
            raise ValueError(f"{test}: 계획의 관찰 조건에 연결된 검사가 아닙니다: {replay['rule']}")
        text(replay['violation'])
        if text(replay['input']) in change['files']:
            raise ValueError(f"{test}: 재현 입력은 수정 대상이 될 수 없습니다: {replay['input']}")
        if not isinstance(replay['repro'], str) or not replay['repro'].strip():
            raise ValueError(f'{test}: 결함 기록과 대조할 재현 설명(repro)이 필요합니다.')
        if 'seed' in replay and (type(replay['seed']) is not int or replay['seed'] < 0):
            raise ValueError(f'{test}: seed는 0 이상의 정수여야 합니다.')
        if 'path' in replay:
            text(replay['path'])
        used = {name for arg in command(replay['command']) for name in TOKEN.findall(arg)}
        given = {'input'} | replay.keys() & {'seed', 'path'}
        if used != given:
            raise ValueError(f'{test}: 재현 명령의 토큰 {sorted(used)}과 지정한 값 {sorted(given)}이 다릅니다.')
        if 'regression' in replay:
            layer(plan, replay['regression'])
        suite = plan['suites'][test.partition('::')[0]]
        if replay.get('format', suite['format']) not in (suite['format'], 'junit'):
            raise ValueError(f'{test}: 재현 결과는 기존 묶음의 형식 또는 junit이어야 합니다.')
        if 'case' in replay:
            text(replay['case'])
            if kind not in ('property', 'formal'):
                raise ValueError(f'{test}: 일반 시험은 같은 시험 ID로 재현해야 합니다.')


def _bind(test, replay, suite, sha):
    """Return the command spec of one replay and the witness that identifies it."""
    spec = {'command': [TOKEN.sub(lambda match: str(replay[match[1]]), arg) for arg in replay['command']],
            'format': replay.get('format', suite['format']),
            'violation': replay['violation'],
            'tests': [replay.get('case', test.partition('::')[2])]}
    if 'result' in suite and spec['format'] == suite['format']:
        spec['result'] = suite['result']
    witness = {'test': test, 'replay': replay, 'spec': spec, 'input_sha': sha}
    # evidence.py validates changes with this module, so its digest cannot be imported here.
    data = json.dumps(witness, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return spec, dict(witness, fingerprint=hashlib.sha256(data.encode()).hexdigest())


def replay_specs(plan, change, files):
    """List (test, spec, witness) for a validated change. Every input is checked before the first command runs.

    `files` is the snapshot of the checkout that will run the commands.
    """
    replays = change['replays']
    if missing := sorted({replay['input'] for replay in replays.values()} - files.keys()):
        raise ValueError(f'현재 입력 지문에 없는 재현 입력입니다: {missing}')
    return [(test, *_bind(test, replay, plan['suites'][test.partition('::')[0]], files[replay['input']]))
            for test, replay in replays.items()]


def replay_issue(test, spec, run, side):
    """Why this run is not the expected reproduction, or None. No other test may have run."""
    if side not in ('before', 'red', 'after', 'final'):
        raise ValueError(f'알 수 없는 재현 시점: {side}')
    fixed = (test.partition('::')[0], side, spec['command'], spec['format'])
    if (run['suite'], run['side'], run['command'], run['format']) != fixed:
        return f'{test}: 고정한 재현 명령·형식·시점과 다른 실행입니다'
    if run.get('error') or run['interruption']:
        return f"{test}: 재현 명령 미완료: {run.get('error') or run['interruption']}"
    if run['reused']:
        return f'{test}: 재현 명령이 이전 결과를 재사용했습니다'
    target, = spec['tests']
    defective = side in ('before', 'red')
    wanted = 'failed' if defective else 'passed'

    def incidental(case, status):
        if spec['format'] in ('jest', 'vitest'):  # A name filter lists the unselected tests as skipped.
            return case != target and status == 'skipped'
        # Go reports the parents of a subtest as tests of their own, with the verdict of the subtest.
        return spec['format'] == 'go' and '::' in case and target.startswith(case + '/') and status == wanted

    cases = {case: status for case, status in run['cases'].items() if not incidental(case, status)}
    if cases != {target: wanted}:
        return f'{test}: {side} 재현에는 {target}의 {wanted} 판정만 있어야 합니다. 실제 결과: {cases}'
    if defective and run.get('violations', {}).get(target) != spec['violation']:
        return f'{test}: 단독 재현에서 지정한 위반을 확인할 수 없습니다.'
    # Some build tools exit with 0 although the report holds the failure.
    if run['code'] != 0 and not (defective and run['code'] == 1):
        return f"{test}: 재현 명령의 종료 코드 {run['code']}"
    return None


def failures(batch):
    """Unidentified failures stay visible, but cannot prove a particular violation."""
    return {run['suite'] + '::' + case: run.get('violations', {}).get(case)
            for run in batch for case in run['cases'].keys() - propagated_failures(run) if run['cases'][case] == 'failed'}


def new_regressions(row):
    return {r['regression']: r['violation'] for r in row['change'].get('replays', {}).values()
            if 'regression' in r and r['regression'] not in row['result']['before']}


def verify_repairs(row):
    """Raise ValueError unless each failure of a repair was reproduced on its base and passed on its target."""
    change, result = row['change'], row['result']
    if change['goal'] != 'repair':
        return
    replays = change['replays']
    pending = result.get('outstanding', {})
    before = {t for t, status in result['before'].items() if status == 'failed'} - pending.keys()
    separate = {r['regression'] for r in replays.values() if 'regression' in r}
    if missing := sorted(before - replays.keys() - separate - set(result.get('propagated', ()))):
        raise ValueError(f'재현 명세가 없는 수정 전 실패: {missing}')
    red = row.get('red_runs', [])
    new = new_regressions(row)
    mixed = row.get('repair_kind') == 'mixed'
    if new or mixed:
        suites = {run['suite'] for run in red}
        required = {t.partition('::')[0] for t in (set(replays) | separate if mixed else new)}
        original = {t: v for t, v in result['violations'].items() if t.partition('::')[0] in suites}
        red_failures = failures(red)
        if not required <= suites or red_failures != original | new:
            raise ValueError('변경한 검증 코드가 결함 사본에서 같은 위반을 검출하지 못했습니다.')
        if any(run['tree'] != row['red_tree'] for run in red):
            raise ValueError('새 회귀 검사와 결함 사본의 입력이 다릅니다.')
    trees = {'before': row['base'], 'after': row['target']}
    if mixed:
        trees['red'] = row['red_tree']
    records = {(item['test'], item['side']): item for item in row['replays']}
    if (len(records) != len(row['replays'])
            or records.keys() != {(test, side) for test in replays for side in trees}):
        raise ValueError('검사마다 모든 재현 단계에 정확히 하나의 기록이 필요합니다.')
    for (test, side), item in records.items():
        witness, run = item['witness'], item['run']
        # The stored spec stands in for the suite, so this rebuilds the witness from the declared replay.
        if _bind(test, replays[test], witness['spec'], witness['input_sha'])[1] != witness:
            raise ValueError(f'{test}: {side} 재현 기록이 고정한 명세와 다릅니다.')
        if run.get('tree') != trees[side]:
            raise ValueError(f'{test}: {side} 재현을 실행한 입력이 비교 대상과 다릅니다.')
        if issue := replay_issue(test, witness['spec'], run, side):
            raise ValueError(issue)
    for test, replay in replays.items():
        if test not in before or result['violations'].get(test) != replay['violation']:
            raise ValueError(f'{test}: 원래 묶음에서 지정한 위반을 검출하지 못했습니다.')
        if len({records[test, side]['witness']['fingerprint'] for side in trees}) != 1:
            raise ValueError(f'{test}: 수정 전후의 재현 입력 또는 명령이 다릅니다.')
        if result['after'].get(test) != 'passed':
            raise ValueError(f'{test}: 수정 후 전체 묶음에서 통과하지 않았습니다.')
        regression = replay.get('regression', test)
        if result['after'].get(regression) != 'passed':
            raise ValueError(f'{regression}: 수정 후 회귀 검사의 통과 기록이 없습니다.')
        if regression in new:
            witnessed = red_failures.get(regression)
        else:
            witnessed = result['violations'].get(regression) if regression in before else None
        if witnessed != replay['violation']:
            raise ValueError(f'{regression}: 결함 버전에서 같은 위반을 검출한 회귀 검사가 아닙니다.')


def validate_defects(state, notes):
    """Raise ValueError unless each defect submitted as verified_in_trial owns one accepted reproduction.

    Several defects can share a test. The exact `repro` text tells them apart, also when a defect is carried over
    from an earlier run.
    """
    submitted = notes.get('defects', [])
    known = {defect['id']: defect for defect in state['analysis']['defects']}
    merged = known | {defect['id']: defect for defect in submitted}
    for defect in submitted:
        if defect['status'] != 'verified_in_trial':
            continue
        name, claim = defect['id'], (defect['test'], defect['repro'])
        if name in known and (known[name]['test'], known[name]['repro']) != claim:
            raise ValueError(f'{name}: 기록한 결함과 검사 또는 재현 설명이 다릅니다.')
        if others := [key for key, item in merged.items() if key != name and (item['test'], item['repro']) == claim]:
            raise ValueError(f'{name}: 같은 재현을 이미 다른 결함으로 기록했습니다: {others}')
        row = next((row for row in reversed(state['changes'])
                    if row['decision'] == 'keep' and row['change']['goal'] == 'repair'
                    and row['change']['replays'].get(claim[0], {}).get('repro') == claim[1]), None)
        if row is None:
            raise ValueError(f'{name}: 같은 검사와 재현 설명으로 채택한 수정이 없습니다.')
        if row.get('repair_kind') == 'tests':
            raise ValueError(f'{name}: 검증 코드만 변경해 제품 결함을 해결했다고 기록할 수 없습니다.')
        verify_repairs(row)
        witness = next(entry['witness'] for entry in row['replays'] if entry['test'] == claim[0])
        previous = known.get(name, {}).get('replay')
        if previous and previous['fingerprint'] != witness['fingerprint']:
            raise ValueError(f'{name}: 기존 결함의 재현 입력·규칙·명령과 다릅니다.')
        defect['replay'] = dict(fingerprint=witness['fingerprint'], input_sha=witness['input_sha'],
                                rule=witness['replay']['rule'], regression=witness['replay'].get('regression', claim[0]))
