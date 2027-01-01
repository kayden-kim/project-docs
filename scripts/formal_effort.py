# /// script
# requires-python = ">=3.11"
# ///
"""Record and count work intervals for rule changes. Omitted effort is unknown, never zero.

Each JSON array entry describes one uninterrupted interval:
  {"rule":"credit", "change":"retry", "actor":"A", "kind":"human", "activity":"review",
   "start":"2026-01-01T09:00:00+09:00", "end":"2026-01-01T09:05:00+09:00"}
An entry without "end" is unfinished: it is listed, never counted.
"product" is optional. Every entry of one rule and change names the same product, or none does.

Record while working, with the current UTC clock:
  FILE --rule credit --start --change retry --actor A --kind human --activity review [--product store]
  FILE --rule credit --stop --actor A [--change retry]
  FILE --rule credit --run --change retry --actor ci --activity verify [--waiter A] [--product store] -- CMD...
  FILE --rule credit --status          unfinished entries of the rule
  FILE --rule credit                   time per change; reads only
  FILE --rule credit --compare PLAN    paired changes before and after adoption; reads only
  FILE --rule credit --archive DIR --side SIDE.json    keep one completed change; see below
  FILE --rule credit --status --archive DIR            also what is not archived yet; reads only
Summary, --status, --compare and --archive also accept several record files (FILE FILE ...) and read them as
one record. A FILE may be an archive folder, which stands for the entries in it.

PLAN (JSON): {"product":"store","rule":"credit","adopted_at":"2026-01-01T00:00Z",
 "pairs":[{"basis":"same retry rule and review steps","before":SIDE,"after":SIDE}]}
SIDE: {"change":"retry","scope":["R1"],"detected":["D1"],"evidence":"run ID or report path"}.
Both sides need the same scope and known detections. Compare a kind only for the same set
of recorded activities. Unrecorded categories stay null.
Each pair's `not_measured` names why a kind has no delta: a change without a finished interval of that kind
(record it during the next change; past time is not reconstructed), a declared participant without one,
different activities, or a blocked pair.
The intervals of both changes must name the plan's product, otherwise the pair is blocked.
One evidence value cannot support both a before and an after side, in any pair.
A SIDE may also declare who took part: "actors": {"human":["A"], "agent":["main","worker"]}. A declared person
or agent without a finished interval of that kind withholds its delta and is listed in
`coverage.missing_actors` with the reason. Without a declaration on both sides a delta covers only the recorded
actors, and the pair is listed in `recorded_actors_only`. No time is filled in for a missing actor, idle time
or automation. `coverage.kinds` totals `before`, `after` and `delta` over the `measured` pairs of each kind
only, and names why each other pair is not in the total. Elapsed totals add the changes' own elapsed times.
Record files are working files. When a change is done, --archive keeps it in DIR, outside disposable folders
such as `.work/`: SIDE.json is that change's SIDE as the plan will use it (change, scope, detected, evidence,
optional actors), written while the facts are at hand. The change needs finished intervals only, all naming a
product. The entry holds those intervals (kind keeps human and agent apart), the SIDE, and the name and
SHA-256 of each file read. Entries are never replaced: repeating the command adds nothing, and an archived
change with different intervals or SIDE is rejected, so give later work a new change ID. --status --archive
lists finished changes without an entry (`unarchived`) and changes that gained or altered intervals after
archiving (`changed_after_archive`, exit 1).
Reading an entry checks its own `sha256`, that records of its change in other files are among the archived
ones, and that a plan's SIDE states the same scope, detected, evidence and actors. The `sha256` detects
alteration only against a copy kept elsewhere or an edit that did not recompute it.

An actor has at most one unfinished entry. To record a pause, stop, then start kind wait
with the same actor identifier. No inference from Git history.

--run times one command without a shell: an `automation` interval for --actor and, only when named, a `wait`
interval for --waiter, who must have no unfinished entry. It never records human or agent work. The command
keeps stdin, stdout and stderr; the recorded entries go to stderr. A failed command's time counts and its
exit code is returned. Nothing is recorded for a command that could not start (2). A recorder that is killed
leaves unfinished entries.
"""

