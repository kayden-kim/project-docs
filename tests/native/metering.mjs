// Measures property cases for node:test, shared by JavaScript and TypeScript tests (types: metering.d.mts).
// The test owns its inputs, expectations and verdicts. Make one Meter per test and worker. Each case is
// start(), build the product state, prepared(), judge, judged(); a discarded input calls reject(). Call
// start() once the input is ready; a test that builds its input inside the case calls start() before it and
// generated() after it. Counting stops at the first case that fails or throws: what follows is shrinking or
// replay.
import { randomUUID } from 'node:crypto';
import { writeFileSync } from 'node:fs';
import { join, relative } from 'node:path';

export class Meter {
  rejected = 0;
  #context;
  #limit;
  #cases = 0;
  #longest = 0;
  #setup = 0n;
  #generation = 0n;
  #split = 0; // Judged cases that timed their generation apart.
  #judging = 0n;
  #classes = {};
  #started;
  #generated;
  #ready;
  #open = false;
  #failed = false;

  constructor(context, sequenceLimit) {
    this.#context = context;
    this.#limit = sequenceLimit;
  }

  start() {
    this.#failed ||= this.#open; // The previous case threw before its verdict.
    this.#open = true;
    this.#generated = undefined;
    this.#started = this.#ready = process.hrtime.bigint();
  }

  // Ends the input generation of the current case; setup starts here.
  generated() {
    this.#generated = this.#ready = process.hrtime.bigint();
  }

  prepared() {
    this.#ready = process.hrtime.bigint();
  }

  reject() {
    this.#open = false;
    if (!this.#failed) this.rejected += 1;
  }

  // `steps` were executed; `classes` maps each label to whether this case belongs to it.
  judged(valid, steps, classes) {
    const judged = process.hrtime.bigint();
    this.#open = false;
    if (!this.#failed) {
      this.#cases += 1;
      for (const [name, hit] of Object.entries(classes)) {
        this.#classes[name] = (this.#classes[name] ?? 0) + Number(hit);
      }
      this.#longest = Math.max(this.#longest, steps);
      let begin = this.#started;
      if (this.#generated !== undefined) {
        this.#generation += this.#generated - begin;
        this.#split += 1;
        begin = this.#generated;
      }
      this.#setup += this.#ready - begin;
      this.#judging += judged - this.#ready;
    }
    this.#failed ||= !valid;
  }

  // Writes this worker's batch for the adapter. A plain `node --test` run has no FORMAL_PARTS.
  write({ replay, not_run } = {}) {
    const dir = process.env.FORMAL_PARTS;
    if (!dir) return false;
    const file = relative(process.cwd(), this.#context.filePath).replaceAll('\\', '/');
    // An incomplete generation total is left out; setup never includes it.
    const split = this.#cases > 0 && this.#split === this.#cases;
    const part = {
      test_id: `${file}::${this.#context.name}`,
      workload: {
        cases: this.#cases, rejected: this.rejected, class_hits: this.#classes, sequence_limit: this.#limit,
        max_sequence: this.#longest, setup_ns: Number(this.#setup),
        generation_ns: split ? Number(this.#generation) : undefined, judge_ns: Number(this.#judging),
      },
      replay,
      not_run,
    };
    writeFileSync(join(dir, `${randomUUID()}.json`), JSON.stringify(part), { flag: 'wx' });
    return true;
  }
}
