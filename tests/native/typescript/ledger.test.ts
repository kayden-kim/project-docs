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
  search: for (let length = 1; length <= limit; ++length) {
    for (let n = 0; n < 4 ** length; ++n) {
      const ledger = new Ledger();
      const keys: number[] = [];
      let repeated = false;
      for (let value = n; keys.length < length; value = Math.floor(value / 4)) {
        const key = value % 4;
        const first = !keys.includes(key);
        repeated ||= !first;
        keys.push(key);
        if (ledger.accept(key) !== first) {
          replay = `keys=${JSON.stringify(keys)}`;
          break;
        }
      }
      ++cases;
      duplicates += Number(repeated);
      longest = Math.max(longest, keys.length);
      if (replay) break search;
    }
  }
  const dir = process.env.FORMAL_PARTS;
  if (dir) {
    const workload = { cases, class_hits: { duplicate: duplicates }, sequence_limit: limit, max_sequence: longest };
    writeFileSync(join(dir, 'ledger.json'), JSON.stringify({ workload, replay }), { flag: 'wx' });
  }
  assert.equal(replay, undefined);
});