import argparse
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

sys.dont_write_bytecode = True
from formal_contract import fields, read, read_inventory, text, unique_ids


KINDS = ('human', 'agent', 'automation', 'wait')
PEOPLE = KINDS[:2]
SIDES = ('before', 'after')
METRICS = ('actor_seconds', 'elapsed_seconds')
KEYS = {'rule', 'change', 'actor', 'kind', 'activity', 'start'}
ARCHIVE_VERSION = 1
ARCHIVE_FIELDS = {'version', 'product', 'rule', 'side', 'records', 'sources', 'archived_at', 'sha256'}
UNBOUNDED = datetime.max.replace(tzinfo=timezone.utc)
WAIT_SECONDS = 10


def instant(value):
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError(f'시간대가 필요합니다: {value}')
    return moment.astimezone(timezone.utc)


def seconds(intervals):
    """Time in the union of the given half-open intervals."""
    end = None
    total = 0
    for start, stop in sorted(intervals):
        if end is None or end < stop:
            total += (stop - (start if end is None else max(start, end))).total_seconds()
            end = stop
    return round(total, 6)


def cost(by_actor):
    if not by_actor:
        return None
    actors = {actor: seconds(rows) for actor, rows in by_actor.items()}
    return {'actor_seconds': round(sum(actors.values()), 6),
            'elapsed_seconds': seconds(row for rows in by_actor.values() for row in rows), 'actors': actors}


def parse(records, *, additions=()):
    """Validate every entry. Returns (row, start, end) for each; end is None while unfinished."""
    if not isinstance(records, list):
        raise ValueError('작업 기록은 배열이어야 합니다')
    parsed, timeline, unfinished, products = [], defaultdict(list), set(), {}
    for index, row in enumerate(chain(records, additions)):
        where = f'기록 {index + 1}'
        fields(row, KEYS, {'end', 'product'}, where)
        for key, value in row.items():
            text(value, f'{where}.{key}')
        product = row.get('product')
        if products.setdefault((row['rule'], row['change']), product) != product:
            raise ValueError(f'{where}: {row["rule"]}/{row["change"]}의 제품 식별이 다르거나 일부에만 있습니다')
        start = instant(row['start'])
        end = instant(row['end']) if 'end' in row else None
        kind, actor = row['kind'], row['actor']
        if kind not in KINDS or end is not None and start >= end:
            raise ValueError(f'{where}: 작업 종류 또는 시작·종료 시각이 잘못됐습니다')
        if end is None:
            if actor in unfinished:
                raise ValueError(f'{actor}: 미완료 기록이 둘 이상입니다')
            unfinished.add(actor)
        parsed.append((row, start, end))
        timeline[actor].append((start, end or UNBOUNDED, (row['rule'], row['change'], kind)))
    for actor, intervals in timeline.items():
        latest = previous = None
        for start, end, key in sorted(intervals):
            if latest is not None and start < latest and key != previous:
                raise ValueError(f'{actor}: 같은 시각에 작업 대상이나 종류가 다릅니다: {previous}, {key}')
            if latest is None or end > latest:
                latest, previous = end, key
    return parsed


def measure(records, rule):
    return _summary(parse(records), rule)


def _summary(parsed, rule):
    changes, unfinished = {}, []
    for row, start, end in parsed:
        if row['rule'] != rule:
            continue
        if end is None:
            unfinished.append(row)
            continue
        group = changes.setdefault(row['change'], {})
        group.setdefault(row['kind'], defaultdict(list))[row['actor']].append((start, end))
    if not changes and not unfinished:
        raise ValueError(f'{rule}: 해당 규칙의 작업 기록이 없습니다')
    return {'rule': rule, 'changes': {change: {kind: cost(group.get(kind)) for kind in KINDS}
                                     for change, group in changes.items()},
            'unfinished': unfinished}


