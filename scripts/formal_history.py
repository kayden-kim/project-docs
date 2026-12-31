# /// script
# requires-python = ">=3.11"
# ///
"""Compare what the checks of a real historical defect cost, from recorded runs on its old and fixed revisions.

Reads a history file and the logs beside it, verifies them against the product's Git repository and prints a
JSON report. It never runs checks or changes the repository.

History file (`repository` and log paths are relative to its folder):
  {"repository": "../product", "rounds": 3,
   "sides": {NAME: {"kind": "unit|generated|conformance", "provenance": "pre-discovery|then|regression"}},
   "defects": {ID: {"old": COMMIT, "fixed": COMMIT, "sides": {NAME: EXPECTED_VIOLATION},
                    "discovery": DISCOVERY}},
   "runs": [{"defect", "side", "round", "version": "old|fixed", "log", "log_hash", "exit", "duration_ns"}]}
List `runs` in execution order. `exit` is null for a timeout. `duration_ns` covers the whole command.

Each log holds one line that the check's adapter printed after judging:
  HISTORY_RECEIPT {"status": "passed|violation|error", "violation": STR|null, "revision": COMMIT_THAT_RAN,
                   "check": STR, "input_hash": SHA256, "seed": INT|null, "cases": INT,
                   "sources": {PATH: SHA256 of the executed check file with LF line endings}}
A `then` check's paths must hold the same content in the old revision. Put the run's identity (round, version,
start time) in each log: two equal logs are rejected.

`then` shows only that the check files were in the old revision, which may postdate the discovery, and says
nothing about when the input or seed was chosen. A `pre-discovery` side is the stricter mode. A defect with such
sides, and only such a defect, declares
  DISCOVERY = {"cutoff": COMMIT, "disclosed_at": ISO_8601_WITH_OFFSET, "record": TEXT,
               "recipes": {NAME: PATH_IN_CUTOFF}}   one entry per pre-discovery side of the defect
`cutoff` is a strict ancestor of `old` with a committer time before `disclosed_at`. `record` says where the
disclosure time comes from. Each recipe is a JSON file committed in `cutoff`:
  {"check": STR, "input_hash": SHA256, "seed": INT|null, "sources": [PATH, ...]}
A `generated` recipe needs an integer seed. Receipts must report the recipe's check, input hash and seed, and
exactly its sources with their content in `cutoff`. `input_hash` has to cover whatever selects the inputs,
including the generator settings and case budget.

A `pre-discovery` detection is a replay made now: a check and input already committed at the cutoff tell the old
revision from the fixed one. It does not show that CI or anyone ran them or saw the defect. Git does not prove
when a commit was made or published, `disclosed_at` and `record` are not verified, and nothing shows that a
recipe was chosen without knowing the defect.

A side detects a defect when the old revision reports the expected violation and the fixed revision passes.
It misses when both pass although some side reproduced the defect. Everything else is inconclusive.

Use FILE [FILE ...] --compare unit generated to compare two named sides from one or more archives.
Both sides need the same provenance.
Only stable results of the same defects, kind per side and provenance are paired. Times stay per archive.
Exit: 0 complete, 1 incomplete, 2 invalid input. With --compare, every defect must have a stable pair.
Without --compare, every declared side must be conclusive and stable.
"""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from statistics import median
import subprocess
import sys

sys.dont_write_bytecode = True
from formal_contract import fields, read, text, unique_ids, unique_keys


KINDS = ('unit', 'generated', 'conformance')
PROVENANCE = ('pre-discovery', 'then', 'regression')
VERSIONS = ('old', 'fixed')
STATUSES = ('passed', 'violation', 'error')
OUTCOMES = ('detected', 'missed', 'inconclusive', 'unstable')
MIN_ROUNDS = 3
PREFIX = b'HISTORY_RECEIPT '
RUN_FIELDS = {'defect', 'side', 'round', 'version', 'log', 'log_hash', 'exit', 'duration_ns'}
RECEIPT_FIELDS = {'status', 'violation', 'revision', 'check', 'input_hash', 'seed', 'cases', 'sources'}
COMMIT = re.compile('[0-9a-f]{40}|[0-9a-f]{64}')
SHA256 = re.compile('[0-9a-f]{64}')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def mapping(value, where):
    require(isinstance(value, dict) and value, f'{where}: 비어 있지 않은 객체가 필요합니다')
    return value


