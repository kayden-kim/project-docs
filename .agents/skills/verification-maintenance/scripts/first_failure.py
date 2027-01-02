"""Keep the first failure of an external CI run open until its issuer classifies it or an accepted repair refutes it.

    register(project, state, [
        {'suite': 'price', 'first': '.work/reports/nightly/first.xml', 'retry': '.work/reports/nightly/retry.xml',
         'resolutions': {'tests.test_price.test_net': 'runner defect: OPS-31, host disk failure'}},
        {'suite': 'price', 'resolutions': {'3fb1c02a9d5e7710': 'obsolete requirement: REQ-12'}}])

Only the issuer of the mandate may supply these sources. Notes, known_failures and other fields of the plan never
resolve a failure. `first` and `retry` are original reports in the format of the suite; `retry` is the later run. A
JUnit original may be a folder of XML files. `first_sha256` and `retry_sha256` pin the content that the issuer saw; a
folder has the fingerprint that lines() shows. `root` is the checkout path of the CI machine, when its reports hold
absolute paths. `resolutions` maps the test ID in the report, without the suite, to the approved classification and
its evidence. An entry without `first` resolves failures carried over from an earlier run, by the ID in their blocker.

These results stay open: a failed, error or flaky test in either report, and a test that only the retry reports. A
passing retry is shown as observed, but resolves nothing. A repair counts only when it was accepted for the same test
and for every violation that the originals name, so a failure without a named violation needs the issuer.

state['external'] = {'issued': sources, 'sources': [...], 'failures': [...], 'sha': seal}. `summary(state)` is the part
that the summary keeps, and that the next run of the scope passes to register() as `previous`.
"""

from collections import Counter
from copy import deepcopy
import re

from comparison import text
from evidence import checksum, digest
from gates import expand_required
from readers import parse_results
from replay import verify_repairs
from scope import closed, fold, paths
from verdict import accepted


LABELS = {'passed': '통과', 'failed': '실패', 'error': '오류', 'flaky': '불안정', 'skipped': '건너뜀',
          'expected_failure': '예상된 실패', 'missing': '결과 없음'}
FAILING = {'failed', 'error', 'flaky'}
SIDES = {'first': '첫 실행', 'retry': '재시도'}
PINS = {side: side + '_sha256' for side in SIDES}
FIELDS = {'suite', 'resolutions', 'root', *SIDES, *PINS.values()}
# The runner owns these folders and may write to them during the run.
OWN = ('.work/reports/verification-maintenance', '.work/verification-maintenance')


def _overlap(left, right):
    left, right = (fold(path).removesuffix('/') + '/' for path in (left, right))
    return left.startswith(right) or right.startswith(left)


def _validate(plan, sources):
    """Check the entries before any file is opened. Nothing in this run may write to an original."""
    if not isinstance(sources, list):
        raise ValueError('외부 CI 원본 목록은 배열이어야 합니다.')
    names = []
    for source in sources:
        if (not isinstance(source, dict) or source.keys() - FIELDS or 'suite' not in source
                or 'first' not in source and source.keys() != {'suite', 'resolutions'}):
            raise ValueError('외부 CI 원본: suite와 first가 필요하며 retry·resolutions·root·first_sha256·retry_sha256만 '
                             '덧붙입니다. first 없이는 이어받은 실패의 resolutions만 지정합니다.')
        text(source['suite'])
        if 'root' in source:
            text(source['root'])
        for side, pin in PINS.items():
            if pin in source and (side not in source or not re.fullmatch('[0-9a-f]{64}', text(source[pin]))):
                raise ValueError(f'외부 CI 원본: {pin}에는 {side} 원본의 소문자 SHA-256이 필요합니다.')
        if 'first' in source:
            if source['suite'] not in plan['suites']:
                raise ValueError(f"외부 CI 원본: 계획에 없는 검증 묶음입니다: {source['suite']}")
            names += [source[side] for side in SIDES if side in source]
        resolutions = source.get('resolutions', {})
        if not isinstance(resolutions, dict) or 'first' not in source and not resolutions:
            raise ValueError('외부 CI resolutions: 시험 ID 또는 실패 ID별 승인된 분류와 근거가 필요합니다.')
        for key, evidence in resolutions.items():
            text(key)
            text(evidence)
    paths(names)
    for index, name in enumerate(names):
        if other := next((other for other in names[:index] if _overlap(name, other)), None):
            raise ValueError(f'외부 CI 원본 경로가 겹칩니다: {other}, {name}')
    permissions = plan.get('permissions', {})
    results = [spec['result'] for spec in (*plan['suites'].values(), *(spec for _, spec in expand_required(plan)))
               if spec.get('result', 'stdout') != 'stdout']
    editable = [*permissions.get('tests', ()), *permissions.get('product', ())]
    for name in names:
        if any(_overlap(name, other) for other in (*OWN, *results)):
            raise ValueError(f'이번 실행이 쓰는 경로는 외부 CI 원본으로 지정할 수 없습니다. 별도 경로에 보존하세요: {name}')
        if not closed(permissions, name) and any(_overlap(name, entry) for entry in editable):
            raise ValueError(f'수정 권한이 있는 경로는 외부 CI 원본으로 지정할 수 없습니다: {name}')


