# /// script
# requires-python = ">=3.11"
# ///
"""Count recorded intervals for a single rule. Omitted effort is unknown, never zero.

Each JSON array entry describes one uninterrupted interval:
  {"rule":"credit", "change":"retry", "actor":"A", "kind":"human", "activity":"review",
   "start":"2026-01-01T09:00:00+09:00", "end":"2026-01-01T09:05:00+09:00"}
Record pauses separately, with kind wait and the same actor identifier. No inference from Git history.
"""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from formal_contract import fields, read, text


KINDS = ('human', 'agent', 'automation', 'wait')
KEYS = {'rule', 'change', 'actor', 'kind', 'activity', 'start', 'end'}


def instant(value):
    time = datetime.fromisoformat(value)
    if time.tzinfo is None:
        raise ValueError(f'시간대가 필요합니다: {value}')
    return time.astimezone(timezone.utc)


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


def measure(records, rule):
    if not isinstance(records, list):
        raise ValueError('작업 기록은 배열이어야 합니다')
    timeline, changes = defaultdict(list), {}
    for index, row in enumerate(records):
        where = f'기록 {index + 1}'
        fields(row, KEYS, set(), where)
        for key, value in row.items():
            text(value, f'{where}.{key}')
        start, stop = instant(row['start']), instant(row['end'])
        kind, actor, change = row['kind'], row['actor'], row['change']
        if kind not in KINDS or start >= stop:
            raise ValueError(f'{where}: 작업 종류 또는 시작·종료 시각이 잘못됐습니다')
        timeline[actor].append((start, stop, (row['rule'], change, kind)))
        if row['rule'] == rule:
            group = changes.setdefault(change, {})
            group.setdefault(kind, defaultdict(list))[actor].append((start, stop))
    if not changes:
        raise ValueError(f'{rule}: 해당 규칙의 작업 기록이 없습니다')
    for actor, intervals in timeline.items():
        end = previous = None
        for start, stop, key in sorted(intervals):
            if end is not None and start < end and key != previous:
                raise ValueError(f'{actor}: 같은 시각에 작업 대상이나 종류가 다릅니다: {previous}, {key}')
            if end is None or stop > end:
                end, previous = stop, key
    return {'rule': rule, 'changes': {change: {kind: cost(group.get(kind)) for kind in KINDS}
                                     for change, group in changes.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('file', type=Path)
    parser.add_argument('--rule', required=True)
    args = parser.parse_args()
    try:
        report = measure(read(args.file), args.rule)
    except (ValueError, OSError) as error:
        print(f'formal-effort: {error}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