def integer(value, where, minimum=0):
    require(type(value) is int and value >= minimum, f'{where}: {minimum} 이상의 정수가 필요합니다')


def matches(pattern, value, where):
    require(isinstance(value, str) and pattern.fullmatch(value), f'{where}: 형식이 다릅니다: {value!r}')


def git(repository, *args):
    return subprocess.run(['git', '-C', str(repository), *args], capture_output=True)


def commit(repository, revision, where):
    matches(COMMIT, revision, where)
    found = git(repository, 'rev-parse', '--verify', '--quiet', f'{revision}^{{commit}}')
    require(found.stdout.strip().decode() == revision, f'{where}: 저장소에 없는 커밋입니다')
    return revision


def precedes(repository, earlier, later):
    return earlier != later and git(repository, 'merge-base', '--is-ancestor', earlier, later).returncode == 0


def committed(repository, revision, path, where):
    """A file as the revision holds it, with LF line endings, or None when it has no such file."""
    pure = PurePosixPath(path)
    require(not pure.anchor and '..' not in pure.parts and '\\' not in path,
            f'{where}: 저장소 기준 상대 경로가 필요합니다: {path}')
    blob = git(repository, 'cat-file', 'blob', f'{revision}:{path}')
    return None if blob.returncode else blob.stdout.replace(b'\r\n', b'\n')


def frozen_recipes(key, defect, sides, repository):
    """What each pre-discovery side must replay, read from Git as the cutoff holds it."""
    early = {name for name in defect['sides'] if sides[name]['provenance'] == 'pre-discovery'}
    if not early:
        require('discovery' not in defect, f'{key}: pre-discovery 검사가 없으면 discovery를 적지 않습니다')
        return {}
    where = f'{key}.discovery'
    require('discovery' in defect, f'{key}: pre-discovery 검사에는 discovery가 필요합니다')
    discovery = defect['discovery']
    fields(discovery, {'cutoff', 'disclosed_at', 'record', 'recipes'}, set(), where)
    cutoff = commit(repository, discovery['cutoff'], f'{where}.cutoff')
    require(precedes(repository, cutoff, defect['old']), f'{where}.cutoff: old보다 앞선 조상 커밋이어야 합니다')
    text(discovery['record'], f'{where}.record')
    try:
        disclosed = datetime.fromisoformat(text(discovery['disclosed_at'], f'{where}.disclosed_at'))
    except ValueError:
        disclosed = None
    require(disclosed is not None and disclosed.tzinfo is not None,
            f'{where}.disclosed_at: 시간대가 있는 ISO 8601 시각이 필요합니다')
    made = git(repository, 'log', '-1', '--no-show-signature', '--format=%ct', cutoff)
    require(int(made.stdout) < disclosed.timestamp(), f'{where}: cutoff 커밋 시각이 disclosed_at보다 앞서야 합니다')

    recipes = mapping(discovery['recipes'], f'{where}.recipes')
    require(recipes.keys() == early, f'{where}.recipes: pre-discovery 검사마다 하나씩 필요합니다: {sorted(early)}')
    frozen = {}
    for name, path in recipes.items():
        label = f'{where}.recipes.{name}'
        content = committed(repository, cutoff, text(path, label), label)
        require(content is not None, f'{label}: cutoff에 없는 레시피입니다: {path}')
        try:
            recipe = json.loads(content.decode('utf-8'), object_pairs_hook=unique_keys)
        except ValueError as error:
            raise ValueError(f'{label}: {error}') from error
        fields(recipe, {'check', 'input_hash', 'seed', 'sources'}, set(), label)
        text(recipe['check'], f'{label}.check')
        matches(SHA256, recipe['input_hash'], f'{label}.input_hash')
        seed = recipe['seed']
        require(seed is None or type(seed) is int, f'{label}.seed: 정수나 null이 필요합니다')
        require(seed is not None or sides[name]['kind'] != 'generated', f'{label}: 생성 검사는 정수 seed를 고정해야 합니다')
        require(unique_ids(recipe['sources'], f'{label}.sources'), f'{label}.sources: 검사 소스가 필요합니다')
        sources = {}
        for source in recipe['sources']:
            body = committed(repository, cutoff, source, label)
            require(body is not None, f'{label}: cutoff에 없는 검사 소스입니다: {source}')
            sources[source] = hashlib.sha256(body).hexdigest()
        frozen[key, name] = recipe['check'], recipe['input_hash'], seed, sources
    return frozen


