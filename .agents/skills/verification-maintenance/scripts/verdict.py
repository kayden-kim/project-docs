"""Read a maintenance journal and decide what must still match before it can be certified."""

import detection
import policy
from comparison import check_outcomes, minimum_issues, problem, summarize, validate_review
from continuity import check_continuity, check_stability, last_observed, records
from gates import expand_required, gate_issue, shared_steps
from replay import replay_issue, verify_repairs


def accepted(state):
    return [row for row in state['changes'] if row['decision'] == 'keep']


def expected(state):
    kept = accepted(state)
    return kept[-1]['target'] if kept else state['initial']


def current_plan(state):
    coverage = dict(state['plan']['coverage'])
    for change in accepted(state):
        coverage.update(change['result']['coverage'])
    return dict(state['plan'], coverage=coverage)


def regression_tests(state):
    required = {spec.get('regression', test) for row in accepted(state)
                for test, spec in row['change'].get('replays', {}).items()}
    for guard in state.get('regression_guards', {}).values():
        required.update(detection.tests(guard))
    for defect in state['analysis']['defects']:
        required.add(defect['test'])
        if replay := defect.get('replay'):
            required.add(replay['regression'])
    return required


def check_suite(state, runs):
    plan = current_plan(state)
    if issue := problem(plan, runs):
        raise ValueError(issue)
    measured = summarize(runs)
    tests = measured['cases'].keys()
    if issues := minimum_issues(plan, measured['workload'], measured['cases']):
        raise ValueError('; '.join(issues))
    if any(measured['cases'].get(test) != 'passed' for test in regression_tests(state)):
        raise ValueError('수정한 실제 결함의 회귀 검사가 빠졌습니다.')
    if any(not row['tests'] or not set(row['tests']) <= tests for row in plan['coverage'].values()):
        raise ValueError('최종 관찰 조건 누락')
    if not set(plan.get('protected', [])) <= tests:
        raise ValueError('필수 보호 시험 누락')
    check_continuity(last_observed(state), runs)
    target = expected(state)
    observed = records(state)
    check_stability(observed, target)
    if any(r['tree'] == target and not r.get('replay') and (
           r['code'] != 0 or r.get('error') or r['interruption']
           or r['side'] != 'required' and (r['reused'] or check_outcomes(plan, r, partial=r.get('mode') == 'isolated')))
           for r in observed):
        raise ValueError('같은 입력에서 첫 실패 또는 미실행을 재시도로 덮을 수 없습니다.')


def check_required(plan, gates, suite):
    steps = list(expand_required(plan))
    shared = shared_steps(plan)
    if [name for name, _ in steps if name not in shared] != [r['suite'] for r in gates]:
        raise ValueError('최종 필수 검사 누락')
    receipts = {r['suite']: r for r in [*suite, *gates]}
    for name, spec in steps:
        row = receipts[shared.get(name, name)]
        if (row['command'] != spec['command'] or row['format'] != spec.get('format')
                or name not in shared and row['kind'] != spec['kind']):
            raise ValueError(f'{name}: 필수 검사 실행 조건 변경')
        if issue := gate_issue(spec, row):
            raise ValueError(f'{name}: {issue}')
    for row in suite:
        inventory = row.get('inventory_hash')
        if inventory and not any(r.get('inventory_hash') == inventory
                                 and row['format'] in r.get('completion', {}).get('reports', {})
                                 for r in receipts.values()):
            raise ValueError(f"{row['suite']}: 같은 규칙 목록에 대한 프로젝트 완료 판정이 필요합니다.")


def check_final(state, final):
    target = expected(state)
    if final['tree'] != target:
        raise ValueError('채택한 변경과 최종 검사 입력이 다릅니다.')
    repairs = [row for row in accepted(state) if row['change']['goal'] == 'repair']
    for row in repairs:
        verify_repairs(row)
    witnesses = [item['witness'] for row in repairs for item in row['replays'] if item['side'] == 'before']
    for owner in [*accepted(state), final]:
        for proof in owner.get('rechecks', ()):
            detection.verify(state['plan'], state['regression_guards'][proof['id']], proof)
    witnesses.extend(detection.previous_replays(state))
    if witnesses != [item['witness'] for item in final['replays']]:
        raise ValueError('채택한 반례와 최종 재현 조건이 다릅니다.')
    for item in final['replays']:
        if item['run']['tree'] != target or replay_issue(item['test'], item['witness']['spec'], item['run'], 'final'):
            raise ValueError(f"{item['test']}: 최종 반례 재현 기록 불일치")
    runs = final['runs']
    suite = [r for r in runs if r['side'] == 'final']
    check_suite(state, suite)
    check_required(state['plan'], [r for r in runs if r['side'] == 'required'], suite)


def validate_final_review(state, review):
    """Review any nonempty subset of conditions. Each selected condition still requires every witness."""
    if not state['ready'] or accepted(state) or state['finals'][-1]['tree'] != state['initial']:
        raise ValueError('코드 변경 없이 최종 검사를 통과한 실행에서만 검토를 기록합니다.')
    coverage = state['plan']['coverage']
    if not isinstance(review, dict) or not review or review.keys() - coverage.keys():
        raise ValueError('계획에 있는 관찰 조건별 검토가 필요합니다.')
    validate_review({'coverage': {key: coverage[key] for key in review}}, review)


def guard_conditions(state):
    policy.guard(state)
    blocked = [r['id'] for r in state['summary']['condition_changes'] if r['blocked']]
    if blocked:
        raise ValueError('승인되지 않은 보호 조건 변경: ' + ', '.join(blocked))
