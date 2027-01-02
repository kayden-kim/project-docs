import { expect, test } from '@playwright/test';

test.describe('wallet', () => {
  test('passes', () => expect(10 - 3).toBe(7));

  test('recovers on retry', ({}, { retry }) => expect(10 - 3 - retry).toBe(6));

  test('known defect', () => {
    test.fail();
    expect(10 - 11).toBeGreaterThanOrEqual(0);
  });

  test('fixed defect', () => {
    test.fail();
    expect(10 - 3).toBe(7);
  });

  test('negative balance', () => expect(10 - 11).toBeGreaterThanOrEqual(0));

  test('never settles', () => new Promise(() => {}));

  test.skip('not supported', () => {});
});