def declarations(data, repository):
    """Sides, defects and frozen recipes. Every revision pair must be real and ordered in the product history."""
    sides = mapping(data['sides'], 'sides')
    for name, side in sides.items():
        text(name, 'sides')
        fields(side, {'kind', 'provenance'}, set(), name)
        require(side['kind'] in KINDS, f'{name}.kind: {KINDS} 중 하나여야 합니다')
        require(side['provenance'] in PROVENANCE, f'{name}.provenance: {PROVENANCE} 중 하나여야 합니다')
    defects, seen, frozen = mapping(data['defects'], 'defects'), set(), {}
    for key, defect in defects.items():
        text(key, 'defects')
        fields(defect, {'old', 'fixed', 'sides'}, {'discovery'}, key)
        old, fixed = (commit(repository, defect[version], f'{key}.{version}') for version in VERSIONS)
        require(precedes(repository, old, fixed), f'{key}: fixed는 old 뒤의 다른 커밋이어야 합니다')
        expected = mapping(defect['sides'], f'{key}.sides')
        require(expected.keys() <= sides.keys(), f'{key}: 선언하지 않은 side: {sorted(expected.keys() - sides.keys())}')
        for name, violation in expected.items():
            text(violation, f'{key}.sides.{name}')
        identity = (old, fixed, frozenset(expected.values()))
        require(identity not in seen, f'{key}: 같은 수정 전후와 위반을 다른 결함으로 다시 셀 수 없습니다')
        seen.add(identity)
        frozen.update(frozen_recipes(key, defect, sides, repository))
    used = {name for defect in defects.values() for name in defect['sides']}
    require(used == sides.keys(), f'비교할 결함이 없는 검사입니다: {sorted(sides.keys() - used)}')
    return sides, defects, frozen


def receipt(content, where):
    """The one verdict line of a log, or None when the check did not report exactly one."""
    lines = [line[len(PREFIX):] for line in content.splitlines() if line.startswith(PREFIX)]
    if len(lines) != 1:
        return None
    item = json.loads(lines[0].decode('utf-8'), object_pairs_hook=unique_keys)
    fields(item, RECEIPT_FIELDS, set(), where)
    require(item['status'] in STATUSES, f'{where}.status: {STATUSES} 중 하나여야 합니다')
    if item['status'] == 'violation':
        text(item['violation'], f'{where}.violation')
    else:
        require(item['violation'] is None, f'{where}: 위반이 아니면 violation은 null입니다')
    matches(COMMIT, item['revision'], f'{where}.revision')
    text(item['check'], f'{where}.check')
    matches(SHA256, item['input_hash'], f'{where}.input_hash')
    require(item['seed'] is None or type(item['seed']) is int, f'{where}.seed: 정수나 null이 필요합니다')
    integer(item['cases'], f'{where}.cases')
    for path, digest in mapping(item['sources'], f'{where}.sources').items():
        matches(SHA256, digest, f'{where}.sources[{path}]')
    return item


