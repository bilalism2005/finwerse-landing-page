// The app's API requests go through Expo's native fetch (owner report 2026-12-23). These tests drive a real axios
// instance with the adapter over a fake fetch: URL and headers, JSON parsing, the 304 path, errors and the time limit.
import test from 'node:test';
import assert from 'node:assert/strict';
import axios from 'axios';
import { makeFetchAdapter } from './fetchAdapter.ts';

type Call = { url: string; init: any };

function fakeFetch(reply: (c: Call) => Promise<{ status: number; body?: string; headers?: Record<string, string> }> | { status: number; body?: string; headers?: Record<string, string> }, calls: Call[] = []) {
  return async (url: string, init: any) => {
    const c = { url, init };
    calls.push(c);
    const r = await reply(c);
    const h = r.headers ?? {};
    return { status: r.status, statusText: '', headers: { forEach: (cb: (v: string, k: string) => void) => Object.entries(h).forEach(([k, v]) => cb(v, k)) }, text: async () => r.body ?? '' };
  };
}

test('a GET goes to base + path with params and the auth header, and JSON comes back parsed', async () => {
  const calls: Call[] = [];
  const api = axios.create({ baseURL: 'https://api.test', adapter: makeFetchAdapter(fakeFetch(() => ({ status: 200, body: '{"a":1}', headers: { ETag: '"x"' } }), calls)) });
  const res = await api.get('/stocks/top', { params: { limit: 10, liquid: true }, headers: { Authorization: 'Bearer t' } });
  assert.deepEqual(res.data, { a: 1 });
  assert.equal(res.headers.etag, '"x"');
  assert.equal(calls[0].url, 'https://api.test/stocks/top?limit=10&liquid=true');
  assert.equal(calls[0].init.method, 'GET');
  assert.equal(calls[0].init.headers.Authorization, 'Bearer t');
  assert.equal(calls[0].init.body, undefined);
});

test('a query string already in the path is kept', async () => {
  const calls: Call[] = [];
  const api = axios.create({ baseURL: 'https://api.test/', adapter: makeFetchAdapter(fakeFetch(() => ({ status: 200, body: '[]' }), calls)) });
  await api.get('/stocks/top?score_type=overall&timeframe=medium');
  assert.equal(calls[0].url, 'https://api.test/stocks/top?score_type=overall&timeframe=medium');
});

test('a POST sends the JSON body', async () => {
  const calls: Call[] = [];
  const api = axios.create({ baseURL: 'https://api.test', adapter: makeFetchAdapter(fakeFetch(() => ({ status: 201, body: '{"ok":true}' }), calls)) });
  const res = await api.post('/portfolio', { symbol: 'TCS' });
  assert.equal(res.status, 201);
  assert.equal(calls[0].init.method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].init.body), { symbol: 'TCS' });
});

test('a 304 rejects with the response attached (the ETag interceptor answers it from the saved copy)', async () => {
  const api = axios.create({ baseURL: 'https://api.test', adapter: makeFetchAdapter(fakeFetch(() => ({ status: 304 }))) });
  await assert.rejects(api.get('/x'), (e: any) => e.response?.status === 304);
});

test('a 404 and a 503 reject with their status', async () => {
  const api404 = axios.create({ baseURL: 'https://api.test', adapter: makeFetchAdapter(fakeFetch(() => ({ status: 404, body: '{"detail":"no"}' }))) });
  await assert.rejects(api404.get('/x'), (e: any) => e.response?.status === 404 && e.response.data.detail === 'no');
  const api503 = axios.create({ baseURL: 'https://api.test', adapter: makeFetchAdapter(fakeFetch(() => ({ status: 503 }))) });
  await assert.rejects(api503.get('/x'), (e: any) => e.response?.status === 503);
});

test('a request that never answers is aborted at its time limit with the timeout code (so the retry interceptor sees it)', async () => {
  let aborted = false;
  const hang = async (_u: string, init: any) => new Promise<any>((_res, rej) => {
    init.signal.addEventListener('abort', () => { aborted = true; rej(new Error('aborted')); });
  });
  const api = axios.create({ baseURL: 'https://api.test', timeout: 40, adapter: makeFetchAdapter(hang as any) });
  await assert.rejects(api.get('/x'), (e: any) => e.code === 'ECONNABORTED');
  assert.equal(aborted, true);
});

test('a network failure becomes a network error, not a hang', async () => {
  const api = axios.create({ baseURL: 'https://api.test', adapter: makeFetchAdapter((async () => { throw new TypeError('Network request failed'); }) as any) });
  await assert.rejects(api.get('/x'), (e: any) => e.code === 'ERR_NETWORK');
});
