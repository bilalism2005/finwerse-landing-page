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

// ---- Answer experience v3 (spec/ui.md "Ask AI answer experience v3", spec/agent.md 15.3-15.5) -------
import {
  normalizeBlocks, normalizeChips, blockRenderMode, validateBlockData, bandView, formatScore, formatRupees,
  changeWords, barGeometry, compareUsesColumns, stripWraps, splitAdvice, splitLimits, blockA11yLabel,
  chipA11yLabel, chipState, parseAnswerPayload, announcementFor, answerParts, isStructured, safeHttpsUrl,
  gainWords, toneView, statusWord, BAND_LABELS, MAX_BLOCKS, MAX_CHIPS,
} from './blocks.ts';
import { getBand } from '../theme/score-band.ts';

const strip = (extra: object = {}) => ({
  id: 'b1', type: 'score_strip', v: 1, title: 'Reliance, overall score', caption: 'Three periods.', as_of: '2026-12-18',
  status: 'fresh', text: 'Short 12.4 weak', a11y: 'Reliance overall. As of 18 December 2026. Short: 12.4, weak, red band.',
  data: { subject: { symbol: 'RELIANCE', name: 'Reliance' }, score_type: 'overall', highlight_period: 'medium',
    periods: [{ period: 'short', score: 12.4 }, { period: 'medium', score: 48.1 }, { period: 'long', score: 71 }] },
  ...extra,
});

test('v3: the SSE parser delivers blocks, chips and the part field on token', () => {
  const p = new SseParser();
  const out = p.feed(
    'event: token\ndata: {"seq":1,"text":"Hi","part":"summary"}\n\n' +
    `event: blocks\ndata: ${JSON.stringify({ seq: 2, blocks: [strip()] })}\n\n` +
    'event: chips\ndata: {"seq":3,"chips":[{"id":"c1","label":"Deeper analysis","kind":"deeper"}]}\n\n');
  const evs = out.map(toChatEvent) as any[];
  assert.equal(evs[0].part, 'summary');
  assert.equal(evs[1].type, 'blocks');
  assert.equal(evs[2].type, 'chips');
});

test('band mapping equals the app getBand at the edges, with a text label for every band', () => {
  for (const [score, band] of [[39.99, 'red'], [40, 'amber'], [40.5, 'amber'], [65, 'amber'], [65.5, 'green'], [66, 'green'], [0, 'red'], [-100, 'red'], [100, 'green']] as const) {
    assert.equal(bandView(score).band, getBand(score), `score ${score}`);
    assert.equal(bandView(score).band, band, `score ${score}`);
    assert.equal(bandView(score).label, BAND_LABELS[band]);
  }
  assert.deepEqual([BAND_LABELS.red, BAND_LABELS.amber, BAND_LABELS.green], ['Weak', 'Okayish', 'Strong']);
  // a missing score is "No score yet" and unbanded; a score of 0 is a score
  assert.deepEqual(bandView(null), { band: null, label: 'No score yet' });
  assert.deepEqual(bandView(undefined), { band: null, label: 'No score yet' });
  assert.deepEqual(bandView(Number.NaN), { band: null, label: 'No score yet' });
  assert.equal(bandView(0).band, 'red');
  assert.equal(formatScore(0), '0.0');
  assert.equal(formatScore(-0.04), '0.0');
  assert.equal(formatScore(12.44), '12.4');
});