def recorded_runs(data, folder, defects, files, hashes):
    """Read every log once. One log cannot stand for two runs, and a side cannot change between its runs."""
    runs, conditions, order = {}, {}, {}
    require(isinstance(data['runs'], list), 'runs: 배열이 필요합니다')
    for index, run in enumerate(data['runs']):
        where = f'runs[{index}]'
        fields(run, RUN_FIELDS, set(), where)
        key, side = text(run['defect'], f'{where}.defect'), text(run['side'], f'{where}.side')
        number, version = run['round'], run['version']
        require(key in defects and side in defects[key]['sides'], f'{where}: 선언하지 않은 결함이나 side입니다')
        require(version in VERSIONS, f'{where}.version: {VERSIONS} 중 하나여야 합니다')
        integer(number, f'{where}.round', 1)
        require(number <= data['rounds'], f'{where}.round: 선언한 rounds를 넘습니다')
        require((key, side, number, version) not in runs, f'{where}: 같은 실행을 두 번 기록했습니다')
        integer(run['duration_ns'], f'{where}.duration_ns', 1)
        require(run['exit'] is None or type(run['exit']) is int, f'{where}.exit: 정수나 null이 필요합니다')

        log = text(run['log'], f'{where}.log')
        path = folder / log
        require(not Path(log).anchor and path.resolve().is_relative_to(folder) and path.is_file(),
                f'{where}.log: 기록 파일 폴더 안의 로그가 필요합니다: {log}')
        content, info = path.read_bytes(), path.stat()
        digest = hashlib.sha256(content).hexdigest()
        require(digest == run['log_hash'], f'{where}: 로그 지문 불일치: {log}')
        identity = info.st_dev, info.st_ino
        require(identity not in files and digest not in hashes, f'{where}: 다른 실행의 로그를 다시 썼습니다: {log}')
        files.add(identity)
        hashes.add(digest)

        found = receipt(content, f'{where} 판정 줄')
        if found is not None:
            require(found['revision'] == defects[key][version], f'{where}: {version}가 아닌 제품을 실행했습니다')
            condition = found['check'], found['input_hash'], found['seed'], found['sources']
            require(conditions.setdefault((key, side), condition) == condition,
                    f'{where}: {key}/{side}의 검사·입력·시드·검사 소스가 실행마다 같아야 합니다')
        runs[key, side, number, version] = run, found
        sides = order.setdefault((key, number), [])
        if side not in sides:
            sides.append(side)
    return runs, conditions, order


def verify_conditions(conditions, sides, defects, frozen, repository):
    checks = {}
    for (key, side), (check, input_hash, seed, sources) in conditions.items():
        other = checks.setdefault((key, check), side)
        require(other == side, f'{key}: {other}와 {side}는 같은 검사입니다: {check}')
        provenance = sides[side]['provenance']
        if provenance == 'pre-discovery':
            *identity, held = frozen[key, side]
            require([check, input_hash, seed] == identity, f'{key}/{side}: cutoff에 고정한 검사·입력·시드와 다릅니다')
            require(sources == held, f'{key}/{side}: cutoff에 고정한 검사 소스와 실행한 소스가 다릅니다')
        elif provenance == 'then':
            for path, digest in sources.items():
                content = committed(repository, defects[key]['old'], path, f'{key}/{side}')
                require(content is not None and hashlib.sha256(content).hexdigest() == digest,
                        f'{key}/{side}: 수정 전 버전에 있던 당시 검사가 아닙니다: {path}')


