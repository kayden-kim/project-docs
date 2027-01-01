# /// script
# requires-python = ">=3.11"
# ///
"""Compare what the checks of a real historical defect cost, from recorded runs on its old and fixed revisions.

Reads a history file and the logs beside it, verifies them against the product's Git repository and prints a
JSON report. --pins reads only the repository and logs. It never runs checks; only --freeze (the recipe it
names) and --pins --archive (new files in the baseline store) write.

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
               "recipes": {NAME: PATH_IN_CUTOFF},   one entry per pre-discovery side of the defect
               "baseline": {"file": PATH, "sha256": SHA256}}   optional, see below
`cutoff` is a strict ancestor of `old` with a committer time before `disclosed_at`. `record` says where the
disclosure time comes from. Each recipe is a JSON file committed in `cutoff`:
  {"check": STR, "input_hash": SHA256, "seed": INT|null, "sources": [PATH, ...]}
A `generated` recipe needs an integer seed. Receipts must report the recipe's check, input hash and seed, and
exactly its sources with their content in `cutoff`. `input_hash` has to cover whatever selects the inputs,
including the generator settings and case budget.

Freeze a recipe while no defect is known, so that a later discovery finds it in history:
  1. Run the check and keep the log with its HISTORY_RECEIPT line. It must have passed with at least one case.
  2. --freeze --repository DIR --recipe PATH --log LOG --kind KIND writes DIR/PATH from that receipt, only if
     the working tree still holds the executed sources. It replaces nothing but another recipe.
  3. Commit the recipe and its sources.
  4. --prove COMMIT with the same four options checks that COMMIT holds the recipe and exactly the executed
     sources, and that the product revision of that run is COMMIT or one of its ancestors.

--pins COMMIT --repository DIR --recipe FOLDER lists every recipe directly in that folder as the commit holds
it (`.` for the root): check, input hash, seed and source hashes, with the commit time.
A recipe whose source the commit lacks is `broken` (exit 1); other JSON files are `ignored`. A pin is not a
run: only --prove or a baseline ties a recipe to one. A recipe cannot be added to a cutoff afterwards.

Baseline: --pins ... --archive STORE --log LOG [--log LOG ...] keeps what was fixed and had passed before any
later discovery. Run it at every release or on a schedule, with STORE outside the repository and outside
disposable folders such as `.work/`. Each log must be a passing run, made on COMMIT or an ancestor, of a
recipe in the folder; none is guessed. STORE gets a copy of each log (`logs/<sha256>.log`) and one record of
the recipes and their runs. Nothing is replaced: the same commit, folder and logs return the existing record,
other logs add another one. A `broken` recipe blocks the archive (2). Recipes without a run are kept as
`unproven` (exit 1). Keep the printed `sha256` where the history file's author cannot quietly rewrite it.
A defect names the record as `discovery.baseline` (`file` is relative to the history file's folder). It is then
rejected unless the record has that hash and cutoff, was recorded before `disclosed_at`, and holds for every
replayed recipe the same condition as Git and an unchanged passing log. The report shows its `sha256` and
`recorded_at`; --cohorts lists defects whose claim has none under `cohorts.without_baseline`.
`recorded_at` is the recording machine's clock, not a proven time.

`discovery.unreplayed` in the report lists the recipes the cutoff holds next to the declared ones, in the same
folders, that no side of the defect replays. --cohorts repeats them under `cohorts.unreplayed`. They are not
judged and do not change outcomes: read them before claiming that pre-discovery checks missed a defect.

A `pre-discovery` detection is a replay made now: a check and input already committed at the cutoff tell the old
revision from the fixed one. It does not show that CI or anyone ran them or saw the defect. Git does not prove
when a commit was made or published, `disclosed_at` and `record` are not verified, and nothing shows that a
recipe was chosen without knowing the defect.

A side detects a defect when the old revision reports the expected violation and the fixed revision passes.
It misses when both pass although some side reproduced the defect. Everything else is inconclusive.

Use FILE [FILE ...] --compare unit generated to compare two named sides from one or more archives.
Both sides need the same provenance.
Only stable results of the same defects, kind per side and provenance are paired. Times stay per archive.
`comparison.cost.defects` holds each pair's median times, judged cases and `delta_ns` (RIGHT - LEFT);
`blocked` says why a pair has no delta. `comparison.cost.archives` totals only the defects with a delta and
lists the other defects of that archive in `omitted`.

Use FILE [FILE ...] --cohorts to see what the checks fixed before each discovery detect, apart from the
later ones; no side names are needed. `cohorts.provenance` lists every defect once per provenance: a cohort
`detected` it when any of its sides did, `missed` it when all of them did, and is `absent` without a side.
`cohorts.pairs` matches `pre-discovery` (left) with `then` and with `regression` (right); a defect without a
stable result on both is `excluded`. A later side never counts for an earlier cohort, and no times are
compared. Cohorts may hold different numbers and kinds of checks. A defect already disclosed gains a
pre-discovery side only from a recipe its cutoff already holds, so freeze recipes before the next one, and
keep all sides of one defect in one history file.

Exit: 0 complete, 1 incomplete, 2 invalid input. With --pins, no recipe may be broken. With --compare, every
defect must have a stable pair; a withheld time does not change the code. With --cohorts, every defect must
have a stable pre-discovery result. Without any of these, every declared side must be conclusive and stable.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from statistics import median
import subprocess
import sys
import tempfile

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
RECIPE_FIELDS = {'check', 'input_hash', 'seed', 'sources'}
BASELINE_VERSION = 1
BASELINE_FIELDS = {'version', 'commit', 'committed_at', 'folder', 'recipes', 'recorded_at'}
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


def relative(path, where):
    pure = PurePosixPath(path)
    require(not pure.anchor and not Path(path).anchor and '..' not in pure.parts and '\\' not in path,
            f'{where}: 저장소 기준 상대 경로가 필요합니다: {path}')
    return path


def normalized_hash(content):
    return hashlib.sha256(content.replace(b'\r\n', b'\n')).hexdigest()


def committed(repository, revision, path, where):
    """A file as the revision holds it, with LF line endings, or None when it has no such file."""
    blob = git(repository, 'cat-file', 'blob', f'{revision}:{relative(path, where)}')
    return None if blob.returncode else blob.stdout.replace(b'\r\n', b'\n')


def parse_json(content, where):
    try:
        return json.loads(content.decode('utf-8'), object_pairs_hook=unique_keys)
    except ValueError as error:
        raise ValueError(f'{where}: {error}') from error


def moment(value, where):
    try:
        parsed = datetime.fromisoformat(text(value, where))
    except ValueError:
        parsed = None
    require(parsed is not None and parsed.tzinfo is not None, f'{where}: 시간대가 있는 ISO 8601 시각이 필요합니다')
    return parsed


def parse_recipe(content, where):
    recipe = parse_json(content, where)
    fields(recipe, RECIPE_FIELDS, set(), where)
    text(recipe['check'], f'{where}.check')
    matches(SHA256, recipe['input_hash'], f'{where}.input_hash')
    require(recipe['seed'] is None or type(recipe['seed']) is int, f'{where}.seed: 정수나 null이 필요합니다')
    require(unique_ids(recipe['sources'], f'{where}.sources'), f'{where}.sources: 검사 소스가 필요합니다')
    return recipe


def require_seed(kind, seed, where):
    require(seed is not None or kind != 'generated', f'{where}: 생성 검사는 정수 seed를 고정해야 합니다')


def source_hashes(repository, revision, paths, where):
    """The hashes of the sources a revision holds, and the paths it lacks."""
    held, missing = {}, []
    for path in paths:
        body = committed(repository, revision, path, where)
        if body is None:
            missing.append(path)
        else:
            held[path] = hashlib.sha256(body).hexdigest()
    return held, missing


def load_recipe(repository, cutoff, path, kind, where):
    """The condition a recipe fixes: check, input hash, seed and the sources as the cutoff holds them."""
    content = committed(repository, cutoff, path, where)
    require(content is not None, f'{where}: cutoff에 없는 레시피입니다: {path}')
    recipe = parse_recipe(content, where)
    require_seed(kind, recipe['seed'], where)
    sources, missing = source_hashes(repository, cutoff, recipe['sources'], where)
    require(not missing, f'{where}: cutoff에 없는 검사 소스입니다: {", ".join(missing)}')
    return recipe['check'], recipe['input_hash'], recipe['seed'], sources


def recipes_held(repository, revision, folder):
    """The recipes directly in a folder of a commit, and the other JSON files there."""
    listed = git(repository, 'ls-tree', '--full-tree', '-z', revision,
                 *([] if folder == '.' else ['--', f'{folder}/']))
    require(listed.returncode == 0, f'{folder}: {revision}의 파일 목록을 읽을 수 없습니다')
    recipes, ignored = {}, []
    for entry in listed.stdout.decode('utf-8').split('\0'):
        meta, _, path = entry.partition('\t')
        if not path.endswith('.json') or meta.split()[1] != 'blob':
            continue
        try:
            recipes[path] = parse_recipe(committed(repository, revision, path, path), path)
        except ValueError:
            ignored.append(path)
    return recipes, ignored


def verify_baseline(spec, folder, repository, cutoff, disclosed, replayed, where):
    """A baseline kept before the disclosure must have run what Git froze, and its logs must be unchanged."""
    fields(spec, {'file', 'sha256'}, set(), where)
    path = folder / text(spec['file'], f'{where}.file')
    matches(SHA256, spec['sha256'], f'{where}.sha256')
    content = path.read_bytes()
    require(hashlib.sha256(content).hexdigest() == spec['sha256'], f'{where}: 기준선 지문 불일치: {spec["file"]}')
    record = parse_json(content, where)
    fields(record, BASELINE_FIELDS, set(), where)
    require(record['version'] == BASELINE_VERSION, f'{where}: 지원하지 않는 기준선 version입니다')
    require(record['commit'] == cutoff, f'{where}: 기준선의 커밋이 cutoff와 다릅니다')
    require(moment(record['recorded_at'], f'{where}.recorded_at') < disclosed,
            f'{where}: disclosed_at 이후에 기록한 기준선은 발견 전 근거가 아닙니다')
    recipes = mapping(record['recipes'], f'{where}.recipes')
    for recipe, (check, input_hash, seed, sources) in replayed.items():
        label = f'{where}.recipes[{recipe}]'
        require(recipe in recipes, f'{label}: 기준선에 없는 레시피입니다')
        entry = recipes[recipe]
        fields(entry, RECIPE_FIELDS | {'log'}, set(), label)
        frozen = check, input_hash, seed, sources
        require((entry['check'], entry['input_hash'], entry['seed'], entry['sources']) == frozen,
                f'{label}: 기준선과 cutoff의 조건이 다릅니다')
        require(entry['log'] is not None, f'{label}: 발견 전에 통과한 실행이 없습니다')
        matches(SHA256, entry['log'], f'{label}.log')
        log = (path.parent / 'logs' / f'{entry["log"]}.log').read_bytes()
        require(hashlib.sha256(log).hexdigest() == entry['log'], f'{label}: 보관한 로그가 바뀌었습니다')
        found = passing_run(log, label)
        ran = commit(repository, found['revision'], f'{label}.revision')
        require(ran == cutoff or precedes(repository, ran, cutoff), f'{label}: 실행한 제품 버전이 cutoff의 이력에 없습니다')
        require((found['check'], found['input_hash'], found['seed'], found['sources']) == frozen,
                f'{label}: 보관한 실행이 고정한 조건과 다릅니다')
    return {'sha256': spec['sha256'], 'recorded_at': record['recorded_at']}


def frozen_recipes(key, defect, sides, repository, folder):
    """What each pre-discovery side must replay, read from Git as the cutoff holds it,
    and what the report says about the discovery: unreplayed recipes beside them and any baseline."""
    early = {name for name in defect['sides'] if sides[name]['provenance'] == 'pre-discovery'}
    if not early:
        require('discovery' not in defect, f'{key}: pre-discovery 검사가 없으면 discovery를 적지 않습니다')
        return {}, None
    where = f'{key}.discovery'
    require('discovery' in defect, f'{key}: pre-discovery 검사에는 discovery가 필요합니다')
    discovery = defect['discovery']
    fields(discovery, {'cutoff', 'disclosed_at', 'record', 'recipes'}, {'baseline'}, where)
    cutoff = commit(repository, discovery['cutoff'], f'{where}.cutoff')
    require(precedes(repository, cutoff, defect['old']), f'{where}.cutoff: old보다 앞선 조상 커밋이어야 합니다')
    text(discovery['record'], f'{where}.record')
    disclosed = moment(discovery['disclosed_at'], f'{where}.disclosed_at')
    made = git(repository, 'log', '-1', '--no-show-signature', '--format=%ct', cutoff)
    require(int(made.stdout) < disclosed.timestamp(), f'{where}: cutoff 커밋 시각이 disclosed_at보다 앞서야 합니다')

    recipes = mapping(discovery['recipes'], f'{where}.recipes')
    require(recipes.keys() == early, f'{where}.recipes: pre-discovery 검사마다 하나씩 필요합니다: {sorted(early)}')
    frozen, replayed = {}, {}
    for name, path in recipes.items():
        label = f'{where}.recipes.{name}'
        condition = load_recipe(repository, cutoff, text(path, label), sides[name]['kind'], label)
        frozen[key, name] = replayed[PurePosixPath(path).as_posix()] = condition
    folders = {PurePosixPath(path).parent.as_posix() for path in replayed}
    held = {path for parent in folders for path in recipes_held(repository, cutoff, parent)[0]}
    notes = {'unreplayed': sorted(held - replayed.keys())}
    if 'baseline' in discovery:
        notes['baseline'] = verify_baseline(discovery['baseline'], folder, repository, cutoff, disclosed, replayed,
                                            f'{where}.baseline')
    return frozen, notes


def declarations(data, repository, folder):
    """Sides, defects, frozen recipes and what the report says about each discovery.
    Every revision pair must be real and ordered in the product history."""
    sides = mapping(data['sides'], 'sides')
    for name, side in sides.items():
        text(name, 'sides')
        fields(side, {'kind', 'provenance'}, set(), name)
        require(side['kind'] in KINDS, f'{name}.kind: {KINDS} 중 하나여야 합니다')
        require(side['provenance'] in PROVENANCE, f'{name}.provenance: {PROVENANCE} 중 하나여야 합니다')
    defects, seen, frozen, notes = mapping(data['defects'], 'defects'), set(), {}, {}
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
        replayed, notes[key] = frozen_recipes(key, defect, sides, repository, folder)
        frozen.update(replayed)
    used = {name for defect in defects.values() for name in defect['sides']}
    require(used == sides.keys(), f'비교할 결함이 없는 검사입니다: {sorted(sides.keys() - used)}')
    return sides, defects, frozen, notes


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
            run, found = runs.get((key, side, number, version), (None, None))
            row[f'{version}_ns'] = None if run is None else run['duration_ns']
            row[f'{version}_cases'] = None if found is None else found['cases']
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
        for unit in ('ns', 'cases'):
            result[f'median_{version}_{unit}'] = (None if blocked
                                                  else median(row[f'{version}_{unit}'] for row in rounds))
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
    sides, defects, frozen, notes = declarations(data, repository, folder)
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
            report[key]['discovery'] = {**{name: defect['discovery'][name]
                                           for name in ('cutoff', 'disclosed_at', 'record')}, **notes[key]}
    return {'rounds': data['rounds'], 'defects': report,
            'sides': {name: side_totals(name, spec, report) for name, spec in sides.items()}}


def archives(paths):
    """Each history's report, refusing a log or a historical defect that an earlier one already holds."""
    files, hashes, seen_ids, seen_violations = set(), set(), set(), set()
    for path in paths:
        report = evaluate(path, files=files, hashes=hashes)
        for key, defect in report['defects'].items():
            # A copy with fewer sides must not be mistaken for a new example.
            identity = defect['old'], defect['fixed'], key
            violations = {(defect['old'], defect['fixed'], side['expected']) for side in defect['sides'].values()}
            require(identity not in seen_ids and seen_violations.isdisjoint(violations),
                    f'{key}: 이미 집계한 수정 전후와 결함입니다')
            seen_ids.add(identity)
            seen_violations.update(violations)
        yield path, report