test('formatting: rupees with Indian grouping, change always in words', () => {
  assert.equal(formatRupees(1420.5), '\u20B91,420.50');
  assert.equal(formatRupees(123456.789), '\u20B91,23,456.79');
  assert.equal(formatRupees(12), '\u20B912.00');
  assert.equal(changeWords('up', 1.2), 'up 1.2%');
  assert.equal(changeWords('down', -0.44), 'down 0.4%');
  assert.equal(changeWords(null, -2), 'down 2.0%');
  assert.equal(changeWords('flat', 0), 'unchanged');
  assert.equal(changeWords(null, null), null);
  assert.deepEqual(gainWords(1500, 14.7), { word: 'gain', text: 'gain \u20B91,500.00 (14.7%)' });
  assert.equal(gainWords(-200, -3).word, 'loss');
  assert.deepEqual(toneView('negative', 'negative'), { word: 'negative', kind: 'negative' });
  assert.deepEqual(toneView('weird'), { word: 'unknown', kind: 'neutral' });
  assert.equal(safeHttpsUrl('https://example.com/a'), 'https://example.com/a');
  assert.equal(safeHttpsUrl('http://example.com'), null);
  assert.equal(safeHttpsUrl('javascript:alert(1)'), null);
  assert.equal(safeHttpsUrl(null), null);
});

test('bar geometry: centre tick at zero, fill from the centre toward the value, clamped', () => {
  assert.deepEqual(barGeometry({ min: -100, max: 100, value: 50 }), { left: 50, width: 25, centre: 50 });
  assert.deepEqual(barGeometry({ min: -100, max: 100, value: -50 }), { left: 25, width: 25, centre: 50 });
  assert.deepEqual(barGeometry({ min: -100, max: 100, value: 500 }), { left: 50, width: 50, centre: 50 });
  assert.equal(barGeometry(null), null);
  assert.equal(barGeometry({ value: 'x' }), null);
  assert.deepEqual(barGeometry({ value: 0 }), { left: 50, width: 0, centre: 50 });
});

test('blocks: normalisation drops bad entries, de-duplicates by id, caps at 8, keeps received order', () => {
  assert.deepEqual(normalizeBlocks(null), []);
  assert.deepEqual(normalizeBlocks('x'), []);
  assert.deepEqual(normalizeBlocks({}), []);
  const many = Array.from({ length: 12 }, (_, i) => strip({ id: `b${i}` }));
  const out = normalizeBlocks([null, 5, 'x', { type: 'score_strip' }, { id: 'z' }, ...many, strip({ id: 'b0' })]);
  assert.equal(out.length, MAX_BLOCKS);
  assert.deepEqual(out.map((b) => b.id), many.slice(0, 8).map((b: any) => b.id));
  const odd = normalizeBlocks([{ id: 'a', type: 'future_type', status: 'bogus', data: 'nope', title: 5, a11y: null }])[0];
  assert.equal(odd.status, 'fresh');
  assert.deepEqual(odd.data, {});
  assert.equal(odd.title, '');
  assert.equal(odd.a11y, '');
  assert.equal(odd.as_of, null);
});

test('blocks: unknown type, malformed data and missing status fall back correctly; known data renders visually', () => {
  const b = (o: object) => normalizeBlocks([{ id: 'x', type: 'score_strip', data: {}, ...o }])[0];
  assert.equal(blockRenderMode(normalizeBlocks([strip()])[0]), 'visual');
  assert.equal(blockRenderMode(b({ type: 'brand_new', data: { a: 1 }, text: 'Plain line' })), 'text');
  assert.equal(blockRenderMode(b({ data: { periods: 'oops' } })), 'text');
  assert.equal(blockRenderMode(b({ data: { periods: [{ period: 5 }] } })), 'text');
  assert.equal(blockRenderMode(b({ status: 'missing' })), 'missing');
  assert.equal(blockRenderMode(b({ type: 'nonsense', status: 'missing' })), 'missing');
  // minimum shapes of every known type
  assert.equal(validateBlockData('driver_list', { rows: [{ label: 'Technical' }] }), true);
  assert.equal(validateBlockData('driver_list', { rows: [] }), false);
  assert.equal(validateBlockData('price_card', { price: 10, symbol: 'X' }), true);
  assert.equal(validateBlockData('price_card', { price: '10', symbol: 'X' }), false);
  assert.equal(validateBlockData('compare_grid', { stocks: [{}, {}], rows: [{ cells: [] }] }), true);
  assert.equal(validateBlockData('compare_grid', { stocks: [{}], rows: [{ cells: [] }] }), false);
  assert.equal(validateBlockData('trade_card', { symbol: 'T', buy: {}, sell: {} }), true);
  assert.equal(validateBlockData('trade_card', { symbol: 'T' }), false);
  assert.equal(validateBlockData('news_list', { items: [{ headline: 'h' }] }), true);
  assert.equal(validateBlockData('ranked_list', { periods: [{ period: 'long', rows: [] }] }), true);
  assert.equal(validateBlockData('holdings_list', { rows: [{ symbol: 'A' }] }), true);
  assert.equal(validateBlockData('fact_list', { rows: [{ label: 'PE' }] }), true);
  assert.equal(validateBlockData('spark_line', { points: [] }), false); // reserved, never drawn
});

