import test from 'node:test';
import { wallet } from './wallet.mjs';

test('discards', (t) => wallet(t, { keep: (withdrawals) => withdrawals.length > 1 }));