def judge(old, fixed, expected):
    """One round. `passed` becomes a miss only after some side reproduced the defect."""
    if old is None or fixed is None:
        return 'inconclusive', '수정 전후 실행이 모두 있어야 합니다'
    for version, (run, found) in zip(VERSIONS, (old, fixed)):
        if run['exit'] is None:
            return 'inconclusive', f'{version}: 제한 시간 초과'
        if found is None:
            return 'inconclusive', f'{version}: 판정 줄이 없거나 둘 이상입니다'
    (before, seen), (after, normal) = old, fixed
    if normal['status'] == 'violation':
        return 'inconclusive', '수정 버전도 위반입니다. 검사가 결함 동작을 기대값으로 고정했는지 확인하세요'
    if normal['status'] != 'passed' or after['exit'] != 0 or not normal['cases']:
        return 'inconclusive', '수정 버전의 정상 통과가 없습니다'
    if seen['status'] == 'violation' and seen['violation'] == expected and before['exit'] != 0 and seen['cases']:
        return 'detected', None
    if seen['status'] == 'passed' and before['exit'] == 0 and seen['cases']:
        return 'passed', None
    return 'inconclusive', f"예상한 위반이 아닙니다: {seen['violation'] or seen['status']}"


def side_report(judged, runs, key, side, alternates):
    rounds = []
    for number, (outcome, reason) in enumerate(judged, 1):
        row = {'outcome': outcome, 'reason': reason}
        for version in VERSIONS:
            found = runs.get((key, side, number, version))
            row[f'{version}_ns'] = None if found is None else found[0]['duration_ns']
        rounds.append(row)
    seen = {row['outcome'] for row in rounds}
    outcome = seen.pop() if len(seen) == 1 else 'inconclusive' if 'inconclusive' in seen else 'unstable'
    if len(rounds) < MIN_ROUNDS:
        blocked = f'{MIN_ROUNDS}회 미만'
    elif outcome not in ('detected', 'missed'):
        blocked = '판정이 없거나 회차마다 다름'
    else:
        blocked = None if alternates else '실행 순서를 번갈아 하지 않음'
    result = {'outcome': outcome, 'median_blocked': blocked, 'rounds': rounds}
    for version in VERSIONS:
        result[f'median_{version}_ns'] = None if blocked else median(row[f'{version}_ns'] for row in rounds)
    return result


def side_totals(name, spec, defects):
    """Cost over every defect the side declares. Time spent on misses stays in the cost of a detection."""
    rows = {key: item['sides'][name] for key, item in defects.items() if name in item['sides']}
    totals = {**spec, 'defects': sorted(rows), **{o: sum(r['outcome'] == o for r in rows.values()) for o in OUTCOMES}}
    complete = bool(rows) and not any(row['median_blocked'] for row in rows.values())
    for version in VERSIONS:
        sums = []
        for index in range(len(next(iter(rows.values()))['rounds']) if rows else 0):
            values = [row['rounds'][index][f'{version}_ns'] for row in rows.values()]
            sums.append(None if None in values else sum(values))
        totals[f'rounds_{version}_ns'] = sums
        totals[f'median_{version}_ns'] = median(sums) if complete else None
    detected = totals['detected']
    totals['old_ns_per_detection'] = totals['median_old_ns'] / detected if complete and detected else None
    return totals


def evaluate(path, *, files=None, hashes=None):
    folder = path.resolve().parent
    data = read(path)
    fields(data, {'repository', 'rounds', 'sides', 'defects', 'runs'}, set(), path.name)
    integer(data['rounds'], 'rounds', 1)
    repository = folder / text(data['repository'], 'repository')
    require(git(repository, 'rev-parse', '--git-dir').returncode == 0, f'Git 저장소가 아닙니다: {repository}')
    sides, defects, frozen = declarations(data, repository)
    runs, conditions, order = recorded_runs(data, folder, defects, set() if files is None else files,
                                           set() if hashes is None else hashes)
    verify_conditions(conditions, sides, defects, frozen, repository)

    report = {}
    for key, defect in defects.items():
        judged = {side: [judge(runs.get((key, side, n, 'old')), runs.get((key, side, n, 'fixed')), expected)
                         for n in range(1, data['rounds'] + 1)]
                  for side, expected in defect['sides'].items()}
        reproduced = any(outcome == 'detected' for rows in judged.values() for outcome, _ in rows)
        unknown = ('missed', None) if reproduced else ('inconclusive', '어느 검사도 결함을 재현하지 않았습니다')
        orders = [order.get((key, n), []) for n in range(1, data['rounds'] + 1)]
        alternates = (all(len(row) == len(defect['sides']) for row in orders)
                      and all(first == second[::-1] for first, second in zip(orders, orders[1:])))
        report[key] = {'old': defect['old'], 'fixed': defect['fixed'], 'order': orders, 'sides': {
            side: {**sides[side], 'expected': defect['sides'][side], **side_report(
                [unknown if row[0] == 'passed' else row for row in rows], runs, key, side, alternates)}
            for side, rows in judged.items()}}
        if 'discovery' in defect:
            report[key]['discovery'] = {name: defect['discovery'][name]
                                        for name in ('cutoff', 'disclosed_at', 'record')}
    return {'rounds': data['rounds'], 'defects': report,
            'sides': {name: side_totals(name, spec, report) for name, spec in sides.items()}}


