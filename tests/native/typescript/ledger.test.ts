import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { Ledger } from './ledger.ts';

// Enumerate shorter sequences first. A mismatch identifies a shortest failing prefix.
test('accepts each key once', () => {
  const limit = 4;
  let cases = 0, duplicates = 0, longest = 0;
  let replay: string | undefined;
  // Summed over the judged sequences only: building the input and ledger, then judging it.
  let setup = 0n, judging = 0n;
  search: for (let length = 1; length <= limit; ++length) {
    for (let n = 0; n < 4 ** length; ++n) {
      const start = process.hrtime.bigint();
      const ledger = new Ledger();
      const keys: number[] = [];
      for (let value = n; keys.length < length; value = Math.floor(value / 4)) keys.push(value % 4);
      const prepared = process.hrtime.bigint();
      let steps = 0, repeated = false, agrees = true;
      for (; agrees && steps < length; ++steps) {
        const key = keys[steps];
        const first = keys.indexOf(key) === steps;
        repeated ||= !first;
        agrees = ledger.accept(key) === first;
      }
      judging += process.hrtime.bigint() - prepared;
      setup += prepared - start;
      // Only the prefix that was actually executed.
      ++cases;
      duplicates += Number(repeated);
      longest = Math.max(longest, steps);
      if (!agrees) {
        replay = `keys=${JSON.stringify(keys.slice(0, steps))}`;
        break search;
      }
    }
  }
  const dir = process.env.FORMAL_PARTS;
  if (dir) {
    const workload = {
      cases, rejected: 0, class_hits: { duplicate: duplicates }, sequence_limit: limit, max_sequence: longest,
      setup_ns: Number(setup), judge_ns: Number(judging),
    };
    writeFileSync(join(dir, 'ledger.json'), JSON.stringify({ workload, replay }), { flag: 'wx' });
  }
  assert.equal(replay, undefined);
});