def _sha(project, name):
    path = project / name
    if path.resolve() != path:
        raise ValueError(f'링크나 별칭이 아닌 외부 CI 원본 경로가 필요합니다: {name}')
    if path.is_dir():
        return digest({file.name: checksum(file) for file in sorted(path.glob('*.xml'))})
    return checksum(path)


def _observe(project, plan, source):
    """Return the identity of each original of one source, and every failure in them by ID."""
    suite, kind = source['suite'], plan['suites'][source['suite']]['format']
    originals, results = {}, {}
    for side in SIDES:
        if side not in source:
            continue
        name = source[side]
        if (project / name).is_dir() and kind != 'junit':
            raise ValueError(f'외부 CI 원본 폴더는 junit 형식에서만 사용합니다: {name}')
        sha = _sha(project, name)
        if sha != source.get(PINS[side], sha):
            raise ValueError(f'발급자가 고정한 {PINS[side]}와 다른 외부 CI 원본입니다: {name}')
        result = results[side] = parse_results(kind, project / name, source.get('root', project))
        if _sha(project, name) != sha:
            raise ValueError(f'읽는 동안 외부 CI 원본이 바뀌었습니다: {name}')
        originals[side] = dict(path=name, sha=sha, cases=dict(sorted(Counter(result['cases'].values()).items())))
    if 'retry' in originals and originals['first']['sha'] == originals['retry']['sha']:
        raise ValueError(f"첫 실행과 재시도의 원본 내용이 같습니다: {source['retry']}")
    failures = {}
    for test in sorted(set().union(*(result['cases'] for result in results.values()))):
        observed = {}
        for side, result in results.items():
            row = observed[side] = {'status': result['cases'].get(test, 'missing')}
            if violation := result.get('violations', {}).get(test):
                row['violation'] = violation
            if result['reused'] and row['status'] == 'passed':
                row['reused'] = True
        failing = {side: row for side, row in observed.items() if row['status'] in FAILING}
        if failing or observed['first']['status'] == 'missing':
            # A retry added later does not make another failure of it, unless that retry failed too.
            key = digest([suite, test, originals['first']['sha'], observed['first'], failing])[:16]
            failures[key] = dict(id=key, suite=suite, test=test, observed=observed,
                                 originals={side: {k: row[k] for k in ('path', 'sha')} for side, row in originals.items()})
    return dict(suite=suite, format=kind, **originals), failures


def _available(project, failure):
    try:
        return all(_sha(project, row['path']) == row['sha'] for row in failure['originals'].values())
    except (OSError, ValueError):
        return False


def register(project, state, sources, *, previous=()):
    """Fix state['external'] when a run starts. Raise ValueError without changing the state.

    `previous` lists the summary() of the last run of this scope, and of each scope that this run joins or splits.
    """
    project, plan = project.resolve(), state['plan']
    _validate(plan, sources)
    carried = {}
    for item in previous:
        for failure in item.get('failures', ()):
            old = carried.get(failure['id'])
            if old is None or 'resolution' in old:  # Joined scopes must both have resolved it.
                carried[failure['id']] = deepcopy(failure)
    rows, failures = [], {}
    for source in sources:
        if 'first' not in source:
            continue
        row, found = _observe(project, plan, source)
        rows.append(row)
        names = {failure['test']: failure for failure in found.values()}
        resolutions = source.get('resolutions', {})
        if unknown := sorted(resolutions.keys() - names.keys()):
            raise ValueError(f"{source['first']}: 이 원본의 첫 실패가 아닌 시험은 분류할 수 없습니다: {unknown}")
        for test, evidence in resolutions.items():
            names[test]['resolution'] = dict(kind='issuer', evidence=evidence)
        for key, failure in found.items():
            old = carried.pop(key, None) or failures.get(key, {})
            failure['run'] = old.get('run', state['id'])
            if 'resolution' in old:
                failure.setdefault('resolution', old['resolution'])
            failures[key] = failure
    # A resolved failure is only kept while its own original is registered again.
    carried = {key: dict(failure, available=_available(project, failure))
               for key, failure in carried.items() if 'resolution' not in failure}
    for source in sources:
        if 'first' in source:
            continue
        for key, evidence in source['resolutions'].items():
            if key not in carried or carried[key]['suite'] != source['suite']:
                raise ValueError(f"{source['suite']}: 이어받은 미해결 실패 ID가 아닙니다: {key}")
            carried[key]['resolution'] = dict(kind='issuer', evidence=evidence)
    external = dict(issued=deepcopy(sources), sources=rows, failures=[*failures.values(), *carried.values()])
    state['external'] = dict(external, sha=digest(external))


