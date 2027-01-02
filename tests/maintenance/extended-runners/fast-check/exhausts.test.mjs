import test from 'node:test';
import { wallet } from './wallet.mjs';

test('exhausts', (t) => wallet(t, { keep: () => false }));