def pair_group(left, right):
    """Which of two outcomes detected the defect, or None unless both are stable."""
    if left not in ('detected', 'missed') or right not in ('detected', 'missed'):
        return None
    if left == right:
        return 'both' if left == 'detected' else 'neither'
    return 'left_only' if left == 'detected' else 'right_only'


def empty_groups():
    return {key: [] for key in ('both', 'left_only', 'right_only', 'neither')}


def cohort_outcome(outcomes):
    """One detection is enough; a miss needs every check of the cohort to be judged."""
    if not outcomes:
        return 'absent'
    return next(outcome for outcome in ('detected', 'inconclusive', 'unstable', 'missed') if outcome in outcomes)


def cohorts(paths):
    """Detection per provenance. A check written later never counts for an earlier cohort."""
    reports, samples, unreplayed, unanchored = [], {}, {}, []
    for path, report in archives(paths):
        reports.append({'file': str(path), **report})
        for key, defect in report['defects'].items():
            sample = f'{len(reports)}:{key}'
            samples[sample] = {
                provenance: cohort_outcome({side['outcome'] for side in defect['sides'].values()
                                            if side['provenance'] == provenance})
                for provenance in PROVENANCE}
            if left_out := defect.get('discovery', {}).get('unreplayed'):
                unreplayed[sample] = left_out
            if 'discovery' in defect and 'baseline' not in defect['discovery']:
                unanchored.append(sample)
    early, *later = PROVENANCE
    pairs = []
    for other in later:
        groups, excluded = empty_groups(), {}
        for sample, row in samples.items():
            group = pair_group(row[early], row[other])
            if group is None:
                excluded[sample] = {early: row[early], other: row[other]}
            else:
                groups[group].append(sample)
        pairs.append({'left': early, 'right': other, 'groups': groups, 'excluded': excluded})
    return {'cohorts': {'total': len(samples), 'provenance': {
        provenance: {outcome: [sample for sample, row in samples.items() if row[provenance] == outcome]
                     for outcome in (*OUTCOMES, 'absent')}
        for provenance in PROVENANCE}, 'pairs': pairs, 'unreplayed': unreplayed,
        'without_baseline': unanchored}, 'archives': reports}


