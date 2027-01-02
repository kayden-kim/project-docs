import test from 'node:test';
import { wallet } from './wallet.mjs';

test('shrinks', (t) => wallet(t, { broken: true }));
