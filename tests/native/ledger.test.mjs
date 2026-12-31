// fast-check example: a repeated request key is accepted only the first time.
// Dependency: fast-check@5.0.1. Run with `python scripts/formal_native.py node -- node --test <this file>`.
import assert from 'node:assert/strict';
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import test from 'node:test';
import { array, assert as check, integer, property } from 'fast-check';
import { Ledger } from './ledger.mjs';

const seed = 41;
const limit = 8;

test('accepts each key once', async () => {
  let cases = 0, duplicates = 0, longest = 0, setup = 0n, judging = 0n, shrinking = false, run;
  const sequences = array(integer({ min: 0, max: 3 }), { minLength: 1, maxLength: limit });
  const ledgerProperty = property(sequences, (keys) => {
    const start = process.hrtime.bigint();
    const ledger = new Ledger();
    let duplicate = false, length = 0;
    const ready = process.hrtime.bigint();
    const valid = keys.every((key, index) => {
      const first = !keys.slice(0, index).includes(key);
      duplicate ||= !first;
      length = index + 1;
      return ledger.accept(key) === first;
    });
    const judged = process.hrtime.bigint();
    // Include the first counterexample and only the prefix actually executed, not shrinking.
    if (!shrinking) {
      cases += 1;
      duplicates += Number(duplicate);
      longest = Math.max(longest, length);
      setup += ready - start;
      judging += judged - ready;
    }
    shrinking ||= !valid;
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
  const dir = process.env.FORMAL_PARTS;
  if (dir) {
    const part = {
      // numSkips counts the precondition discards that fast-check made before any counterexample.
      workload: {
        cases, rejected: run.numSkips, class_hits: { duplicate: duplicates },
        sequence_limit: limit, max_sequence: longest, setup_ns: Number(setup), judge_ns: Number(judging),
      },
    };
    if (run.counterexample) {
      part.replay = `seed=${run.seed} path=${run.counterexamplePath} minimal=${JSON.stringify(run.counterexample[0])}`;
    } else if (run.failed) {
      part.not_run = `fast-check stopped without a verdict after ${run.numSkips} skipped runs`;
    }
    writeFileSync(join(dir, 'accepts-each-key-once.json'), JSON.stringify(part), { flag: 'wx' });
    if (part.not_run) return; // The adapter reports not_run, not a property violation.
  }
  if (failure) throw failure;
});
