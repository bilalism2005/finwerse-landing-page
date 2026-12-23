// Time limits that stop a stalled call from freezing the app (owner report 2026-12-23: spinners that never stopped).
import test from 'node:test';
import assert from 'node:assert/strict';
import { limited, FetchTimeout } from './limit.ts';
import { withTimeout, fetchWithTimeout } from '../../../../packages/shared/src/supabase.ts';

const never = <T,>() => new Promise<T>(() => {});

test('a fetch that never finishes fails after the limit instead of hanging', async () => {
  await assert.rejects(limited(never<number>(), 30), FetchTimeout);
});

test('a fetch that finishes in time is passed through, and its own error is kept', async () => {
  assert.equal(await limited(Promise.resolve(7), 1000), 7);
  await assert.rejects(limited(Promise.reject(new Error('boom')), 1000), /boom/);
});

test('a slow session read gives the fallback (the last known session) after the wait', async () => {
  assert.equal(await withTimeout(never<string>(), 30, 'last'), 'last');
  assert.equal(await withTimeout(Promise.resolve('fresh'), 1000, 'last'), 'fresh');
  assert.equal(await withTimeout(Promise.reject(new Error('x')), 1000, 'last'), 'last');
});

test('a Supabase network call that stalls is aborted after its limit', async () => {
  const realFetch = globalThis.fetch;
  let aborted = false;
  (globalThis as any).fetch = (_u: unknown, init: any) => new Promise((_res, rej) => {
    init.signal.addEventListener('abort', () => { aborted = true; rej(new Error('aborted')); });
  });
  try {
    await assert.rejects(fetchWithTimeout(30)('https://example.test'), /aborted/);
    assert.equal(aborted, true);
  } finally {
    (globalThis as any).fetch = realFetch;
  }
});

test('a caller abort still aborts the call', async () => {
  const realFetch = globalThis.fetch;
  (globalThis as any).fetch = (_u: unknown, init: any) => new Promise((_res, rej) => {
    init.signal.addEventListener('abort', () => rej(new Error('aborted')));
  });
  try {
    const outer = new AbortController();
    const p = fetchWithTimeout(10_000)('https://example.test', { signal: outer.signal });
    outer.abort();
    await assert.rejects(p, /aborted/);
  } finally {
    (globalThis as any).fetch = realFetch;
  }
});