def compare(paths, left, right):
    """Count each historical defect once, not once per check, archive or repetition."""
    require(left != right, '서로 다른 검사 두 개가 필요합니다')
    reports, labels = [], {}
    groups = empty_groups()
    excluded, costs, totals = {}, {}, []
    for path, report in archives(paths):
        reports.append({'file': str(path), **report})
        for name in (left, right):
            if name in report['sides']:
                side = report['sides'][name]
                label = {field: side[field] for field in ('kind', 'provenance')}
                require(labels.setdefault(name, label) == label,
                        f'{name}: 이력마다 검사 종류나 작성 시점이 다릅니다: 앞선 이력 {labels[name]}, {path} {label}')
        costed = {}
        for key, defect in report['defects'].items():
            sides = defect['sides']
            sample = f'{len(reports)}:{key}'
            outcomes = {name: sides[name]['outcome'] if name in sides else 'absent' for name in (left, right)}
            group = pair_group(outcomes[left], outcomes[right])
            if group is None:
                excluded[sample] = outcomes
                continue
            groups[group].append(sample)
            blocked = sides[left]['median_blocked'] or sides[right]['median_blocked']
            costs[sample] = {
                **{name: {'outcome': sides[name]['outcome'],
                          **{f'median_{version}_{unit}': sides[name][f'median_{version}_{unit}']
                             for version in VERSIONS for unit in ('ns', 'cases')}} for name in (left, right)},
                'delta_ns': None if blocked else {
                    version: sides[right][f'median_{version}_ns'] - sides[left][f'median_{version}_ns']
                    for version in VERSIONS},
                'blocked': blocked}
            if not blocked:
                costed[key] = defect
        # Totals cover the same defects for both sides; a side's own archive totals may cover more.
        both = {name: side_totals(name, labels[name], costed) for name in (left, right)} if costed else None
        totals.append({
            'file': str(path), 'defects': sorted(costed), 'omitted': sorted(report['defects'].keys() - costed.keys()),
            'sides': both,
            'delta_ns': None if both is None else {
                version: both[right][f'median_{version}_ns'] - both[left][f'median_{version}_ns']
                for version in VERSIONS}})
    require(len(labels) == 2,
            f'비교할 두 검사 이름을 모두 이력에서 확인해야 합니다. 없는 검사: {sorted({left, right} - labels.keys())}')
    require(labels[left]['provenance'] == labels[right]['provenance'],
            '발견 전 검사·당시 검사·사후 회귀 시험은 따로 비교하세요: '
            f"{left}={labels[left]['provenance']}, {right}={labels[right]['provenance']}")
    count = sum(map(len, groups.values()))
    paired = {'left': left, 'right': right, 'sides': labels, 'total': count + len(excluded), 'paired': count,
              'detected': {left: len(groups['both']) + len(groups['left_only']),
                           right: len(groups['both']) + len(groups['right_only'])},
              'groups': groups, 'excluded': excluded, 'cost': {'defects': costs, 'archives': totals}}
    return {'comparison': paired, 'archives': reports}


