import test from 'node:test';
import { wallet } from './wallet.mjs';

// The path that the run of shrinks.test.mjs reported.
test('replays', (t) => wallet(t, { broken: true, path: '0:1' }));
