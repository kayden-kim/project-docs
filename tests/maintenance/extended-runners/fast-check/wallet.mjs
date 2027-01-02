import assert from 'node:assert/strict';
import { array, assert as check, integer, pre, property } from 'fast-check';
import { Meter } from '../../../native/metering.mjs';

const opening = 10;
const limit = 5;

// The defect compares each withdrawal with the opening balance instead of the current one.
function withdraw(balance, amount, broken) {
  return amount <= (broken ? opening : balance) ? balance - amount : balance;
}

/** One property run. `path` replays a counterexample; `keep` discards the inputs that it refuses. */
export async function wallet(t, { broken = false, path, keep = () => true }) {
  const meter = new Meter(t, limit);
  let run, failure;
  const amounts = array(integer({ min: 1, max: 10 }), { minLength: 1, maxLength: limit });
  try {
    await check(property(amounts, (withdrawals) => {
      pre(keep(withdrawals));
      meter.start();
      let balance = opening;
      meter.prepared();
      for (const amount of withdrawals) balance = withdraw(balance, amount, broken);
      meter.judged(balance >= 0, withdrawals.length, { several: withdrawals.length > 1 });
      assert.ok(balance >= 0, 'balance is negative');
    }), { seed: 41, path, numRuns: 50, plugins: [() => ({ onAllRunsComplete(details) { run = details; } })] });
  } catch (error) {
    failure = error;
  }
  meter.rejected = run.numSkips;
  let replay, notRun;
  if (run.counterexample) {
    replay = `seed=${run.seed} path=${run.counterexamplePath} minimal=${JSON.stringify(run.counterexample[0])}`;
  } else if (run.failed) {
    notRun = `no verdict after ${run.numSkips} skipped runs`;
  }
  if (meter.write({ replay, not_run: notRun }) && notRun) return;
  if (failure) throw failure;
}