def toplevel(repository):
    found = git(repository, 'rev-parse', '--show-toplevel')
    require(found.returncode == 0, f'Git 작업 트리가 아닙니다: {repository}')
    return Path(found.stdout.decode('utf-8').strip())


def committed_at(repository, revision):
    return git(repository, 'log', '-1', '--no-show-signature', '--format=%cI', revision).stdout.decode().strip()


def pins(repository, revision, folder):
    """Export what a commit fixes for a later replay."""
    root = toplevel(repository)
    commit(root, revision, '--pins')
    folder = PurePosixPath(relative(folder, '--recipe')).as_posix()
    recipes, ignored = recipes_held(root, revision, folder)
    require(recipes, f'--recipe: {revision}의 {folder}에 레시피가 없습니다')
    held, broken = {}, {}
    for path, recipe in recipes.items():
        sources, missing = source_hashes(root, revision, recipe['sources'], path)
        if missing:
            broken[path] = missing
        else:
            held[path] = {**recipe, 'sources': sources}
    return {'commit': revision, 'committed_at': committed_at(root, revision), 'folder': folder,
            'recipes': held, 'broken': broken, 'ignored': ignored}


def passing_run(content, log):
    """The receipt of a real run that a recipe may fix. A violation is a defect already seen."""
    found = receipt(content, f'{log} 판정 줄')
    require(found is not None, f'{log}: HISTORY_RECEIPT 판정 줄이 정확히 하나 필요합니다')
    require(found['status'] == 'passed' and found['cases'], f'{log}: 판정 건수가 있는 정상 통과 실행이 필요합니다')
    return found


