import { test } from 'node:test';
import assert from 'node:assert/strict';
import { resolveMode } from './resolveMode.ts';

test('a saved light or dark choice wins over the phone', () => {
  assert.equal(resolveMode('dark', 'light'), 'dark');
  assert.equal(resolveMode('light', 'dark'), 'light');
});

test('system follows the phone, and shows light when the phone reports nothing', () => {
  assert.equal(resolveMode('system', 'dark'), 'dark');
  assert.equal(resolveMode('system', 'light'), 'light');
  assert.equal(resolveMode('system', null), 'light');
  assert.equal(resolveMode('system', undefined), 'light');
  assert.equal(resolveMode(undefined, 'dark'), 'dark');
});