def check_side(side, where):
    """One side of a comparison in a canonical order, as stated; nothing is filled in."""
    fields(side, {'change', 'scope', 'detected', 'evidence'}, {'actors'}, where)
    checked = {name: text(side[name], f'{where}.{name}') for name in ('change', 'evidence')}
    for name in ('scope', 'detected'):
        checked[name] = unique_ids(side[name], f'{where}.{name}')
    if 'actors' in side:
        declared = side['actors']
        fields(declared, set(), set(PEOPLE), f'{where}.actors')
        if not declared:
            raise ValueError(f'{where}.actors: human이나 agent의 참여자가 필요합니다')
        checked['actors'] = {}
        for kind, names in declared.items():
            checked['actors'][kind] = unique_ids(names, f'{where}.actors.{kind}')
            if not checked['actors'][kind]:
                raise ValueError(f'{where}.actors.{kind}: 참여자가 필요합니다')
    return checked


def fingerprint(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def load_entry(path, entry):
    """An archived change as written, or an error when it was altered."""
    fields(entry, ARCHIVE_FIELDS, set(), path.name)
    if entry['version'] != ARCHIVE_VERSION:
        raise ValueError(f'{path.name}: 지원하지 않는 보관 version입니다')
    if fingerprint({name: value for name, value in entry.items() if name != 'sha256'}) != entry['sha256']:
        raise ValueError(f'{path.name}: 보관한 기록이 바뀌었습니다')
    change = check_side(entry['side'], f'{path.name}.side')['change']
    identity = entry['rule'], change, text(entry['product'], 'product')
    if any((row['rule'], row['change'], row.get('product')) != identity or end is None
           for row, _, end in parse(entry['records'])):
        raise ValueError(f'{path.name}: 보관한 구간과 변경 식별이 다릅니다')
    return entry


def gather(paths):
    """Rows of all record files and archive entries, the entries by (rule, change), and the files read."""
    rows, entries, sources = [], {}, []
    for path in paths:
        files = sorted(path.glob('*.json')) if path.is_dir() else [path]
        if not files:
            raise ValueError(f'{path}: 보관한 기록이 없습니다')
        for file in files:
            found, digest = read_inventory(file)
            if isinstance(found, dict):
                entry = load_entry(file, found)
                key = entry['rule'], entry['side']['change']
                entries[key] = entry
                rows.extend(entry['records'])
            elif isinstance(found, list):
                rows.extend(found)
            else:
                raise ValueError(f'{file}: 작업 기록은 배열이어야 합니다')
            sources.append({'file': file.name, 'sha256': digest})
    return rows, entries, sources


def altered(rows, entries):
    """Archived changes whose intervals in the given records are not all among the archived ones."""
    kept = {key: {fingerprint(row) for row in entry['records']} for key, entry in entries.items()}
    return sorted({(row['rule'], row['change']) for row, _, _ in parse(rows)
                   if (row['rule'], row['change']) in kept and fingerprint(row) not in kept[row['rule'], row['change']]})


def archive(folder, rows, sources, rule, side, now):
    """Keep one completed change for later comparisons. An existing entry is never replaced."""
    side = check_side(side, 'side')
    change = side['change']
    selected = {fingerprint(row): (start, row['actor'], row, end) for row, start, end in parse(rows)
                if row['rule'] == rule and row['change'] == change}
    if not selected:
        raise ValueError(f'{rule}/{change}: 보관할 작업 기록이 없습니다')
    if any(end is None for *_, end in selected.values()):
        raise ValueError(f'{rule}/{change}: 미종료 구간이 있어 완료한 변경이 아닙니다')
    ordered = [selected[key][2] for key in sorted(selected, key=lambda key: (*selected[key][:2], key))]
    product = ordered[0].get('product')
    if product is None:
        raise ValueError(f'{rule}/{change}: 제품 식별이 없는 기록은 비교에 다시 쓸 수 없습니다')
    content = {'version': ARCHIVE_VERSION, 'product': product, 'rule': rule, 'side': side, 'records': ordered}
    folder.mkdir(parents=True, exist_ok=True)
    path = folder.resolve() / f'{fingerprint([product, rule, change])[:32]}.json'
    with exclusive(path):
        added = not path.exists()
        if added:
            entry = {**content, 'sources': sources, 'archived_at': now.isoformat()}
            entry['sha256'] = fingerprint(entry)
            save(path, entry)
        else:
            entry = load_entry(path, read(path))
            if {name: entry[name] for name in content} != content:
                raise ValueError(f'{rule}/{change}: 이미 보관한 변경과 다릅니다. 덮어쓰지 않습니다. '
                                 '추가 작업은 새 변경 ID로 기록하세요')
    return {'archived': path.as_posix(), 'sha256': entry['sha256'], 'added': added, 'change': change}


def pending(rows, folder, rule):
    """What the periodic check of an archive folder has to act on."""
    _, entries, _ = gather([folder]) if folder.is_dir() and any(folder.glob('*.json')) else ([], {}, [])
    parsed = [(row, end) for row, _, end in parse(rows) if row['rule'] == rule]
    unfinished = [row for row, end in parsed if end is None]
    finished = {row['change'] for row, _ in parsed} - {row['change'] for row in unfinished}
    changed = [change for _, change in altered(rows, {key: value for key, value in entries.items()
                                                     if key[0] == rule})]
    return {'rule': rule, 'unfinished': unfinished,
            'unarchived': sorted(change for change in finished if (rule, change) not in entries),
            'changed_after_archive': changed}


def compare(records, rule, plan, entries=None):
    """Match actual intervals by change; don't price a reduction in assurance as a saving."""
    entries = entries or {}
    fields(plan, {'product', 'rule', 'adopted_at', 'pairs'}, set(), '비교 계획')
    product = text(plan['product'], 'product')
    if plan['rule'] != rule or not isinstance(plan['pairs'], list) or not plan['pairs']:
        raise ValueError(f'{rule}: 같은 규칙의 도입 전후 변경 쌍이 필요합니다')
    adopted = instant(text(plan['adopted_at'], 'adopted_at'))
    parsed = parse(records)
    changes = _summary(parsed, rule)['changes']
    periods, products, activities = defaultdict(list), {}, defaultdict(set)
    finished, running = defaultdict(set), defaultdict(set)
    for row, start, end in parsed:
        if row['rule'] == rule:
            change = row['change']
            periods[change].append((start, end))
            products[change] = row.get('product')
            if end is None:
                running[change, row['kind']].add(row['actor'])
            else:
                finished[change, row['kind']].add(row['actor'])
                activities[change, row['kind']].add(row['activity'])

    pairs, seen, evidence_sides = [], set(), {}
    for pair in plan['pairs']:
        fields(pair, {'basis', 'before', 'after'}, set(), '변경 쌍')
        text(pair['basis'], 'basis')
        blocked, costs, missing_actors, archived = [], {}, [], {}
        for key in SIDES:
            side = check_side(pair[key], key)
            change, evidence = side['change'], side['evidence']
            if (rule, change) in entries:
                entry = entries[rule, change]
                if side != entry['side']:
                    raise ValueError(f'{change}: 보관한 범위·검출·근거·참여자와 비교 계획이 다릅니다')
                archived[key] = entry['sha256']
            if evidence_sides.setdefault(evidence, key) != key:
                raise ValueError(f'{evidence}: 같은 근거를 도입 전과 후에 함께 쓸 수 없습니다')
            for name in ('scope', 'detected'):
                if not side[name]:
                    blocked.append(f'{change}: {name} 근거 없음')
            for kind, names in pair[key].get('actors', {}).items():
                for actor in names:
                    if actor in running[change, kind]:
                        reason = '미종료 구간'
                    elif actor not in finished[change, kind]:
                        reason = '기록 없음'
                    else:
                        continue
                    missing_actors.append(
                        {'change': change, 'side': key, 'kind': kind, 'actor': actor, 'reason': reason})
            if change in seen:
                raise ValueError(f'{change}: 같은 변경을 두 번 비교할 수 없습니다')
            seen.add(change)
            if not periods[change]:
                blocked.append(f'{change}: 작업 기록 없음')
            elif products[change] is None:
                blocked.append(f'{change}: 작업 기록에 제품 식별 없음')
            elif products[change] != product:
                blocked.append(f'{change}: 작업 기록의 제품이 비교 계획과 다름: {products[change]}')
            for start, end in periods[change]:
                if (key == 'before' and (start >= adopted or (end is not None and end > adopted))
                        or key == 'after' and start < adopted):
                    raise ValueError(f'{change}: 도입 시점과 작업 구간이 맞지 않습니다')
                if end is None:
                    blocked.append(f'{change}: 미종료 구간')
            costs[key] = changes.get(change, {})
        for name in ('scope', 'detected'):
            if set(pair['before'][name]) != set(pair['after'][name]):
                blocked.append(f'도입 전후 {name} 불일치')

        delta, activity_changes, not_measured = {}, {}, {}
        for kind in KINDS:
            prior, latest = (activities[pair[key]['change'], kind] for key in SIDES)
            if prior != latest:
                activity_changes[kind] = {'before_only': sorted(prior - latest), 'after_only': sorted(latest - prior)}
            before, after = (costs[key].get(kind) for key in SIDES)
            missing = [pair[key]['change'] for key, found in zip(SIDES, (before, after)) if not found]
            absent = [f'{row["change"]}/{row["actor"]}({row["reason"]})' for row in missing_actors
                      if row['kind'] == kind]
            if missing:
                not_measured[kind] = f'완료 구간 없음: {", ".join(missing)}'
            elif absent:
                not_measured[kind] = f'참여자 기록 누락: {", ".join(absent)}'
            elif kind in activity_changes:
                not_measured[kind] = '활동 불일치'
            elif blocked:
                not_measured[kind] = '쌍 보류'
            delta[kind] = None if kind in not_measured else {
                metric: round(after[metric] - before[metric], 6) for metric in METRICS}
        if not blocked and not any(delta.values()):
            blocked.append('양쪽에서 같은 활동을 측정한 작업 종류 없음')
        pairs.append({**pair, 'costs': costs, 'activity_changes': activity_changes, 'blocked': blocked,
                      'delta': delta, 'not_measured': not_measured, 'missing_actors': missing_actors,
                      'archived': archived})
    return {**plan, 'pairs': pairs, 'coverage': coverage(pairs)}


def coverage(pairs):
    """Totals over exactly the pairs each kind was measured in, and who is missing from the rest."""
    named = {f'{pair["before"]["change"]}→{pair["after"]["change"]}': pair for pair in pairs}
    kinds = {}
    for kind in KINDS:
        measured = {name: pair for name, pair in named.items() if pair['delta'][kind]}
        total = None
        if measured:
            total = {key: {metric: round(sum(pair['costs'][key][kind][metric] for pair in measured.values()), 6)
                           for metric in METRICS} for key in SIDES}
            total['delta'] = {metric: round(total['after'][metric] - total['before'][metric], 6)
                              for metric in METRICS}
        kinds[kind] = {'measured': list(measured), 'total': total,
                       'not_measured': {name: pair['not_measured'][kind] for name, pair in named.items()
                                        if kind in pair['not_measured']}}
        if kind in PEOPLE:
            kinds[kind]['recorded_actors_only'] = [
                name for name, pair in measured.items()
                if not all(kind in pair[key].get('actors', {}) for key in SIDES)]
    return {'pairs': len(pairs), 'kinds': kinds,
            'missing_actors': [row for pair in pairs for row in pair['missing_actors']]}


def start(records, rule, change, actor, kind, activity, now, *, product=None):
    row = dict(rule=rule, change=change, actor=actor, kind=kind, activity=activity, start=now.isoformat())
    if product is not None:
        row['product'] = product
    parse(records, additions=(row,))
    records.append(row)
    return row


def stop(records, rule, actor, change, now):
    for row, begin, end in parse(records):
        if end is not None or row['actor'] != actor:
            continue
        if row['rule'] != rule or change not in (None, row['change']):
            raise ValueError(f'{actor}: 진행 중인 구간은 {row["rule"]}/{row["change"]}입니다')
        if now.tzinfo is None or now <= begin:
            raise ValueError(f'{actor}: 종료 시각이 시작 시각보다 늦어야 합니다')
        row['end'] = now.isoformat()
        return row
    raise ValueError(f'{actor}: 끝낼 구간이 없습니다')


def retry(action):
    """Windows refuses a locked or open file immediately; wait for the other process to let go."""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


@contextmanager
def exclusive(path):
    """One writer at a time. The OS drops the lock when its holder dies, so none is ever stale."""
    descriptor = os.open(f'{path}.lock', os.O_RDWR | os.O_CREAT, 0o666)
    try:
        if os.name == 'nt':
            retry(lambda: msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1))
            try:
                yield
            finally:
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
    finally:
        os.close(descriptor)