def publish(path, content):
    """Create a file atomically and never replace one: an existing file must already hold this content."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        temporary = Path(staging) / path.name
        with temporary.open('wb') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            require(path.read_bytes() == content, f'{path}: 보관한 파일이 바뀌었습니다. 덮어쓰지 않습니다')


def archive_pins(repository, revision, folder, store, logs):
    """Keep what a commit fixed together with the passing runs of it, in a store that never replaces a file."""
    pinned = pins(repository, revision, folder)
    require(not pinned['broken'], f'--archive: 검사 소스가 없는 레시피가 있습니다: {pinned["broken"]}')
    root = toplevel(repository)
    recipes = {path: {**recipe, 'log': None} for path, recipe in pinned['recipes'].items()}
    kept = {}
    for log in logs:
        content = log.read_bytes()
        found = passing_run(content, log)
        ran = commit(root, found['revision'], f'{log}.revision')
        require(ran == revision or precedes(root, ran, revision),
                f'{log}: 실행한 제품 버전이 {revision}의 이력에 없습니다')
        ran_recipes = [path for path, recipe in recipes.items()
                       if all(recipe[name] == found[name] for name in ('check', 'input_hash', 'seed', 'sources'))]
        require(ran_recipes, f'{log}: 이 커밋의 {folder}에 고정한 레시피의 실행이 아닙니다')
        digest = hashlib.sha256(content).hexdigest()
        for path in ran_recipes:
            require(recipes[path]['log'] in (None, digest), f'{log}: {path}의 실행 로그가 둘 이상입니다')
            recipes[path]['log'] = digest
        kept[digest] = content

    record = {'version': BASELINE_VERSION, 'commit': revision, 'committed_at': pinned['committed_at'],
              'folder': pinned['folder'], 'recipes': recipes}
    identity = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:16]
    target = store / f'{revision[:12]}-{identity}.json'
    for digest, content in kept.items():
        publish(store / 'logs' / f'{digest}.log', content)
    added = not target.exists()
    if added:
        record['recorded_at'] = datetime.now(timezone.utc).isoformat()
        publish(target, (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    content = target.read_bytes()
    held = parse_json(content, str(target))
    fields(held, BASELINE_FIELDS, set(), str(target))
    require({**record, 'recorded_at': held['recorded_at']} == held,
            f'{target}: 보관한 기준선이 바뀌었습니다. 덮어쓰지 않습니다')
    return {'baseline': target.as_posix(), 'sha256': hashlib.sha256(content).hexdigest(), 'added': added,
            'commit': revision, 'recorded_at': held['recorded_at'],
            'proven': sorted(path for path, recipe in recipes.items() if recipe['log']),
            'unproven': sorted(path for path, recipe in recipes.items() if not recipe['log'])}


def freeze(repository, recipe, log, kind):
    """Write the recipe of one passing run, only while the working tree still holds the sources it executed."""
    root = toplevel(repository)
    found = passing_run(log.read_bytes(), log)
    commit(root, found['revision'], f'{log}.revision')
    require_seed(kind, found['seed'], str(log))
    target = root / relative(recipe, '--recipe')
    require(recipe not in found['sources'], f'--recipe: 검사 소스를 레시피로 덮어쓸 수 없습니다: {recipe}')
    for source, digest in found['sources'].items():
        path = root / relative(source, f'{log}.sources')
        require(path.is_file() and normalized_hash(path.read_bytes()) == digest,
                f'{source}: 실행한 검사 소스와 작업 트리의 파일이 다릅니다')
    if target.exists():
        parse_recipe(target.read_bytes(), f'--recipe: 레시피가 아닌 파일은 덮어쓰지 않습니다: {recipe}')
    data = {'check': found['check'], 'input_hash': found['input_hash'], 'seed': found['seed'],
            'sources': sorted(found['sources'])}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return {'recipe': recipe, 'revision': found['revision'], **data}


def prove(repository, cutoff, recipe, log, kind):
    """Show that a commit holds the recipe and sources of a run made on that commit or before it."""
    root = toplevel(repository)
    commit(root, cutoff, '--prove')
    check, input_hash, seed, sources = load_recipe(root, cutoff, recipe, kind, '--recipe')
    found = passing_run(log.read_bytes(), log)
    ran = commit(root, found['revision'], f'{log}.revision')
    require(ran == cutoff or precedes(root, ran, cutoff), f'{log}: 실행한 제품 버전이 {cutoff}의 이력에 없습니다')
    require((found['check'], found['input_hash'], found['seed']) == (check, input_hash, seed),
            f'{log}: cutoff에 고정한 검사·입력·시드와 다릅니다')
    require(found['sources'] == sources, f'{log}: cutoff에 고정한 검사 소스와 실행한 소스가 다릅니다')
    return {'cutoff': cutoff, 'committed_at': committed_at(root, cutoff), 'recipe': recipe, 'revision': ran,
            'check': check, 'input_hash': input_hash, 'seed': seed, 'sources': sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('files', nargs='*', type=Path, help='history file (JSON)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--compare', nargs=2, metavar=('LEFT', 'RIGHT'),
                      help='같은 결함에 대한 두 검사의 검출 결과와 실행 시간 비교')
    mode.add_argument('--cohorts', action='store_true', help='발견 전 검사를 당시·사후 검사와 섞지 않고 검출 비교')
    mode.add_argument('--freeze', action='store_true', help='정상 통과 로그에서 발견 전 레시피 작성')
    mode.add_argument('--prove', metavar='COMMIT', help='커밋한 레시피와 실행 로그의 일치 확인')
    mode.add_argument('--pins', metavar='COMMIT', help='커밋이 보관한 발견 전 레시피 내보내기')
    parser.add_argument('--repository', type=Path, help='--freeze, --prove, --pins의 제품 저장소')
    parser.add_argument('--recipe', help='--freeze, --prove의 레시피 경로, --pins의 레시피 폴더 (저장소 루트 기준)')
    parser.add_argument('--log', type=Path, action='append',
                        help='--freeze, --prove의 실행 로그, --archive의 통과 로그 (--archive에서 반복 가능)')
    parser.add_argument('--kind', choices=KINDS, help='--freeze, --prove의 검사 종류')
    parser.add_argument('--archive', type=Path, metavar='STORE',
                        help='--pins 결과와 통과 로그를 덮어쓰지 않는 기준선으로 보관')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    recipe_options = args.repository, args.recipe, args.log, args.kind
    if args.freeze or args.prove is not None:
        if args.files or args.archive or None in recipe_options or len(args.log) != 1:
            parser.error('--freeze와 --prove에는 이력 없이 --repository, --recipe, --log, --kind가 하나씩 필요합니다')
    elif args.pins is not None:
        if args.files or None in recipe_options[:2] or args.kind or (args.archive is None) != (args.log is None):
            parser.error('--pins에는 이력 없이 --repository, --recipe를 씁니다. --archive와 --log는 함께 씁니다')
    elif not args.files or args.archive or any(value is not None for value in recipe_options):
        parser.error('이력 파일이 필요합니다. --repository, --recipe는 --freeze, --prove, --pins에, '
                     '--log, --kind는 --freeze, --prove에, --archive는 --pins에 씁니다')
    try:
        if args.archive:
            report = archive_pins(args.repository, args.pins, args.recipe, args.archive, args.log)
            incomplete = bool(report['unproven'])
        elif args.pins is not None:
            report = pins(args.repository, args.pins, args.recipe)
            incomplete = bool(report['broken'])
        elif args.freeze:
            report, incomplete = freeze(args.repository, args.recipe, args.log[0], args.kind), False
        elif args.prove is not None:
            report, incomplete = prove(args.repository, args.prove, args.recipe, args.log[0], args.kind), False
        elif args.compare:
            report = compare(args.files, *args.compare)
            incomplete = bool(report['comparison']['excluded'])
        elif args.cohorts:
            report = cohorts(args.files)
            early = report['cohorts']['provenance']['pre-discovery']
            incomplete = any(early[outcome] for outcome in ('inconclusive', 'unstable', 'absent'))
        else:
            if len(args.files) != 1:
                parser.error('여러 이력을 함께 볼 때는 --compare나 --cohorts가 필요합니다')
            report = evaluate(args.files[0])
            incomplete = any(side['inconclusive'] or side['unstable'] for side in report['sides'].values())
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(incomplete)


if __name__ == '__main__':
    sys.exit(main())
