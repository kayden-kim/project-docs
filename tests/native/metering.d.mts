import type { TestContext } from 'node:test';

export class Meter {
  constructor(context: TestContext, sequenceLimit: number);
  rejected: number;
  start(): void;
  generated(): void;
  prepared(): void;
  reject(): void;
  judged(valid: boolean, steps: number, classes: Record<string, boolean>): void;
  write(outcome?: { replay?: string; not_run?: string }): boolean;
}