def compare(paths, left, right):
    """Count each historical defect once, not once per check, archive or repetition."""
    require(left != right, '서로 다른 검사 두 개가 필요합니다')
    files, hashes, seen_ids, seen_violations = set(), set(), set(), set()
    reports, labels = [], {}
    groups = {key: [] for key in ('both', 'left_only', 'right_only', 'neither')}
    excluded = {}
    for path in paths:
        report = evaluate(path, files=files, hashes=hashes)
        reports.append({'file': str(path), **report})
        for name in (left, right):
            if name in report['sides']:
                side = report['sides'][name]
                label = {field: side[field] for field in ('kind', 'provenance')}
                require(labels.setdefault(name, label) == label, f'{name}: 이력마다 검사 종류나 작성 시점이 다릅니다')
        for key, defect in report['defects'].items():
            sides = defect['sides']
            # A copy with fewer sides must not be mistaken for a new example.
            identity = defect['old'], defect['fixed'], key
            violations = {(defect['old'], defect['fixed'], side['expected']) for side in sides.values()}
            require(identity not in seen_ids and seen_violations.isdisjoint(violations),
                    f'{key}: 이미 집계한 수정 전후와 결함입니다')
            seen_ids.add(identity)
            seen_violations.update(violations)
            sample = f'{len(reports)}:{key}'
            outcomes = {name: sides[name]['outcome'] if name in sides else 'absent' for name in (left, right)}
            if not all(value in ('detected', 'missed') for value in outcomes.values()):
                excluded[sample] = outcomes
                continue
            a, b = (outcomes[name] == 'detected' for name in (left, right))
            groups['both' if a and b else 'left_only' if a else 'right_only' if b else 'neither'].append(sample)
    require(len(labels) == 2, '비교할 두 검사 이름을 모두 이력에서 확인해야 합니다')
    require(labels[left]['provenance'] == labels[right]['provenance'],
            '발견 전 검사·당시 검사·사후 회귀 시험은 따로 비교하세요')
    count = sum(map(len, groups.values()))
    paired = {'left': left, 'right': right, 'sides': labels, 'total': count + len(excluded), 'paired': count,
              'detected': {left: len(groups['both']) + len(groups['left_only']),
                           right: len(groups['both']) + len(groups['right_only'])},
              'groups': groups, 'excluded': excluded}
    return {'comparison': paired, 'archives': reports}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('files', nargs='+', type=Path, help='history file (JSON)')
    parser.add_argument('--compare', nargs=2, metavar=('LEFT', 'RIGHT'), help='같은 결함에 대한 두 검사의 검출 결과 비교')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    try:
        if args.compare:
            report = compare(args.files, *args.compare)
            incomplete = bool(report['comparison']['excluded'])
        else:
            if len(args.files) != 1:
                parser.error('여러 이력을 함께 볼 때는 --compare가 필요합니다')
            report = evaluate(args.files[0])
            incomplete = any(side['inconclusive'] or side['unstable'] for side in report['sides'].values())
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(incomplete)


if __name__ == '__main__':
    sys.exit(main())
