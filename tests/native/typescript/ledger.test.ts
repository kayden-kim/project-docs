import assert from 'node:assert/strict';
import test from 'node:test';
import { Meter } from '../metering.mjs';
import { Ledger } from './ledger.ts';

// Enumerate shorter sequences first. A mismatch identifies a shortest failing prefix.
test('accepts each key once', (t) => {
  const limit = 4;
  const meter = new Meter(t, limit);
  let replay: string | undefined;
  search: for (let length = 1; length <= limit; ++length) {
    for (let n = 0; n < 4 ** length; ++n) {
      meter.start();
      const keys: number[] = [];
      for (let value = n; keys.length < length; value = Math.floor(value / 4)) keys.push(value % 4);
      meter.generated();
      const ledger = new Ledger();
      meter.prepared();
      let steps = 0, duplicate = false, retry = false, agrees = true;
      for (; agrees && steps < length; ++steps) {
        const key = keys[steps];
        const first = keys.indexOf(key) === steps;
        duplicate ||= !first;
        retry ||= steps > 0 && keys[steps - 1] === key;
        agrees = ledger.accept(key) === first;
      }
      meter.judged(agrees, steps, { duplicate, retry });
      if (!agrees) {
        replay = `keys=${JSON.stringify(keys.slice(0, steps))}`;
        break search;
      }
    }
  }
  meter.write({ replay });
  assert.equal(replay, undefined);
});