test('blocks: status words and accessibility labels (row by row, as-of, Not available)', () => {
  const blk = normalizeBlocks([strip()])[0];
  assert.equal(blockA11yLabel(blk), 'Reliance overall. As of 18 December 2026. Short: 12.4, weak, red band.');
  // no server label: title, as-of date, then the plain text rows
  const noA11y = normalizeBlocks([strip({ a11y: '', text: 'Short 12.4 weak\nMedium 48.1 okayish' })])[0];
  assert.equal(blockA11yLabel(noA11y), 'Reliance, overall score. As of 18 Dec 2026. Short 12.4 weak. Medium 48.1 okayish.');
  const missing = normalizeBlocks([strip({ status: 'missing' })])[0];
  assert.equal(blockA11yLabel(missing), 'Reliance, overall score. Not available.');
  const review = normalizeBlocks([strip({ status: 'under_review' })])[0];
  assert.ok(blockA11yLabel(review).startsWith('Under review. '));
  assert.equal(statusWord('under_review'), 'Under review');
  assert.equal(statusWord('stale'), 'Older than usual');
  assert.equal(statusWord('fresh'), null);
  assert.equal(statusWord('missing'), null);
});

test('chips: normalisation (max 4, no duplicates, labels required) and accessible labels per state', () => {
  assert.deepEqual(normalizeChips(undefined), []);
  const raw = [
    { id: 'a', label: 'Deeper analysis', kind: 'deeper' }, { id: 'a', label: 'dup id', kind: 'next' },
    { id: 'b', label: 'deeper ANALYSIS', kind: 'next' }, { id: 'c', label: '  ', kind: 'next' }, { label: 'no id' }, null,
    { id: 'd', label: 'What does RSI mean?', kind: 'explain_term' }, { id: 'e', label: 'Compare with another stock', kind: 'compare' },
    { id: 'f', label: 'Show Short and Long' }, { id: 'g', label: 'fifth' },
  ];
  const out = normalizeChips(raw);
  assert.deepEqual(out.map((c) => c.id), ['a', 'd', 'e', 'f']);
  assert.equal(out.length, MAX_CHIPS);
  assert.equal(out[3].kind, 'next');
  const chip = out[0];
  assert.equal(chipA11yLabel(chip, 'enabled'), 'Deeper analysis');
  assert.match(chipA11yLabel(chip, 'busy'), /Wait until the answer is finished/);
  assert.match(chipA11yLabel(chip, 'older'), /newest answer/);
  assert.equal(chipState({ isLatest: true, busy: false, hasServerId: true }), 'enabled');
  assert.equal(chipState({ isLatest: true, busy: true, hasServerId: true }), 'busy');
  assert.equal(chipState({ isLatest: true, busy: false, hasServerId: false }), 'busy');
  assert.equal(chipState({ isLatest: false, busy: false, hasServerId: true }), 'older');
});

test('layout choices: compare grid falls back to stacked cards at large text or a narrow screen; strip wraps at large text', () => {
  assert.equal(compareUsesColumns(390 - 60, 1, 2), true);
  assert.equal(compareUsesColumns(390 - 60, 1, 3), true);
  assert.equal(compareUsesColumns(390 - 60, 1, 4), false); // 4 columns do not fit a phone
  assert.equal(compareUsesColumns(800, 1, 4), true);
  assert.equal(compareUsesColumns(800, 2, 2), false); // 200% text: stacked
  assert.equal(compareUsesColumns(800, 1, 5), false);
  assert.equal(compareUsesColumns(800, 1, 1), false);
  assert.equal(stripWraps(1), false);
  assert.equal(stripWraps(2), true);
});