def verify(project, state):
    """Raise ValueError unless the originals of this run still give the failures that were registered."""
    if 'external' not in state:
        return
    external = {key: value for key, value in state['external'].items() if key != 'sha'}
    if digest(external) != state['external']['sha']:
        raise ValueError('시작할 때 고정한 외부 CI 첫 실패 기록이 변경됐습니다.')
    project, recorded = project.resolve(), {failure['id']: failure for failure in external['failures']}
    sources = [source for source in external['issued'] if 'first' in source]
    for source, row in zip(sources, external['sources'], strict=True):
        for side in SIDES:
            if side in row and _sha(project, row[side]['path']) != row[side]['sha']:
                raise ValueError(f"외부 CI 원본이 바뀌었습니다. 실행마다 다른 경로에 보존하세요: {row[side]['path']}")
        current, found = _observe(project, state['plan'], source)
        if current != row or any(recorded.get(key, {}).get('observed') != item['observed'] for key, item in found.items()):
            raise ValueError(f"외부 CI 원본의 판정과 기록이 다릅니다: {source['first']}")


def _violations(failure):
    """Every violation that a repair must refute. Empty when one failing result does not name its violation."""
    found = {row.get('violation') for row in failure['observed'].values() if row['status'] in FAILING}
    return set() if None in found else found


def _resolution(state, failure):
    if 'resolution' in failure:
        return failure['resolution']
    test, needed, repairs = f"{failure['suite']}::{failure['test']}", _violations(failure), {}
    for row in accepted(state):
        replay = row['change'].get('replays', {}).get(test)
        if row['change']['goal'] != 'repair' or not replay or replay['violation'] not in needed:
            continue
        try:
            verify_repairs(row)
        except ValueError:
            continue
        name = f"{state['id']}/{row['change']['id']}"
        repairs[replay['violation']] = name + ' (검증 코드만 수정)' if row.get('repair_kind') == 'tests' else name
    if needed and repairs.keys() == needed:
        return dict(kind='repair', evidence=', '.join(sorted(set(repairs.values()))))
    return None


def _story(failure):
    parts = []
    for side, row in failure['observed'].items():
        part = f"{SIDES[side]} {LABELS[row['status']]}"
        if 'violation' in row:
            part += f" ({row['violation']})"
        elif row['status'] in FAILING:
            part += ' (위반 미식별)'
        elif side == 'retry' and row['status'] == 'passed':
            part += ' (이전 결과 재사용)' if row.get('reused') else ' 관찰'
        parts.append(part)
    if 'retry' not in failure['observed']:
        parts.append('재시도 기록 없음')
    return f"{failure['suite']}::{failure['test']} [{failure['id']}] · " + ' → '.join(parts)


def blockers(state):
    """List every first failure that forbids an optimization or the end of the run. Repairs may proceed."""
    return [f'외부 CI 첫 실패 미해결: {_story(failure)}. '
            + ('같은 시험·위반의 채택된 수정 또는 발급자의 분류가 필요합니다.' if _violations(failure)
               else '수정으로 대조할 위반이 없어 발급자의 분류가 필요합니다.')
            for failure in state.get('external', {}).get('failures', ()) if not _resolution(state, failure)]


def summary(state):
    """Keep what the next run of this scope must know. A repair resolves nothing there before this run completes."""
    rows = []
    for failure in state.get('external', {}).get('failures', ()):
        row = {key: value for key, value in failure.items() if key != 'available'}
        resolution = _resolution(state, failure)
        if resolution and (resolution['kind'] == 'issuer' or 'resolution' in failure or state['complete']):
            row['resolution'] = resolution
        rows.append(row)
    return dict(failures=rows)


def lines(state):
    external = state.get('external', {})
    for source in external.get('sources', ()):
        for side in SIDES:
            if side in source:
                row = source[side]
                counts = ' · '.join(f'{LABELS[status]} {count}' for status, count in row['cases'].items())
                yield f"- 외부 CI {source['suite']} {SIDES[side]}: {row['path']} · sha256 {row['sha']} · {counts}"
    for failure in external.get('failures', ()):
        resolution = _resolution(state, failure)
        if resolution is None:
            verdict = '**미해결**'
        elif resolution['kind'] == 'issuer':
            verdict = '발급자 분류: ' + resolution['evidence']
        elif 'resolution' in failure or state['complete']:
            verdict = '같은 위반의 수정 확인: ' + resolution['evidence']
        else:
            verdict = '같은 위반의 수정 채택, 최종 대조 전: ' + resolution['evidence']
        yield f'- {_story(failure)} · {verdict}'
        if failure['run'] != state['id']:
            origin = ', '.join(f"{row['path']} (sha256 {row['sha']})" for row in failure['originals'].values())
            stored = '' if failure.get('available', True) else ' · 시작 시 같은 원본이 없어 기록한 지문과 위반만 유지'
            yield f"  - {failure['run']}에서 처음 등록 · {origin}{stored}"