def save(path, records):
    """Publish the whole file at once; an interrupted write leaves the previous content."""
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temporary = Path(folder) / path.name
        with temporary.open('w', encoding='utf-8', newline='\n') as handle:
            json.dump(records, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        retry(lambda: os.replace(temporary, path))


def update(path, edit, *, create=False):
    """Apply edit(records, now) to the file, reading both the records and the clock under the lock."""
    path = path.resolve()
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        path.stat()
    with exclusive(path):
        records = read(path) if path.exists() else []
        row = edit(records, datetime.now(timezone.utc))
        save(path, records)
    return row


def run(path, command, *, rule, change, actor, activity, waiter=None, product=None):
    """Time one command as automation, and the named waiter as waiting. Returns its exit code and the entries."""
    program = shutil.which(command[0])
    if program is None:
        raise ValueError(f'실행 파일을 찾을 수 없습니다: {command[0]}')
    workers = [(actor, 'automation')] + ([] if waiter is None else [(waiter, 'wait')])
    opened = update(path, lambda records, now: [
        start(records, rule, change, who, kind, activity, now, product=product) for who, kind in workers],
        create=True)

    def own(records):
        # Another command may have stopped these and started new ones; only close what this run opened.
        for row in opened:
            if row not in records:
                raise ValueError(f'{row["actor"]}: 실행 중에 이 구간의 기록이 바뀌어 종료를 저장하지 않았습니다')

    def finish(records, now):
        own(records)
        # A monotonic duration: a clock adjustment during the command cannot stretch or reverse the interval.
        return [stop(records, rule, row['actor'], change, instant(row['start']) + elapsed) for row in opened]

    def discard(records, now):
        own(records)
        for row in opened:
            records.remove(row)

    launched, began = True, time.perf_counter()
    try:
        code = subprocess.call([program, *command[1:]])
    except OSError:
        launched = False
        raise
    finally:
        elapsed = timedelta(seconds=max(time.perf_counter() - began, 1e-6))
        closed = update(path, finish if launched else discard)
    return code, closed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('files', nargs='+', type=Path, metavar='FILE')
    parser.add_argument('--rule', required=True)
    mode = parser.add_mutually_exclusive_group()
    for name in ('start', 'stop', 'status'):
        mode.add_argument(f'--{name}', action='store_true')
    mode.add_argument('--run', action='store_true', help='-- 뒤 명령의 자동 실행·대기 시간 기록')
    mode.add_argument('--compare', type=Path, metavar='PLAN', help='도입 전후의 같은 규칙 변경 비용 비교')
    for name in ('change', 'actor', 'activity'):
        parser.add_argument(f'--{name}')
    parser.add_argument('--archive', type=Path, metavar='DIR',
                        help='완료한 변경을 덮어쓰지 않는 기록으로 보관 (--status와 함께 쓰면 미보관 확인)')
    parser.add_argument('--side', type=Path, metavar='FILE', help='--archive할 변경의 비교 SIDE(JSON)')
    parser.add_argument('--waiter', help='--run 동안 결과를 기다린 작업자')
    parser.add_argument('--product', help='--start, --run 구간의 제품 식별자')
    parser.add_argument('--kind', choices=KINDS)
    argv, command = sys.argv[1:], []
    if '--' in argv:
        split = argv.index('--')
        argv, command = argv[:split], argv[split + 1:]
    args = parser.parse_args(argv)

    action = next((name for name in ('start', 'stop', 'status', 'run', 'compare') if getattr(args, name)), 'summary')
    if args.archive is not None and action != 'status':
        if action != 'summary':
            parser.error('--archive는 단독이나 --status와 함께 씁니다')
        action = 'archive'
    if (action == 'archive') != (args.side is not None):
        parser.error('--archive에는 --side가 필요하고, --side는 --archive에만 씁니다')
    if (action == 'run') != bool(command):
        parser.error('--run에는 -- 뒤의 명령이 필요하고, 그 명령은 --run에만 씁니다')
    required, optional = {'start': (('change', 'actor', 'kind', 'activity'), ('product',)),
                          'run': (('change', 'actor', 'activity'), ('product', 'waiter')),
                          'stop': (('actor',), ('change',))}.get(action, ((), ()))
    if action in ('start', 'stop', 'run') and len(args.files) != 1:
        parser.error(f'--{action}은 기록 파일 하나에 씁니다')
    file = args.files[0]
    for name in ('change', 'actor', 'kind', 'activity', 'product', 'waiter'):
        given = getattr(args, name) is not None
        if name in required and not given:
            parser.error(f'--{action}에는 --{name}이 필요합니다')
        if given and name not in required + optional:
            parser.error(f'--{name}은 {"요약" if action == "summary" else f"--{action}"}에 쓸 수 없습니다')

    def records():
        rows, entries, sources = gather(args.files)
        if changed := altered(rows, entries):
            raise ValueError('보관 이후 구간이 추가되거나 바뀐 변경입니다: '
                             + ', '.join(f'{rule}/{change}' for rule, change in changed))
        return rows, entries, sources

    try:
        if action == 'run':
            code, rows = run(file, command, rule=args.rule, change=args.change, actor=args.actor,
                             activity=args.activity, waiter=args.waiter, product=args.product)
            print(json.dumps({'recorded': rows}, ensure_ascii=False), file=sys.stderr)
            return code if code >= 0 else 128 - code
        if action == 'start':
            report = {'started': update(file, lambda rows, now: start(
                rows, args.rule, args.change, args.actor, args.kind, args.activity, now,
                product=args.product), create=True)}
        elif action == 'stop':
            report = {'stopped': update(file, lambda rows, now: stop(
                rows, args.rule, args.actor, args.change, now))}
        elif action == 'compare':
            rows, entries, _ = records()
            report = compare(rows, args.rule, read(args.compare), entries)
        elif action == 'archive':
            rows, _, sources = records()
            report = archive(args.archive, rows, sources, args.rule, read(args.side),
                             datetime.now(timezone.utc))
        elif action == 'status' and args.archive is not None:
            report = pending(gather(args.files)[0], args.archive, args.rule)
        elif action == 'status':
            report = {'rule': args.rule, 'unfinished': [row for row, _, end in parse(records()[0])
                                                        if end is None and row['rule'] == args.rule]}
        else:
            report = measure(records()[0], args.rule)
    except (ValueError, OSError) as error:
        print(f'formal-effort: {error}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(action == 'compare' and any(pair['blocked'] for pair in report['pairs'])
               or bool(report.get('changed_after_archive')))


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