test('summary and meaning parts: the advice line and the limits line are split off, nothing is lost', () => {
  const adv = 'This is analysis of Finwerse scores, not trade advice.';
  assert.deepEqual(splitAdvice(`Reliance reads okayish for the Medium period.\n\n${adv}`), { summary: 'Reliance reads okayish for the Medium period.', advice: adv });
  assert.deepEqual(splitAdvice(`Reads weak. ${adv}`), { summary: 'Reads weak.', advice: adv });
  assert.deepEqual(splitAdvice('Just a summary.'), { summary: 'Just a summary.', advice: '' });
  assert.deepEqual(splitAdvice(adv), { summary: '', advice: adv });
  const m = '- **Technical** reads weak.\n- **Safety** reads strong.\n\nSome data is older than usual.';
  assert.deepEqual(splitLimits(m), { meaning: '- **Technical** reads weak.\n- **Safety** reads strong.', limits: 'Some data is older than usual.' });
  assert.deepEqual(splitLimits('- one\n- two'), { meaning: '- one\n- two', limits: '' });
  assert.deepEqual(splitLimits('Only a limits line.'), { meaning: '', limits: 'Only a limits line.' });
  // while streaming nothing is split; history parts are taken as stored
  assert.deepEqual(answerParts({ summary: `S.\n\n${adv}`, meaning: '- a\n\nLimit.' }, false),
    { summary: `S.\n\n${adv}`, advice: '', meaning: '- a\n\nLimit.', limits: '' });
  assert.deepEqual(answerParts({ summary: 'S.', advice: 'A', meaning: '- M', limits: 'L' }, true), { summary: 'S.', advice: 'A', meaning: '- M', limits: 'L' });
  assert.equal(isStructured({}), false);
  assert.equal(isStructured({ summary: '' }), true);
  assert.equal(isStructured({ blocks: [] }), false);
});

test('history payload: a v3 payload round-trips; anything else renders content', () => {
  const payload = {
    v: 3, prose: { summary: 'Reads okayish.', advice: 'Not advice.', meaning: '- **Technical** weak.', limits: 'Older data.' },
    blocks: [strip(), { id: 'bad' }, strip({ id: 'b2', type: 'new_kind', text: 'fallback' })],
    chips: [{ id: 'c1', label: 'Deeper analysis', kind: 'deeper' }, { id: 'c1', label: 'dup', kind: 'x' }],
    workflow: 'overview', depth: 'default', data_as_of: '2026-12-18',
  };
  const a = parseAnswerPayload(payload)!;
  assert.equal(a.summary, 'Reads okayish.');
  assert.equal(a.limits, 'Older data.');
  assert.deepEqual(a.blocks.map((b) => b.id), ['b1', 'b2']);
  assert.equal(a.chips.length, 1);
  assert.equal(a.dataAsOf, '2026-12-18');
  assert.equal(a.deep, false);
  for (const bad of [null, undefined, 'x', 5, [], {}, { v: 2, prose: { summary: 'x' } }, { v: 3 }, { v: 3, prose: {}, blocks: 'no' }]) {
    assert.equal(parseAnswerPayload(bad), null, JSON.stringify(bad));
  }
  assert.equal(parseAnswerPayload({ v: 3, prose: { summary: '' }, blocks: [strip()] })!.blocks.length, 1);
});

test('announcement: the summary, then "Numbers are below" when there are blocks', () => {
  assert.equal(announcementFor({ summary: 'Reads **okayish**.', blocks: [normalizeBlocks([strip()])[0]], content: 'x' }), 'Reads okayish. Numbers are below.');
  assert.equal(announcementFor({ summary: 'Reads okayish.', content: 'x' }), 'Reads okayish.');
  assert.equal(announcementFor({ content: 'A *plain* old answer' }), 'A plain old answer');
});

