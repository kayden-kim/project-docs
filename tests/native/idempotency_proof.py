"""Prove with Z3 that a repeated request is counted once, and replay each counterexample.

usage: idempotency_proof.py [--rlimit N]

Needs z3-solver==5.5.0.0 in the Python that runs this file. The rule is proven for any
integers and any set of recorded keys. FirstRequestCounts, RecordedKeyIsIgnored and
RecordedKeyStaysRecorded together give "a retry changes nothing after any number of
other requests" by induction; the induction itself is not machine-checked. Storage,
transactions and concurrent requests are outside the model. --rlimit is Z3's
deterministic resource limit (0: none); running out of it is not_run, never a proof.
Exit: 0 passed, 1 counterexample, 2 not_run.
"""

import argparse
from collections import namedtuple
from importlib import metadata
import json
import os
from pathlib import Path
import sys


Z3_VERSION = '5.5.0.0'
# The rule and the claims are written once: for the solver, and to replay its model on Python values.
Ops = namedtuple('Ops', 'member add choose both negate implies')
PYTHON = Ops(lambda key, seen: key in seen, lambda seen, key: seen | {key},
             lambda condition, then, other: then if condition else other,
             lambda left, right: left and right, lambda value: not value,
             lambda premise, conclusion: conclusion or not premise)


def apply(total, seen, key, amount, ops):
    """One request: its amount counts only the first time its idempotency key is recorded."""
    return ops.choose(ops.member(key, seen), total, total + amount), ops.add(seen, key)


def claims(total, seen, key, amount, other, other_amount, ops):
    recorded = ops.member(key, seen)
    after = apply(total, seen, key, amount, ops)
    later = apply(total, seen, other, other_amount, ops)
    return {
        'FirstRequestCounts': ops.implies(
            ops.negate(recorded), ops.both(after[0] == total + amount, ops.member(key, after[1]))),
        'RecordedKeyIsIgnored': ops.implies(recorded, ops.both(after[0] == total, after[1] == seen)),
        'RecordedKeyStaysRecorded': ops.implies(recorded, ops.member(key, later[1])),
    }


def prove(rlimit):
    try:
        import z3
        version = metadata.version('z3-solver')
    except (ImportError, metadata.PackageNotFoundError) as error:
        raise ValueError(f'z3-solver=={Z3_VERSION} 누락: {error}') from error
    if version != Z3_VERSION:
        raise ValueError(f'z3-solver 버전 불일치: {version}, 고정판은 {Z3_VERSION}입니다')
    symbols = {name: z3.Int(name) for name in ('total', 'key', 'amount', 'other', 'other_amount')}
    symbols['seen'] = z3.Const('seen', z3.SetSort(z3.IntSort()))
    goals = claims(**symbols, ops=Ops(z3.IsMember, z3.SetAdd, z3.If, z3.And, z3.Not, z3.Implies))
    violations, undecided, proven = {}, [], []
    for name, goal in goals.items():
        solver = z3.Solver()
        solver.set(rlimit=rlimit)
        solver.add(z3.Not(goal))
        outcome = solver.check()
        print(f'z3 {version} {name}: {outcome}', flush=True)
        if outcome == z3.unsat:
            proven.append(name)
        elif outcome == z3.unknown:
            undecided.append(f'{name}: {solver.reason_unknown()}')
        elif outcome == z3.sat:
            model = solver.model()
            values = {key: model.eval(term, model_completion=True).as_long()
                      for key, term in symbols.items() if key != 'seen'}
            # The rule looks up only the two requested keys.
            seen = {key for key in (values['key'], values['other'])
                    if z3.is_true(model.eval(z3.IsMember(key, symbols['seen']), model_completion=True))}
            if claims(**values, seen=seen, ops=PYTHON)[name]:
                raise ValueError(f'{name}: 반례가 Python 실행에서 재현되지 않습니다: {values}, seen={seen}')
            violations[name] = dict(values, seen=sorted(seen))

    result = dict(status='passed', collected=len(goals), executed=len(goals) - len(undecided))
    if undecided:
        result.update(status='not_run', reason=f'solver unknown: {"; ".join(undecided)}')
    if violations:
        result.update(status='failed', replay=json.dumps(violations))
    workload = {'proofs': len(proven), 'checked_predicates': proven,
                'bounds': f'임의 정수·키 집합의 요청 1건, rlimit={rlimit}'}
    return result, workload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rlimit', type=int, default=0)
    args = parser.parse_args()
    target, check = Path(os.environ['FORMAL_RESULT']), os.environ['FORMAL_CHECK_ID']
    try:
        result, workload = prove(args.rlimit)
        Path(os.environ['FORMAL_WORKLOAD']).write_text(json.dumps(workload), encoding='utf-8')
    except ValueError as error:
        result = dict(status='not_run', reason=str(error), collected=0, executed=0)
    if 'reason' in result:
        print(f'idempotency_proof: {result["reason"]}', flush=True)
    # The installed solver is not part of the fingerprint, so this result must not be reused.
    source = Path(__file__).resolve().relative_to(Path.cwd().resolve()).as_posix()
    Path(os.environ['FORMAL_READS']).write_text(
        json.dumps({'files': [source], 'complete': False}), encoding='utf-8')
    target.write_text(json.dumps(dict(check=check, skipped=0, **result), ensure_ascii=False), encoding='utf-8')
    return {'passed': 0, 'failed': 1, 'not_run': 2}[result['status']]


if __name__ == '__main__':
    sys.exit(main())
