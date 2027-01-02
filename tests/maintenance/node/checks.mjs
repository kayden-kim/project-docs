import assert from 'node:assert/strict';
import {after, afterEach, before, beforeEach, describe, test} from 'node:test';

test('passes', () => assert.equal(1 + 1, 2));
test('assertion', () => assert.equal(1 + 1, 3));
test('assertion with a message', () => assert.ok(false, 'negative balance'));
test('assertion about an error', () => assert.ok(false, 'TypeError: must accept null'));
test('missing exception', () => assert.throws(() => 1));
test('type error', () => null.total);
test('plain error', () => { throw new Error('negative balance'); });
test('timeout', {timeout: 20}, () => new Promise(resolve => setTimeout(resolve, 2000)));
describe('broken before', () => {
  before(() => { throw new Error('no database'); });
  test('never runs', () => {});
});
describe('broken beforeEach', () => {
  beforeEach(() => { throw new Error('no database'); });
  test('never starts', () => {});
});
describe('broken afterEach', () => {
  afterEach(() => { throw new Error('lock is still held'); });
  test('passes before teardown', () => {});
  test('assertion before teardown', () => assert.equal(1 + 1, 3));
});
describe('broken after', () => {
  after(() => assert.equal(1 + 1, 3));
  test('passes before suite teardown', () => {});
});