test('large lists: 200 rows normalise and validate quickly and keep order', () => {
  const rows = Array.from({ length: 200 }, (_, i) => ({ rank: i + 1, label: `Row ${i}`, score: i % 100, value_text: String(i) }));
  const t0 = Date.now();
  const [b] = normalizeBlocks([{ id: 'big', type: 'driver_list', title: 't', data: { rows } }]);
  assert.equal(blockRenderMode(b), 'visual');
  assert.equal(b.data.rows.length, 200);
  assert.equal(b.data.rows[199].label, 'Row 199');
  assert.ok(Date.now() - t0 < 200);
});

test('dates in blocks are formatted by the client: ISO strings and timestamps never show raw', () => {
  assert.equal(formatAsOf('2026-12-18'), '18 Dec 2026');
  assert.equal(formatAsOf('2026-12-18T10:15:00Z'), '18 Dec 2026');
  assert.equal(formatAsOf('2026-03-05T00:00:00+05:30'), '5 Mar 2026');
  const noA11y = normalizeBlocks([strip({ a11y: '', as_of: '2026-12-18T10:15:00Z' })])[0];
  assert.ok(blockA11yLabel(noA11y).includes('As of 18 Dec 2026'));
  assert.ok(!/\d{4}-\d{2}-\d{2}/.test(blockA11yLabel(noA11y)));
});

const RANKED_MEANING = "Finwerse's probability scores are not available yet, so today's overall scores are used.";
const NEWS_MEANING = 'Some data is older than usual; the date is shown on each block. Social-media chatter is not available yet.';

test('F2: a meaning part with only the limits sentence is the limits line, live and from history', () => {
  for (const text of [RANKED_MEANING, NEWS_MEANING]) {
    assert.deepEqual(splitLimits(text), { meaning: '', limits: text });
    const live = answerParts({ summary: 'x.', meaning: text }, true);
    assert.deepEqual([live.meaning, live.limits], ['', text]);
    const streaming = answerParts({ summary: 'x.', meaning: text }, false); // never flashes under the heading
    assert.deepEqual([streaming.meaning, streaming.limits], ['', text]);
    const hist = answerParts({ summary: 'x.', advice: '', meaning: text, limits: '' }, true);
    assert.deepEqual([hist.meaning, hist.limits], ['', text]);
  }
  // with bullets, the last paragraph is still the limits line and the items stay under the heading
  const cmp = answerParts({ summary: 'x.', meaning: `- **Overall score**: How.\n- **Technical score**: How.\n\n${NEWS_MEANING}` }, true);
  assert.equal(cmp.meaning, '- **Overall score**: How.\n- **Technical score**: How.');
  assert.equal(cmp.limits, NEWS_MEANING);
  // a streaming list keeps its (partial) item under the heading
  assert.equal(answerParts({ summary: 'x.', meaning: '- **Tech' }, false).meaning, '- **Tech');
  assert.equal(answerParts({ summary: 'x.', meaning: '' }, true).meaning, '');
});

test('F8: score cells say Under review / Not available in words, never coloured; scores stay banded', () => {
  assert.deepEqual(bandView(null, 'under_review'), { band: null, label: 'Under review' });
  assert.deepEqual(bandView(null, 'missing'), { band: null, label: 'Not available' });
  assert.deepEqual(bandView(null, 'fresh'), { band: null, label: 'No score yet' });
  assert.deepEqual(bandView(null, undefined), { band: null, label: 'No score yet' });
  assert.equal(bandView(48.1, 'under_review').label, 'Okayish'); // a real score keeps its band and word
  assert.equal(bandView(0, 'missing').band, 'red');
});

