import assert from 'node:assert/strict';
Deno.test('passes', () => assert.equal(1 + 1, 2));
Deno.test('assertion', () => assert.equal(1 + 1, 3));
Deno.test('assertion with a message', () => assert.ok(false, 'negative balance'));
Deno.test('missing exception', () => assert.throws(() => 1));
Deno.test('type error', () => null.total);
Deno.test('plain error', () => { throw new Error('negative balance'); });
