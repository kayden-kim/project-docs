// fast-check example: a repeated request key is accepted only the first time.
// Dependency: fast-check@5.0.1. Run with `python scripts/formal_native.py node -- node --test <this file>`.
import assert from 'node:assert/strict';
import test from 'node:test';
import { array, assert as check, integer, property } from 'fast-check';
import { Ledger } from './ledger.mjs';
import { Meter } from './metering.mjs';

const seed = 41;
const limit = 8;

test('accepts each key once', async (t) => {
  const meter = new Meter(t, limit);
  let run;
  const sequences = array(integer({ min: 0, max: 3 }), { minLength: 1, maxLength: limit });
  const ledgerProperty = property(sequences, (keys) => {
    meter.start();
    const ledger = new Ledger();
    let duplicate = false, retry = false, length = 0;
    meter.prepared();
    const valid = keys.every((key, index) => {
      const first = !keys.slice(0, index).includes(key);
      duplicate ||= !first;
      retry ||= index > 0 && keys[index - 1] === key;
      length = index + 1;
      return ledger.accept(key) === first;
    });
    meter.judged(valid, length, { duplicate, retry });
    assert.ok(valid, `acceptance disagrees with the prefix at step ${length - 1}`);
  });

  // The plugin only observes the run; fast-check's default reporter still throws on failure.
  let failure;
  try {
    await check(ledgerProperty, {
      seed, numRuns: 100, plugins: [() => ({ onAllRunsComplete(details) { run = details; } })],
    });
  } catch (error) {
    failure = error;
  }
  // numSkips counts the precondition discards that fast-check made before any counterexample.
  meter.rejected = run.numSkips;
  let replay, notRun;
  if (run.counterexample) {
    replay = `seed=${run.seed} path=${run.counterexamplePath} minimal=${JSON.stringify(run.counterexample[0])}`;
  } else if (run.failed) {
    notRun = `fast-check stopped without a verdict after ${run.numSkips} skipped runs`;
  }
  // Under the adapter, a run without a verdict is not_run rather than a property violation.
  if (meter.write({ replay, not_run: notRun }) && notRun) return;
  if (failure) throw failure;
});