test('F8: gainWords accepts the server direction words and falls back to the sign', () => {
  assert.equal(gainWords(100, 5, 'gain').word, 'gain');
  assert.equal(gainWords(-100, -5, 'loss').word, 'loss');
  assert.equal(gainWords(0, 0, 'flat').word, 'no change');
  assert.equal(gainWords(100, 5, 'up').word, 'gain');
  assert.equal(gainWords(-100, -5, 'down').word, 'loss');
  assert.equal(gainWords(-100, -5).word, 'loss');
  assert.equal(gainWords(100, 5, 'sideways').word, 'gain');
  assert.equal(gainWords(null, null).word, 'no change');
});

test('plain words: the band words are Weak, Okayish, Strong and fixed texts avoid hard words', () => {
  assert.deepEqual([BAND_LABELS.red, BAND_LABELS.amber, BAND_LABELS.green], ['Weak', 'Okayish', 'Strong']);
  const fixed = [chipA11yLabel({ id: 'a', label: 'L', kind: 'next' }, 'busy'), chipA11yLabel({ id: 'a', label: 'L', kind: 'next' }, 'older'), announcementFor({ summary: 's', blocks: [normalizeBlocks([strip()])[0]], content: '' })];
  for (const t of fixed) assert.ok(!/middling|suggestion|available while|laid out/i.test(t), t);
});

test('chat list stays at the newest message unless the reader scrolled up (bug 2026-12-22)', async () => {
  const { isNearBottom, shouldStick, STICK_THRESHOLD } = await import('./scroll.ts');
  // at the very end, and resting just above it, both count as the bottom
  assert.equal(isNearBottom(1200, 800, 2000), true);
  assert.equal(isNearBottom(2000 - 800 - (STICK_THRESHOLD - 1), 800, 2000), true);
  // scrolled up to read an earlier answer: not pinned
  assert.equal(isNearBottom(300, 800, 2000), false);
  // a short chat that fits on screen is always at the bottom
  assert.equal(isNearBottom(0, 800, 500), true);
  // opening a chat or sending a message always jumps to the end; otherwise only when pinned
  assert.equal(shouldStick({ pinned: false, threadChanged: true }), true);
  assert.equal(shouldStick({ pinned: false, newUserMessage: true }), true);
  assert.equal(shouldStick({ pinned: true }), true);
  assert.equal(shouldStick({ pinned: false }), false);
});

test('one money formatter: Indian grouping, paise on prices, whole rupees on totals, plurals (UI audit 2026-12-22)', async () => {
  const { formatPrice, formatAmount, formatCount, plural } = await import('../format/money.ts');
  assert.equal(formatPrice(1235.5), '\u20B91,235.50');
  assert.equal(formatPrice(1234567.891), '\u20B912,34,567.89');
  assert.equal(formatAmount(1235500.4), '\u20B912,35,500');
  assert.equal(formatAmount(-1200), '-\u20B91,200');
  assert.equal(formatAmount(-0.2), '\u20B90');
  assert.equal(formatCount(12500), '12,500');
  assert.equal(formatPrice(null), '');
  assert.equal(plural(1, 'trade', 'trades'), '1 trade');
  assert.equal(plural(2, 'trade', 'trades'), '2 trades');
  assert.equal(plural(12500, 'share', 'shares'), '12,500 shares');
});

test('↑ jump: goes to the start of the message above the top of the screen, then the one before it', async () => {
  const { previousStart } = await import('./scroll.ts');
  const starts = [0, 400, 900, 1500];
  assert.equal(previousStart(starts, 1200), 900);   // reading inside the 3rd message: its own start
  assert.equal(previousStart(starts, 900), 400);    // already at a message start: the one before it
  assert.equal(previousStart(starts, 905), 400);    // within the slack of a start counts as "at" it
  assert.equal(previousStart(starts, 3), 0);        // near the top: the top
  assert.equal(previousStart([], 500), 0);
});

