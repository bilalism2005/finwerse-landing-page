/**
 * Ask AI v2 pure-logic tests. Run under plain Node (>= 22.18 / 24), from apps/mobile:
 *   node --test src/chat/chat.test.ts      (npm run test:chat)
 * No dependencies (node:test + node:assert only). The streaming client is exercised with a fake fetch.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { SseParser, toChatEvent } from './sse.ts';
import { failureFromHttp, formatWait, failureFromErrorEvent } from './errors.ts';
import { parseMarkdown, parseInline, linkDomain } from './markdown.ts';
import { formatAsOf, isExpired, isDestructiveAction } from './format.ts';
import { uuidv4 } from './uuid.ts';
import { parseFlag, pickByFlag } from '../config/chat.ts';
import { runChatStream } from './streamClient.ts';
import type { ChatEvent } from './types.ts';
import * as copy from './copy.ts';

test('flag is off unless exactly true or 1', () => {
  assert.equal(parseFlag(undefined), false);
  assert.equal(parseFlag(''), false);
  assert.equal(parseFlag('false'), false);
  assert.equal(parseFlag('yes'), false);
  assert.equal(parseFlag('true'), true);
  assert.equal(parseFlag(' TRUE '), true);
  assert.equal(parseFlag('1'), true);
});

test('sse parser: events, keepalive comments, split chunks, CRLF', () => {
  const p = new SseParser();
  const out = [
    ...p.feed(': keepalive\n\nevent: tok'),
    ...p.feed('en\ndata: {"seq":1,"text":"Hi"}\n'),
    ...p.feed('\n: keepalive\r\nevent: done\r\ndata: {"seq":2}\r\n\r\n'),
  ];
  assert.equal(out.length, 2);
  assert.equal(out[0].event, 'token');
  assert.deepEqual(toChatEvent(out[0]), { seq: 1, text: 'Hi', type: 'token' });
  assert.equal(toChatEvent(out[1])?.type, 'done');
});

test('sse parser: unknown and malformed events are dropped, multi-line data joined', () => {
  const p = new SseParser();
  const out = p.feed('event: weird\ndata: {}\n\nevent: token\ndata: {bad\n\nevent: token\ndata: {"seq":1,\ndata: "text":"x"}\n\n');
  assert.equal(toChatEvent(out[0]), null);
  assert.equal(toChatEvent(out[1]), null);
  assert.equal((toChatEvent(out[2]) as any).text, 'x');
});

test('http errors map to friendly messages', () => {
  assert.equal(failureFromHttp(401, null, null).code, 'unauthenticated');
  const n = failureFromHttp(403, { code: 'notice_required', current_notice_version: 'draft-1' }, null);
  assert.equal(n.code, 'notice_required');
  assert.equal(n.noticeVersion, 'draft-1');
  assert.equal(failureFromHttp(403, { detail: { code: 'notice_required', current_notice_version: 'v2' } }, null).noticeVersion, 'v2');
  assert.equal(failureFromHttp(404, null, null, { hasThread: true }).code, 'thread_not_found');
  assert.equal(failureFromHttp(404, null, null).code, 'unavailable');
  assert.equal(failureFromHttp(409, null, null).code, 'thread_busy');
  assert.equal(failureFromHttp(410, null, null).code, 'pending_expired');
  assert.equal(failureFromHttp(422, null, null).code, 'invalid_request');
  assert.equal(failureFromHttp(503, null, null).code, 'not_configured');
  assert.equal(failureFromHttp(500, null, null).code, 'internal');
  const r = failureFromHttp(429, { retry_after_seconds: 120 }, null);
  assert.equal(r.retryAfterSeconds, 120);
  assert.match(r.message, /2 minutes/);
  assert.equal(failureFromHttp(429, {}, '30').retryAfterSeconds, 30);
  for (const s of [401, 403, 404, 409, 410, 422, 429, 503, 500]) {
    assert.doesNotMatch(failureFromHttp(s, {}, null).message, /\b(HTTP|status|exception|traceback)\b/i);
  }
  assert.equal(formatWait(1), '1 second');
  assert.equal(formatWait(3600), '1 hour');
  assert.equal(failureFromErrorEvent({ code: 'timeout', message: '' }).message.length > 0, true);
});

test('markdown: bold, italic, code, lists, headings, tables, https links only, no html', () => {
  const inl = parseInline('a **b** *c* `d` [ok](https://x.com/a) [bad](javascript:alert(1)) <b>raw</b>');
  assert.deepEqual(inl.filter((i) => i.t !== 'text').map((i) => i.t), ['bold', 'italic', 'code', 'link']);
  assert.ok(inl.some((i) => i.t === 'text' && i.text === 'bad'));
  assert.ok(inl.some((i) => i.t === 'text' && i.text.includes('<b>raw</b>'))); // stays literal text
  const blocks = parseMarkdown('# Title\n\nPara one\ncontinues\n\n- a\n* b\n1. c\n\n| X | Y |\n|---|---|\n| 1 | 2 |\n');
  assert.deepEqual(blocks.map((b) => b.t), ['h', 'p', 'li', 'li', 'li', 'table']);
  const table = blocks[5] as any;
  assert.equal(table.header.length, 2);
  assert.equal(table.rows.length, 1);
  assert.equal((blocks[1] as any).inline[0].text, 'Para one continues');
});

test('format: as-of label and expiry', () => {
  assert.equal(formatAsOf('2026-12-18'), '18 Dec 2026');
  assert.equal(formatAsOf('2026-01-05T10:00:00Z'), '5 Jan 2026');
  assert.equal(formatAsOf(null), null);
  assert.equal(isExpired('2026-01-01T00:00:00Z', Date.parse('2026-01-02T00:00:00Z')), true);
  assert.equal(isExpired(null), false);
});

test('uuid is v4 shaped and unique', () => {
  const a = uuidv4();
  assert.match(a, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.notEqual(a, uuidv4());
});

test('app copy has no recommendation wording', () => {
  const all = JSON.stringify(copy).toLowerCase();
  for (const bad of ['buy', 'sell', 'hold', 'best stock', 'invest in', 'avoid']) {
    assert.ok(!new RegExp(`\\b${bad}\\b`).test(all), `copy contains "${bad}"`);
  }
  assert.ok(copy.FOOTER_DISCLAIMER.startsWith('Not a recommendation'));
  assert.equal(copy.SUGGESTIONS.length, 4);
});

// ---- streaming client with a fake fetch ----
const enc = new TextEncoder();
function sseResponse(chunks: string[], opts: { status?: number; headers?: Record<string, string>; failAfter?: boolean } = {}) {
  const status = opts.status ?? 200;
  let i = 0;
  const body = {
    getReader: () => ({
      read: async () => {
        if (i < chunks.length) return { done: false, value: enc.encode(chunks[i++]) };
        if (opts.failAfter) throw new Error('network down');
        return { done: true, value: undefined };
      },
    }),
  };
  const h = new Map(Object.entries({ 'x-thread-id': 'thread-1', ...(opts.headers ?? {}) }).map(([k, v]) => [k.toLowerCase(), v]));
  return { ok: status < 400, status, headers: { get: (k: string) => h.get(k.toLowerCase()) ?? null }, body, json: async () => ({}) };
}
const ev = (type: string, p: object) => `event: ${type}\ndata: ${JSON.stringify(p)}\n\n`;
const deps = (calls: any[], responses: any[]) => ({
  baseUrl: 'https://api.test',
  getToken: async () => 'tok123',
  sleep: async () => {},
  fetchImpl: async (url: string, init: any) => {
    calls.push({ url, init });
    const r = responses.shift();
    if (r instanceof Error) throw r;
    return r;
  },
});

test('stream: sends bearer and body, parses events, ignores keepalive, reports thread id', async () => {
  const calls: any[] = []; const seen: ChatEvent[] = []; let tid = '';
  const out = await runChatStream(
    { path: '/chat/stream', body: { message: 'hi', client_message_id: 'cid-1' } },
    { onEvent: (e) => seen.push(e), onThreadId: (t) => { tid = t; } },
    new AbortController().signal,
    deps(calls, [sseResponse([': keepalive\n\n', ev('tool_status', { seq: 1, label: 'Checking the latest price…', state: 'started' }), ev('token', { seq: 2, text: 'Hello' }), ev('done', { seq: 3, thread_id: 'thread-1', message_id: 'm1', data_as_of: '2026-12-18' })])]),
  );
  assert.deepEqual(out, { status: 'done' });
  assert.equal(calls[0].url, 'https://api.test/chat/stream');
  assert.equal(calls[0].init.headers.Authorization, 'Bearer tok123');
  assert.equal(JSON.parse(calls[0].init.body).client_message_id, 'cid-1');
  assert.deepEqual(seen.map((e) => e.type), ['tool_status', 'token', 'done']);
  assert.equal(tid, 'thread-1');
});

test('stream: dropped connection replays with the same client_message_id and resets', async () => {
  const calls: any[] = []; const seen: ChatEvent[] = []; let resets = 0;
  const out = await runChatStream(
    { path: '/chat/stream', body: { message: 'hi', client_message_id: 'cid-2' } },
    { onEvent: (e) => seen.push(e), onReset: () => { resets++; } },
    new AbortController().signal,
    deps(calls, [
      sseResponse([ev('token', { seq: 1, text: 'Hel' })], { failAfter: true }),
      sseResponse([ev('token', { seq: 1, text: 'Hello' }), ev('done', { seq: 2 })]),
    ]),
  );
  assert.equal(out.status, 'done');
  assert.equal(calls.length, 2);
  assert.equal(JSON.parse(calls[0].init.body).client_message_id, JSON.parse(calls[1].init.body).client_message_id);
  assert.equal(resets, 1);
});

test('stream: gives up after the reconnect budget with a friendly failure', async () => {
  const calls: any[] = [];
  const out = await runChatStream(
    { path: '/chat/stream', body: { client_message_id: 'c' } },
    { onEvent: () => {} },
    new AbortController().signal,
    deps(calls, [new Error('x'), new Error('x'), new Error('x')]),
  );
  assert.equal(out.status, 'failed');
  assert.equal(calls.length, 3);
});

test('stream: http errors are mapped, not retried', async () => {
  for (const [status, code] of [[401, 'unauthenticated'], [403, 'forbidden'], [409, 'thread_busy'], [410, 'pending_expired'], [422, 'invalid_request'], [503, 'not_configured']] as const) {
    const calls: any[] = [];
    const out: any = await runChatStream({ path: '/chat/stream', body: {} }, { onEvent: () => {} }, new AbortController().signal, deps(calls, [sseResponse([], { status })]));
    assert.equal(out.status, 'failed');
    assert.equal(out.failure.code, code);
    assert.equal(calls.length, 1);
  }
  const calls: any[] = [];
  const r = sseResponse([], { status: 429, headers: { 'Retry-After': '90' } });
  const out: any = await runChatStream({ path: '/chat/stream', body: {} }, { onEvent: () => {} }, new AbortController().signal, deps(calls, [r]));
  assert.equal(out.failure.retryAfterSeconds, 90);
});

test('stream: an error event ends the run with its plain message; abort is reported', async () => {
  const out: any = await runChatStream(
    { path: '/chat/stream', body: {} }, { onEvent: () => {} }, new AbortController().signal,
    deps([], [sseResponse([ev('error', { seq: 1, code: 'timeout', message: 'That took too long.', retryable: true })])]),
  );
  assert.equal(out.status, 'error');
  assert.equal(out.failure.message, 'That took too long.');
  const ctl = new AbortController(); ctl.abort();
  assert.deepEqual(await runChatStream({ path: '/chat/stream', body: {} }, { onEvent: () => {} }, ctl.signal, deps([], [])), { status: 'aborted' });
});

test('stream: duplicate seq within one attempt is skipped', async () => {
  const seen: ChatEvent[] = [];
  await runChatStream(
    { path: '/chat/stream', body: {} }, { onEvent: (e) => seen.push(e) }, new AbortController().signal,
    deps([], [sseResponse([ev('token', { seq: 1, text: 'a' }), ev('token', { seq: 1, text: 'a' }), ev('done', { seq: 2 })])]),
  );
  assert.equal(seen.filter((e) => e.type === 'token').length, 1);
});

test('stream: 45 s idle watchdog cuts a stalled link and reconnects with the same id', async () => {
  const calls: any[] = []; let resets = 0; const seen: ChatEvent[] = [];
  const stalled = (signal: AbortSignal) => ({
    ok: true, status: 200, headers: { get: () => null },
    body: { getReader: () => ({ read: () => new Promise((_res, rej) => signal.addEventListener('abort', () => rej(new Error('aborted')))) }) },
  });
  const d = {
    baseUrl: 'https://api.test', getToken: async () => 't', sleep: async () => {},
    fetchImpl: async (_u: string, init: any) => {
      calls.push(init);
      return calls.length === 1 ? stalled(init.signal) : sseResponse([ev('token', { seq: 1, text: 'ok' }), ev('done', { seq: 2 })]);
    },
  };
  const out = await runChatStream(
    { path: '/chat/stream', body: { client_message_id: 'same' } },
    { onEvent: (e) => seen.push(e), onReset: () => { resets++; } },
    new AbortController().signal, d, { idleTimeoutMs: 25 },
  );
  assert.equal(out.status, 'done');
  assert.equal(calls.length, 2);
  assert.equal(resets, 1);
  assert.equal(JSON.parse(calls[0].body).client_message_id, JSON.parse(calls[1].body).client_message_id);
});

test('keepalive bytes reset the idle watchdog', async () => {
  const seen: ChatEvent[] = [];
  let i = 0;
  const chunks = [': keepalive\n\n', ': keepalive\n\n', ': keepalive\n\n', ev('token', { seq: 1, text: 'a' }), ev('done', { seq: 2 })];
  const r = {
    ok: true, status: 200, headers: { get: () => null },
    body: { getReader: () => ({ read: async () => { await new Promise((x) => setTimeout(x, 15)); return i < chunks.length ? { done: false, value: enc.encode(chunks[i++]) } : { done: true }; } }) },
  };
  const calls: any[] = [];
  const out = await runChatStream({ path: '/chat/stream', body: {} }, { onEvent: (e) => seen.push(e) }, new AbortController().signal, deps(calls, [r]), { idleTimeoutMs: 40 });
  assert.equal(out.status, 'done');
  assert.equal(calls.length, 1); // no reconnect: total time exceeded 40 ms but each gap did not
});

test('destructive confirm actions are detected from action_type', () => {
  for (const t of ['remove_holding', 'delete_alert', 'record_sale', 'DELETE_ALERT']) assert.equal(isDestructiveAction(t), true, t);
  for (const t of ['add_holding', 'create_alert', 'update_holding', null, undefined, '']) assert.equal(isDestructiveAction(t as any), false, String(t));
});

test('link domain is shown for https links', () => {
  assert.equal(linkDomain('https://www.example.com/a?b=1'), 'example.com');
  assert.equal(linkDomain('https://news.site.in:8443/x'), 'news.site.in');
});

test('pickByFlag only builds the v2 implementation when the flag is on', () => {
  let built = 0;
  const v2 = () => { built++; return 'v2'; };
  assert.equal(pickByFlag(parseFlag(undefined), 'legacy', v2), 'legacy');
  assert.equal(built, 0);
  assert.equal(pickByFlag(parseFlag('true'), 'legacy', v2), 'v2');
  assert.equal(built, 1);
});

test('markdown: malformed tables fall back to plain text, never a table', () => {
  const noSep = parseMarkdown('| A | B |\n| 1 | 2 |');
  assert.ok(noSep.every((b) => b.t === 'p'));
  assert.deepEqual(noSep.map((b: any) => b.inline[0].text), ['A · B', '1 · 2']);
  const emptyHead = parseMarkdown('| | |\n|---|---|\n| 1 | 2 |');
  assert.ok(emptyHead.every((b) => b.t !== 'table'));
  assert.ok(parseMarkdown('|').length === 0);
  assert.ok(parseMarkdown('| |').length === 0);
  const mismatch = parseMarkdown('| A | B |\n|---|\n| 1 | 2 |');
  assert.ok(mismatch.every((b) => b.t !== 'table'));
});

test('markdown: valid table pads short rows; br becomes a line break', () => {
  const [t] = parseMarkdown('| A | B | C |\n|:--|--:|---|\n| 1 | 2 |\n| | | |\n| x | y | z |');
  assert.equal(t.t, 'table');
  assert.equal((t as any).rows.length, 2);
  assert.equal((t as any).rows[0].length, 3);
  assert.deepEqual(parseInline('one<br>two<br/>three<BR />four').map((i: any) => i.text), ['one\ntwo\nthree\nfour']);
  const [t2] = parseMarkdown('| A | B |\n|---|---|\n| a<br>b | c |');
  assert.equal((t2 as any).rows[0][0][0].text, 'a\nb');
});