test('scores card and ranked list: both move sides, rise first, older one-side shapes left to the old drawing (rule 72, 10u/10v)', async () => {
  const { cardMoveLines, rankedMoveLines, rankedMoveText, moveRowLabel } = await import('./blocks.ts');
  // New grid tile: both lines, with levels and each side's own came-true count.
  const tile = {
    period: 'short', dir: null, move_text: null, came_true: null, rank: 226, total: 2014,
    up: { level_text: '\u20b91,286.40', move_text: '+4.2%', came_true: 58, line: '\u25b2 Rose to \u20b91,286.40 (+4.2%) \u00b7 right 58 of 100 times' },
    dn: { level_text: '\u20b91,188.85', move_text: '\u22123.7%', came_true: 57.4, line: '' },
  };
  assert.deepEqual(cardMoveLines(tile), {
    up: { dir: 'up', level: '\u20b91,286.40', move: '+4.2%', cameTrue: 58 },
    dn: { dir: 'down', level: '\u20b91,188.85', move: '\u22123.7%', cameTrue: 57 },
  });
  // No base price: levels null, the % stays; a missing came-true stays null (no made-up number).
  assert.deepEqual(cardMoveLines({ up: { level_text: null, move_text: '+4.2%', came_true: null }, dn: null }),
    { up: { dir: 'up', level: null, move: '+4.2%', cameTrue: null }, dn: null });
  // Older stored tile (one side in dir / move_text): not read as the new shape, so it is drawn as before.
  assert.equal(cardMoveLines({ period: 'short', dir: 'up', move_text: '+4.4%', came_true: 58 }), null);
  assert.equal(cardMoveLines({ up: { move_text: '' }, dn: 'x' }), null);
  assert.equal(cardMoveLines(null), null);
  assert.equal(moveRowLabel('up', true), '\u25b2 Rose to');
  assert.equal(moveRowLabel('down', true), '\u25bc Fell to');
  assert.equal(moveRowLabel('down', false), '\u25bc Fell');

  // Ranked row: both sides, rise first whatever the key order, percentages only.
  const lines = rankedMoveLines({ move: null, moves: { dn: { dir: 'down', move_text: '\u22123.7%', came_true: 57 }, up: { dir: 'up', move_text: '+4.2%', came_true: 58 } } });
  assert.deepEqual(lines.map((l) => l.dir), ['up', 'down']);
  assert.equal(lines.map(rankedMoveText).join(' \u00b7 '), '\u25b2 +4.2% (58) \u00b7 \u25bc \u22123.7% (57)');
  assert.equal(rankedMoveText({ dir: 'up', level: null, move: '+4.2%', cameTrue: null }), '\u25b2 +4.2%');
  // Only one side stored: only that side (nothing invented); older row with `move` only: [] (old drawing).
  assert.deepEqual(rankedMoveLines({ moves: { up: { move_text: '+1.0%', came_true: 50 } } }).map((l) => l.dir), ['up']);
  assert.deepEqual(rankedMoveLines({ move: { dir: 'up', move_text: '+4.4%', came_true: 58 } }), []);
  assert.deepEqual(rankedMoveLines({ moves: null }), []);
});

test('chat blocks never choose one move side and never explain a choice', async () => {
  const { readFileSync } = await import('node:fs');
  const files = ['./blocks.ts', '../components/chat/blocks/FactList.tsx', '../components/chat/blocks/RankedList.tsx'];
  for (const f of files) {
    const src = readFileSync(new URL(f, import.meta.url), 'utf8');
    assert.ok(!/moveSide|move_side/.test(src), `${f} names a side choice`);
    assert.ok(!/Shown because/i.test(src), `${f} explains a side choice`);
  }
  // The two-sided drawing uses neutral text colours, never the positive/negative tokens.
  const grid = readFileSync(new URL('../components/chat/blocks/FactList.tsx', import.meta.url), 'utf8');
  const lineCell = grid.slice(grid.indexOf('const lineCell'), grid.indexOf('const hasNifty'));
  assert.ok(lineCell.length > 0 && !/positive|negative/.test(lineCell));
  const ranked = readFileSync(new URL('../components/chat/blocks/RankedList.tsx', import.meta.url), 'utf8');
  const both = ranked.slice(ranked.indexOf('{lines.length > 0 ?'), ranked.indexOf('rankedMoveText).join'));
  assert.ok(both.length > 0 && !/positive|negative/.test(both));
});
