/**
 * Ask AI v2 store flow tests with a fake API and a fake fetch (no network, no React Native).
 * Run from apps/mobile: npm run test:chat
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createChatV2Store, mapServerMessages, NOTE_EARLIER_QUESTION, NOTE_EARLIER_REQUEST, NOTE_SKIPPED, NOTE_ANSWERED_BY_REPLY } from './store.ts';
import type { ChatApi } from './store.ts';
import type { ConsentState } from './types.ts';

const enc = new TextEncoder();
const ev = (type: string, p: object) => `event: ${type}\ndata: ${JSON.stringify(p)}\n\n`;
function resp(chunks: string[], status = 200) {
  let i = 0;
  return {
    ok: status < 400, status, headers: { get: (k: string) => (k.toLowerCase() === 'x-thread-id' ? 't-1' : null) },
    body: { getReader: () => ({ read: async () => (i < chunks.length ? { done: false, value: enc.encode(chunks[i++]) } : { done: true }) }) },
    json: async () => ({}),
  };
}
const httpErr = (status: number, data: any = {}) => ({ response: { status, data, headers: {} } });
const consentOk: ConsentState = { current_notice_version: 'draft-1', notice_version_accepted: 'draft-1', improvement_consent: false };

function setup(over: Partial<ChatApi> = {}, responses: any[] = []) {
  const calls: any[] = [];
  const api: ChatApi = {
    listThreads: async () => [], getThread: async () => { throw httpErr(404); },
    deleteAllThreads: async () => {}, deleteThread: async () => {}, sendFeedback: async () => {},
    getConsent: async () => consentOk, putConsent: async (b) => ({ ...consentOk, notice_version_accepted: b.accept_notice_version ?? null }),
    ...over,
  };
  const store = createChatV2Store({
    api,
    stream: {
      baseUrl: 'https://api.test', getToken: async () => 'tok', sleep: async () => {},
      fetchImpl: async (url: string, init: any) => { calls.push({ url, body: JSON.parse(init.body) }); return responses.shift(); },
    },
  });
  return { store, calls };
}

const confirmCard = (extra: object = {}) => ev('confirm', {
  seq: 1, pending_id: 'p1', action_id: 'a1', confirmation_token: 'ct', summary: 'Add 10 shares of TCS at 3,500.00',
  fields: [{ label: 'Quantity', value: '10' }], expires_at: '2999-01-01T00:00:00Z', ...extra,
});

test('F1: init failure is recoverable: not marked initialised, retry succeeds', async () => {
  let n = 0;
  const { store } = setup({ getConsent: async () => { if (n++ === 0) throw {}; return consentOk; }, listThreads: async () => [{ id: 't9', title: 'x', last_active_at: '2026-12-01' }], getThread: async () => ({ id: 't9', title: 'x', messages: [], pending: null, next_before: null }) });
  await store.getState().init();
  assert.equal(store.getState().initialized, false);
  assert.equal(store.getState().initFailed, true);
  assert.equal(store.getState().loading, false);
  assert.ok(store.getState().error?.retryable);
  await store.getState().reinit();
  const s = store.getState();
  assert.equal(s.initialized, true);
  assert.equal(s.initFailed, false);
  assert.equal(s.consent?.current_notice_version, 'draft-1');
  assert.equal(s.noticeRequired, false);
  assert.equal(s.error, null);
});

test('F1: a 404 on consent (server switch off) shows unavailable, not a retry loop', async () => {
  const { store } = setup({ getConsent: async () => { throw httpErr(404); } });
  await store.getState().init();
  assert.equal(store.getState().unavailable, true);
  assert.equal(store.getState().initFailed, false);
});

test('F1: accept works with consent null by fetching the notice version', async () => {
  let put: any = null;
  const { store } = setup({ putConsent: async (b) => { put = b; return { ...consentOk, notice_version_accepted: b.accept_notice_version ?? null }; } });
  assert.equal(store.getState().consent, null);
  const ok = await store.getState().acceptNotice(false);
  assert.equal(ok, true);
  assert.deepEqual(put, { accept_notice_version: 'draft-1', improvement_consent: false });
  assert.equal(store.getState().noticeRequired, false);
});

test('F1: gate can re-fetch consent (loadConsent) and reports failure', async () => {
  let fail = true;
  const { store } = setup({ getConsent: async () => { if (fail) throw {}; return { ...consentOk, current_notice_version: 'draft-2' }; } });
  assert.equal(await store.getState().loadConsent(), false);
  fail = false;
  assert.equal(await store.getState().loadConsent(), true);
  assert.equal(store.getState().consent?.current_notice_version, 'draft-2');
});

test('F2: /chat/confirm body is exactly the spec body, no via', async () => {
  const { store, calls } = setup({}, [
    resp([confirmCard(), ev('done', { seq: 2, thread_id: 't-1' })]),
    resp([ev('token', { seq: 1, text: 'Done.' }), ev('done', { seq: 2 })]),
  ]);
  await store.getState().sendMessage('add 10 TCS');
  const card = store.getState().messages.find((m) => m.kind === 'confirm')!;
  assert.ok(card.fresh);
  await store.getState().decide(card.id, 'confirm');
  const c = calls[1];
  assert.equal(c.url, 'https://api.test/chat/confirm');
  assert.deepEqual(Object.keys(c.body).sort(), ['action_id', 'blocks_v', 'confirmation_token', 'decision', 'pending_id', 'thread_id']);
  assert.deepEqual(c.body, { thread_id: 't-1', pending_id: 'p1', action_id: 'a1', confirmation_token: 'ct', decision: 'confirm', blocks_v: 1 });
  assert.equal(store.getState().messages.find((m) => m.id === card.id)?.resolved, 'Confirmed');
});

test('F2: a second tap on a decided card does nothing (no double submit)', async () => {
  const { store, calls } = setup({}, [
    resp([confirmCard(), ev('done', { seq: 2 })]),
    resp([ev('done', { seq: 1 })]),
  ]);
  await store.getState().sendMessage('x');
  const card = store.getState().messages.find((m) => m.kind === 'confirm')!;
  await store.getState().decide(card.id, 'cancel');
  await store.getState().decide(card.id, 'confirm');
  assert.equal(calls.length, 2);
});

test('F5: deleting an already-deleted thread (404) counts as success', async () => {
  const { store } = setup({ deleteThread: async () => { throw httpErr(404); } }, [resp([ev('token', { seq: 1, text: 'hi' }), ev('done', { seq: 2, thread_id: 't-1' })])]);
  await store.getState().sendMessage('hello');
  assert.equal(store.getState().threadId, 't-1');
  const r = await store.getState().deleteCurrent();
  assert.deepEqual(r, { ok: true });
  assert.equal(store.getState().threadId, null);
  assert.equal(store.getState().messages.length, 0);
});

test('F5: other delete failures are reported, 409 says the chat is busy', async () => {
  const { store } = setup({ deleteThread: async () => { throw httpErr(409); } }, [resp([ev('token', { seq: 1, text: 'hi' }), ev('done', { seq: 2, thread_id: 't-1' })])]);
  await store.getState().sendMessage('hello');
  const r = await store.getState().deleteCurrent();
  assert.equal(r.ok, false);
  assert.match(r.message!, /still answering/);
  assert.equal(store.getState().threadId, 't-1');
});

test('F6: history cards are not "expired" unless the server says so; only the pending one is actionable', () => {
  const msgs = mapServerMessages({
    id: 't', title: null, next_before: null,
    pending: { pending_id: 'p-open' },
    messages: [
      { id: 'm1', role: 'assistant', kind: 'choices', content: '', created_at: '2026-12-01T10:00:00Z', payload: { pending_id: 'p-old', prompt: 'Which one?', options: [] } },
      { id: 'm2', role: 'assistant', kind: 'confirm', content: '', created_at: '2026-12-01T10:01:00Z', payload: { pending_id: 'p-old2', summary: 'Add X', action_id: 'a', confirmation_token: 'c' } },
      { id: 'm3', role: 'assistant', kind: 'choices', content: '', created_at: '2026-12-01T10:02:00Z', payload: { pending_id: 'p-open', prompt: 'Which stock?', options: [] } },
      { id: 'm4', role: 'assistant', kind: 'choices', content: '', created_at: '2026-12-01T10:03:00Z', payload: { pending_id: 'p-x', prompt: 'Q', options: [], state: 'expired' } },
      { id: 'm5', role: 'assistant', kind: 'confirm', content: '', created_at: '2026-12-01T10:04:00Z', payload: { pending_id: 'p-y', summary: 'S', action_id: 'a', confirmation_token: 'c', resolved: 'Confirmed' } },
    ],
  });
  assert.equal(msgs[0].expired, undefined);
  assert.equal(msgs[0].note, NOTE_EARLIER_QUESTION);
  assert.equal(msgs[1].note, NOTE_EARLIER_REQUEST);
  assert.equal(msgs[2].note, undefined);
  assert.equal(msgs[2].expired, undefined);
  assert.equal(msgs[2].resolved, undefined);
  assert.equal(msgs[3].expired, true);
  assert.equal(msgs[4].resolved, 'Confirmed');
});

test('F6: a non-pending history card cannot be answered', async () => {
  const { store, calls } = setup({
    getThread: async () => ({ id: 't', title: null, next_before: null, pending: null, messages: [
      { id: 'c1', role: 'assistant', kind: 'choices', content: '', created_at: '2026-12-01', payload: { pending_id: 'p', prompt: 'Q', options: [{ id: 'o', label: 'O' }] } },
    ] }),
  });
  await store.getState().openThread('t');
  await store.getState().chooseOption('c1', 'o', 'O');
  assert.equal(calls.length, 0);
});

test('F9: typed "yes" leaves an open confirm card alone until the server answers; other text skips it', async () => {
  const { store } = setup({}, [
    resp([confirmCard(), ev('done', { seq: 2 })]),
    resp([ev('token', { seq: 1, text: 'Added.' }), ev('done', { seq: 2 })]),
  ]);
  await store.getState().sendMessage('add TCS');
  const id = store.getState().messages.find((m) => m.kind === 'confirm')!.id;
  const p = store.getState().sendMessage('Yes');
  // while the run is in flight the card is still open
  const during = store.getState().messages.find((m) => m.id === id)!;
  assert.equal(during.note, undefined);
  assert.equal(during.resolved, undefined);
  await p;
  assert.equal(store.getState().messages.find((m) => m.id === id)?.note, NOTE_ANSWERED_BY_REPLY);
});

test('F9: typed yes that fails leaves the confirm card open', async () => {
  const { store } = setup({}, [resp([confirmCard(), ev('done', { seq: 2 })]), resp([], 503)]);
  await store.getState().sendMessage('add TCS');
  const id = store.getState().messages.find((m) => m.kind === 'confirm')!.id;
  await store.getState().sendMessage('confirm');
  const c = store.getState().messages.find((m) => m.id === id)!;
  assert.equal(c.note, undefined);
  assert.ok(store.getState().error);
});

test('F9: any other typed text skips the open confirm card', async () => {
  const { store } = setup({}, [resp([confirmCard(), ev('done', { seq: 2 })]), resp([ev('token', { seq: 1, text: 'ok' }), ev('done', { seq: 2 })])]);
  await store.getState().sendMessage('add TCS');
  const id = store.getState().messages.find((m) => m.kind === 'confirm')!.id;
  await store.getState().sendMessage('what is RSI?');
  assert.equal(store.getState().messages.find((m) => m.id === id)?.note, NOTE_SKIPPED);
});

test('send posts only the new message and thread id, never history; 403 gate then replay after accept', async () => {
  const { store, calls } = setup({}, [
    resp([], 403), // placeholder replaced below
  ]);
  void calls;
  // 403 with a body needs json(): build explicitly
  const forbidden = { ok: false, status: 403, headers: { get: () => null }, json: async () => ({ code: 'notice_required', current_notice_version: 'draft-1' }) };
  const s2 = setup({}, [forbidden, resp([ev('token', { seq: 1, text: 'Hi' }), ev('done', { seq: 2, thread_id: 't-1' })])]);
  await s2.store.getState().sendMessage('hello');
  assert.equal(s2.store.getState().noticeRequired, true);
  assert.deepEqual(Object.keys(s2.calls[0].body).sort(), ['blocks_v', 'client_message_id', 'message']);
  await s2.store.getState().acceptNotice(false);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(s2.calls.length, 2);
  assert.equal(s2.calls[1].body.client_message_id, s2.calls[0].body.client_message_id);
  assert.equal(s2.store.getState().messages.at(-1)?.content, 'Hi');
});

const choicesEv = (pid: string, seq = 1) => ev('choices', {
  seq, pending_id: pid, prompt: 'Which stock do you mean?', options: [{ id: 'o1', label: 'Zomato' }], allow_free_text: true,
});

/** A stream that delivers `first` chunks, then stays open until release() is called, then delivers `rest`. */
function stalled(first: string[], rest: string[]) {
  let release!: () => void;
  const gate = new Promise<void>((r) => { release = r; });
  const chunks = [...first]; let stage = 0; let i = 0;
  const r = {
    ok: true, status: 200, headers: { get: (k: string) => (k.toLowerCase() === 'x-thread-id' ? 't-1' : null) },
    body: {
      getReader: () => ({
        read: async () => {
          if (stage === 0) {
            if (i < chunks.length) return { done: false, value: enc.encode(chunks[i++]) };
            stage = 1; await gate; i = 0; chunks.length = 0; chunks.push(...rest);
          }
          return i < chunks.length ? { done: false, value: enc.encode(chunks[i++]) } : { done: true };
        },
      }),
    },
    json: async () => ({}),
  };
  return { r, release };
}
const tick = () => new Promise((r) => setTimeout(r, 5));

test('no empty assistant bubble before the first token; one is created by the token', async () => {
  const s1 = stalled([], [ev('token', { seq: 1, text: 'Hi' }), ev('done', { seq: 2 })]);
  const { store } = setup({}, [s1.r]);
  const p = store.getState().sendMessage('hello');
  await tick();
  assert.equal(store.getState().streaming, true);
  assert.deepEqual(store.getState().messages.map((m) => m.role), ['user']);
  s1.release(); await p;
  assert.deepEqual(store.getState().messages.map((m) => m.content), ['hello', 'Hi']);
});

test('a choices card ends streaming while the stream is still open; late done is harmless', async () => {
  const s1 = stalled([choicesEv('p1')], [ev('done', { seq: 2, message_id: 'srv1' })]);
  const { store } = setup({}, [s1.r]);
  const p = store.getState().sendMessage('best stock?');
  await tick();
  const s = store.getState();
  assert.equal(s.streaming, false); // input re-enabled, Stop replaced by Send
  assert.deepEqual(s.messages.map((m) => m.kind), ['text', 'choices']); // no placeholder bubble
  assert.equal(s.statusLine, null);
  s1.release(); await p;
  const after = store.getState();
  assert.equal(after.streaming, false);
  assert.equal(after.messages.length, 2);
  assert.equal(after.messages[1].note, undefined); // still open
});

test('a new send while a stalled card stream is open is not clobbered by the old stream finishing', async () => {
  const s1 = stalled([choicesEv('p1')], [ev('done', { seq: 2 })]);
  const s2 = stalled([ev('token', { seq: 1, text: 'ok' })], [ev('done', { seq: 2 })]);
  const { store } = setup({}, [s1.r, s2.r]);
  const p1 = store.getState().sendMessage('best stock?');
  await tick();
  const p2 = store.getState().sendMessage('Zomato');
  await tick();
  s1.release(); await p1; await tick();
  assert.equal(store.getState().streaming, true); // second run still going
  s2.release(); await p2;
  assert.equal(store.getState().streaming, false);
});

test('repeated identical choices events produce one card; a stream failure after the card shows no error', async () => {
  const { store } = setup({}, [resp([choicesEv('p1', 1), choicesEv('p2', 2), choicesEv('p3', 3), ev('done', { seq: 4 })])]);
  await store.getState().sendMessage('best stock?');
  const cards = store.getState().messages.filter((m) => m.kind === 'choices');
  assert.equal(cards.length, 1);
  assert.equal(cards[0].choices?.pending_id, 'p3');
  assert.equal(cards[0].note, undefined);
  const { store: s2 } = setup({}, [resp([choicesEv('p1')]) ]);
  await s2.getState().sendMessage('x');
  assert.equal(s2.getState().messages.filter((m) => m.kind === 'choices').length, 1);
});

test('a choices card a different prompt is added, and a moved-on card stays Skipped', async () => {
  const other = ev('choices', { seq: 2, pending_id: 'q', prompt: 'Which timeframe?', options: [{ id: 'a', label: 'Short' }], allow_free_text: false });
  const { store } = setup({}, [resp([choicesEv('p1'), other, ev('done', { seq: 3 })]), resp([choicesEv('p9'), ev('done', { seq: 2 })])]);
  await store.getState().sendMessage('a');
  assert.equal(store.getState().messages.filter((m) => m.kind === 'choices').length, 2);
  await store.getState().sendMessage('b');
  const cards = store.getState().messages.filter((m) => m.kind === 'choices');
  assert.equal(cards.filter((m) => m.note === NOTE_SKIPPED).length, 2);
  assert.equal(cards.filter((m) => !m.note).length, 1);
});

// ---- Answer experience v3 -------------------------------------------------------------------------
import { latestAssistantId } from './store.ts';

const v3strip = (id = 'b1', extra: object = {}) => ({
  id, type: 'score_strip', v: 1, title: 'Overall', caption: 'c', as_of: '2026-12-18', status: 'fresh', text: 'Short 12.4 weak', a11y: 'a',
  data: { periods: [{ period: 'short', score: 12.4 }, { period: 'medium', score: 48.1 }, { period: 'long', score: 71 }] }, ...extra,
});
const ADVICE = 'This is analysis of Finwerse scores, not trade advice.';
const chipsEv = (seq: number) => ev('chips', { seq, chips: [{ id: 'c1', label: 'Deeper analysis', kind: 'deeper' }, { id: 'c2', label: 'What does RSI mean?', kind: 'explain_term' }] });
const v3stream = (msgId = 'srv-1') => [
  ev('tool_status', { seq: 1, label: 'Checking scores...', state: 'started' }),
  ev('token', { seq: 2, text: 'Reliance reads okayish for the Medium period.\n\n', part: 'summary' }),
  ev('token', { seq: 3, text: ADVICE, part: 'summary' }),
  ev('blocks', { seq: 4, blocks: [v3strip('b1'), v3strip('b2', { type: 'brand_new', data: { x: 1 }, text: 'plain fallback' })] }),
  ev('token', { seq: 5, text: '- **Technical** reads weak.\n\n', part: 'meaning' }),
  ev('token', { seq: 6, text: 'Some data is older than usual.', part: 'meaning' }),
  chipsEv(7),
  ev('done', { seq: 8, message_id: msgId, thread_id: 't-1', data_as_of: '2026-12-18' }),
];

test('v3: every /chat/stream request declares blocks_v 1; a chip tap sends only the ids', async () => {
  const { store, calls } = setup({}, [resp(v3stream()), resp([ev('token', { seq: 1, text: 'More.', part: 'summary' }), ev('done', { seq: 2, message_id: 'srv-2' })])]);
  await store.getState().sendMessage('Should I buy graphyte');
  assert.equal(calls[0].body.blocks_v, 1);
  const a = store.getState().messages.find((m) => m.role === 'assistant')!;
  await store.getState().tapChip(a.id, 'c1');
  assert.deepEqual(calls[1].body.chip, { message_id: 'srv-1', chip_id: 'c1' });
  assert.equal(calls[1].body.blocks_v, 1);
  assert.equal(calls[1].body.message, undefined, 'no free text is sent for a chip');
  assert.equal(calls[1].body.resume, undefined);
  assert.equal(calls[1].body.thread_id, 't-1');
  assert.deepEqual(Object.keys(calls[1].body.chip).sort(), ['chip_id', 'message_id']);
  // the chip's label appears as the user's message
  const users = store.getState().messages.filter((m) => m.role === 'user');
  assert.equal(users[users.length - 1].content, 'Deeper analysis');
});

test('v3: parts, blocks and chips attach to the one assistant message, in received order, with done last', async () => {
  const { store } = setup({}, [resp(v3stream())]);
  await store.getState().sendMessage('q');
  const msgs = store.getState().messages;
  assert.equal(msgs.length, 2);
  const a = msgs[1];
  assert.equal(a.summary, `Reliance reads okayish for the Medium period.\n\n${ADVICE}`);
  assert.equal(a.meaning, '- **Technical** reads weak.\n\nSome data is older than usual.');
  assert.deepEqual(a.blocks!.map((b) => b.id), ['b1', 'b2']);
  assert.deepEqual(a.chips!.map((c) => c.id), ['c1', 'c2']);
  assert.equal(a.serverId, 'srv-1');
  assert.equal(a.dataAsOf, '2026-12-18');
  assert.equal(a.streaming, false);
  assert.equal(store.getState().streaming, false);
  assert.ok(a.content.includes('Reliance reads okayish'));
});

test('v3: the summary shows before the blocks arrive (no skeleton) and the message stays streaming until done', async () => {
  let release!: () => void;
  const gate = new Promise<void>((r) => { release = r; });
  const parts = [v3stream()[1], v3stream()[2]];
  let i = 0;
  const slow = {
    ok: true, status: 200, headers: { get: () => 't-1' },
    body: { getReader: () => ({ read: async () => {
      if (i < parts.length) return { done: false, value: enc.encode(parts[i++]) };
      await gate;
      const rest = v3stream().slice(3);
      if (i - parts.length < rest.length) return { done: false, value: enc.encode(rest[i++ - parts.length]) };
      return { done: true };
    } }) },
    json: async () => ({}),
  };
  const { store } = setup({}, [slow]);
  const p = store.getState().sendMessage('q');
  await tick();
  const mid = store.getState().messages[1];
  assert.ok(mid.summary?.startsWith('Reliance reads okayish'));
  assert.equal(mid.blocks, undefined);
  assert.equal(mid.streaming, true);
  assert.equal(store.getState().streaming, true);
  release();
  await p;
  assert.equal(store.getState().messages[1].blocks!.length, 2);
});

test('v3: repeated or late blocks/chips events are idempotent; events after done change nothing', async () => {
  const s = v3stream();
  const late = [ev('blocks', { seq: 9, blocks: [v3strip('late')] }), ev('chips', { seq: 10, chips: [{ id: 'z', label: 'Late', kind: 'next' }] }), ev('token', { seq: 11, text: 'late', part: 'summary' })];
  const { store } = setup({}, [resp([...s.slice(0, 4), s[3], ...s.slice(4, 7), s[6], s[7], ...late])]);
  await store.getState().sendMessage('q');
  const a = store.getState().messages[1];
  assert.deepEqual(a.blocks!.map((b) => b.id), ['b1', 'b2']);
  assert.equal(a.chips!.length, 2);
  assert.ok(!a.summary!.includes('late'));
});

test('v3: malformed blocks and chips never crash; unusable entries are dropped, the text is still shown', async () => {
  const { store } = setup({}, [resp([
    ev('token', { seq: 1, text: 'Summary.', part: 'summary' }),
    ev('blocks', { seq: 2, blocks: 'not-an-array' }),
    ev('chips', { seq: 3, chips: [null, 5, { id: 'x' }, { label: 'y' }] }),
    ev('done', { seq: 4, message_id: 'srv-9' }),
  ])]);
  await store.getState().sendMessage('q');
  const a = store.getState().messages[1];
  assert.equal(a.summary, 'Summary.');
  assert.deepEqual(a.blocks, []);
  assert.deepEqual(a.chips, []);
  assert.equal(store.getState().error, null);
});

test('v3: an answer that is only blocks (no summary tokens) still creates the message and is not removed', async () => {
  const { store } = setup({}, [resp([ev('blocks', { seq: 1, blocks: [v3strip()] }), ev('done', { seq: 2, message_id: 'srv-3' })])]);
  await store.getState().sendMessage('q');
  assert.equal(store.getState().messages[1].blocks!.length, 1);
});

test('older server (no blocks, no chips, no parts): the text answer is exactly as before', async () => {
  const { store } = setup({}, [resp([ev('token', { seq: 1, text: 'Reliance: Short 12.4 weak. ' }), ev('token', { seq: 2, text: 'Medium 48.1.' }), ev('done', { seq: 3, message_id: 'srv-4' })])]);
  await store.getState().sendMessage('q');
  const a = store.getState().messages[1];
  assert.equal(a.content, 'Reliance: Short 12.4 weak. Medium 48.1.');
  assert.equal(a.summary, undefined);
  assert.equal(a.meaning, undefined);
  assert.equal(a.blocks, undefined);
  assert.equal(a.chips, undefined);
});

test('chips: tapping while a turn runs is ignored; the run can still be stopped', async () => {
  let release!: () => void;
  const gate = new Promise<void>((r) => { release = r; });
  const held = () => { let n = 0; return { ok: true, status: 200, headers: { get: () => 't-1' }, body: { getReader: () => ({ read: async () => { if (n++ === 0) return { done: false, value: enc.encode(ev('token', { seq: 1, text: 'x', part: 'summary' })) }; await gate; return { done: true }; } }) }, json: async () => ({}) }; };
  const { store, calls } = setup({}, [resp(v3stream('srv-1')), held()]);
  await store.getState().sendMessage('q1');
  const first = store.getState().messages[1];
  const p = store.getState().sendMessage('q2');
  await tick();
  assert.equal(store.getState().streaming, true);
  await store.getState().tapChip(first.id, 'c1');
  assert.equal(calls.length, 2, 'no request for a chip tapped while busy');
  assert.equal(store.getState().messages.filter((m) => m.role === 'user').length, 2);
  store.getState().stop();
  release();
  await p;
  assert.equal(store.getState().streaming, false);
});

test('chips: an older answer\'s chips and unknown ids do nothing; the newest answer\'s chips send', async () => {
  const { store, calls } = setup({}, [resp(v3stream('srv-1')), resp(v3stream('srv-2')), resp(v3stream('srv-3'))]);
  await store.getState().sendMessage('q1');
  await store.getState().sendMessage('q2');
  const [, a1, , a2] = store.getState().messages;
  assert.equal(latestAssistantId(store.getState().messages), a2.id);
  await store.getState().tapChip(a1.id, 'c1'); // older answer
  await store.getState().tapChip(a2.id, 'nope'); // not on this message
  await store.getState().tapChip('missing', 'c1');
  assert.equal(calls.length, 2);
  await store.getState().tapChip(a2.id, 'c2');
  assert.equal(calls.length, 3);
  assert.deepEqual(calls[2].body.chip, { message_id: 'srv-2', chip_id: 'c2' });
});

test('chips: a chip on a message the server has not stored yet (no server id) cannot be sent', async () => {
  const { store, calls } = setup();
  store.setState({ messages: [{ id: 'm1', role: 'assistant', kind: 'text', content: 'S', summary: 'S', chips: [{ id: 'c1', label: 'Deeper analysis', kind: 'deeper' }] }] });
  await store.getState().tapChip('m1', 'c1');
  assert.equal(calls.length, 0);
});

test('history: a v3 payload round-trips to parts, blocks and chips; no payload or a bad one shows content', () => {
  const payload = {
    v: 3, prose: { summary: 'Reads okayish.', advice: ADVICE, meaning: '- **Technical** weak.', limits: 'Older data.' },
    blocks: [v3strip('b1'), { id: 'junk' }, v3strip('b2', { type: 'brand_new' })],
    chips: [{ id: 'c1', label: 'Deeper analysis', kind: 'deeper' }], workflow: 'overview', depth: 'default', data_as_of: '2026-12-18',
  };
  const mk = (m: object) => mapServerMessages({ id: 't', title: null, pending: null, next_before: null, messages: [{ id: 'm', role: 'assistant', kind: 'text', content: 'PLAIN VERSION', created_at: '2026-12-18T10:00:00Z', ...m } as any] })[0];
  const ok = mk({ payload });
  assert.equal(ok.summary, 'Reads okayish.');
  assert.equal(ok.advice, ADVICE);
  assert.equal(ok.limits, 'Older data.');
  assert.deepEqual(ok.blocks!.map((b) => b.id), ['b1', 'b2']);
  assert.equal(ok.chips!.length, 1);
  assert.equal(ok.serverId, 'm');
  assert.equal(ok.content, 'PLAIN VERSION');
  for (const bad of [undefined, null, { v: 2 }, { v: 3 }, 'x', { v: 3, prose: null, blocks: null }]) {
    const m = mk({ payload: bad });
    assert.equal(m.summary, undefined, JSON.stringify(bad));
    assert.equal(m.blocks, undefined);
    assert.equal(m.content, 'PLAIN VERSION');
  }
  // user messages and cards ignore a payload of this shape
  const u = mapServerMessages({ id: 't', title: null, pending: null, next_before: null, messages: [{ id: 'u', role: 'user', kind: 'text', content: 'hi', payload, created_at: '1' } as any] })[0];
  assert.equal(u.blocks, undefined);
});

test('history reopened: chips of the newest historical answer are usable; blocks stay as stored', async () => {
  const payload = { v: 3, prose: { summary: 'S.', advice: '', meaning: '', limits: '' }, blocks: [v3strip()], chips: [{ id: 'c1', label: 'Deeper analysis', kind: 'deeper' }] };
  const { store, calls } = setup({
    listThreads: async () => [{ id: 't-1', title: 'x', last_active_at: '2026-12-18' }],
    getThread: async () => ({ id: 't-1', title: 'x', pending: null, next_before: null, messages: [
      { id: 'u1', role: 'user', kind: 'text', content: 'q', created_at: '1' }, { id: 'm1', role: 'assistant', kind: 'text', content: 'PLAIN', payload, created_at: '2' }] }),
  }, [resp([ev('token', { seq: 1, text: 'Deep.', part: 'summary' }), ev('done', { seq: 2, message_id: 'm2' })])]);
  await store.getState().init();
  const a = store.getState().messages[1];
  assert.equal(a.fresh, undefined, 'history is not announced or focused');
  await store.getState().tapChip(a.id, 'c1');
  assert.deepEqual(calls[0].body.chip, { message_id: 'm1', chip_id: 'c1' });
});

test('a stream replay (reconnect) clears the partial v3 parts so nothing is doubled', async () => {
  const s = v3stream();
  const broken = resp([s[1], s[3]]); // closes with no terminal event -> replay
  const { store } = setup({}, [broken, resp(v3stream())]);
  await store.getState().sendMessage('q');
  const a = store.getState().messages[1];
  assert.equal(a.summary, `Reliance reads okayish for the Medium period.\n\n${ADVICE}`);
  assert.equal(a.blocks!.length, 2);
});

test('v3: /chat/confirm declares blocks_v; its result message takes chips and blocks, and the analyse_trade chip sends only the ids', async () => {
  const result = [
    ev('token', { seq: 1, text: 'Done. I added the trade.', part: 'summary' }),
    ev('blocks', { seq: 2, blocks: [v3strip('r1')] }),
    ev('chips', { seq: 3, chips: [{ id: 'analyse_trade', label: 'Analyse this trade', kind: 'next' }] }),
    ev('done', { seq: 4, message_id: 'srv-conf', thread_id: 't-1' }),
  ];
  const { store, calls } = setup({}, [resp([confirmCard(), ev('done', { seq: 2 })]), resp(result), resp([ev('token', { seq: 1, text: 'Analysis.', part: 'summary' }), ev('done', { seq: 2, message_id: 'srv-an' })])]);
  await store.getState().sendMessage('add 10 TCS');
  const card = store.getState().messages.find((m) => m.kind === 'confirm')!;
  await store.getState().decide(card.id, 'confirm');
  assert.equal(calls[1].url, 'https://api.test/chat/confirm');
  assert.equal(calls[1].body.blocks_v, 1);
  const res = store.getState().messages[store.getState().messages.length - 1];
  assert.equal(res.kind, 'text');
  assert.equal(res.serverId, 'srv-conf');
  assert.equal(res.blocks!.length, 1);
  assert.deepEqual(res.chips, [{ id: 'analyse_trade', label: 'Analyse this trade', kind: 'next' }]);
  await store.getState().tapChip(res.id, 'analyse_trade');
  assert.equal(calls[2].url, 'https://api.test/chat/stream');
  assert.deepEqual(calls[2].body.chip, { message_id: 'srv-conf', chip_id: 'analyse_trade' });
  assert.equal(calls[2].body.message, undefined);
});

test('survivor: tapChip is ignored while a turn is running even on the newest answer', async () => {
  const { store, calls } = setup();
  store.setState({
    streaming: true,
    messages: [{ id: 'm1', role: 'assistant', kind: 'text', content: 'S', summary: 'S', serverId: 'srv-1', chips: [{ id: 'c1', label: 'Deeper analysis', kind: 'deeper' }] }],
  });
  await store.getState().tapChip('m1', 'c1');
  assert.equal(calls.length, 0);
  assert.equal(store.getState().messages.length, 1);
});

test('survivor: a blocks event replaces the list (a different later event leaves only the new blocks); chips too', async () => {
  const { store } = setup({}, [resp([
    ev('token', { seq: 1, text: 'S.', part: 'summary' }),
    ev('blocks', { seq: 2, blocks: [v3strip('b1')] }),
    ev('blocks', { seq: 3, blocks: [v3strip('b2'), v3strip('b3')] }),
    ev('chips', { seq: 4, chips: [{ id: 'c1', label: 'One', kind: 'next' }] }),
    ev('chips', { seq: 5, chips: [{ id: 'c2', label: 'Two', kind: 'next' }] }),
    ev('done', { seq: 6, message_id: 'srv-r' }),
  ])]);
  await store.getState().sendMessage('q');
  const a = store.getState().messages[1];
  assert.deepEqual(a.blocks!.map((b) => b.id), ['b2', 'b3']);
  assert.deepEqual(a.chips!.map((c) => c.id), ['c2']);
});

test('survivor: tokens, blocks and chips that arrive after done in the same stream are not applied', async () => {
  const s = v3stream();
  const after = [ev('token', { seq: 20, text: ' LATE', part: 'summary' }), ev('blocks', { seq: 21, blocks: [v3strip('late')] }), ev('chips', { seq: 22, chips: [{ id: 'late', label: 'Late', kind: 'next' }] })];
  const { store } = setup({}, [resp([s.join('') + after.join('')])]);
  await store.getState().sendMessage('q');
  const a = store.getState().messages[1];
  assert.ok(!a.summary!.includes('LATE'));
  assert.deepEqual(a.blocks!.map((b) => b.id), ['b1', 'b2']);
  assert.deepEqual(a.chips!.map((c) => c.id), ['c1', 'c2']);
});

test('Ask AI opens on the saved chat at once, then refreshes it quietly (UI pass 2026-12-22)', async () => {
  const userMsg = { id: 'u1', role: 'user', kind: 'text', content: 'Tell me about HAL', created_at: '2026-12-21T10:00:00Z' } as any;
  const saved = { consent: consentOk, threads: [{ id: 't1', title: 'HAL', last_active_at: '2026-12-21' }], thread: { id: 't1', title: 'HAL', messages: [userMsg], pending: null, next_before: null } } as any;
  let release: () => void = () => {};
  const gate = new Promise<void>((r) => { release = r; });
  const saves: any[] = [];
  const fresh = { ...saved.thread, messages: [userMsg, { id: 'a1', role: 'assistant', kind: 'text', content: 'HAL reads strong.', created_at: '2026-12-21T10:00:05Z' }] };
  const api: ChatApi = {
    listThreads: async () => saved.threads, getThread: async () => { await gate; return fresh; },
    deleteAllThreads: async () => {}, deleteThread: async () => {}, sendFeedback: async () => {},
    getConsent: async () => { await gate; return consentOk; }, putConsent: async () => consentOk,
  };
  const store = createChatV2Store({ api, stream: { fetch: (async () => { throw new Error('no'); }) as any }, snapshot: { load: async () => saved, save: (s) => saves.push(s) } });
  const p = store.getState().init();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(store.getState().loading, false, 'no spinner: the saved chat is showing');
  assert.equal(store.getState().threadId, 't1');
  assert.equal(store.getState().messages.length, 1);
  release();
  await p;
  assert.equal(store.getState().messages.length, 2, 'the fresh copy replaced the saved one');
  assert.equal(saves.length, 1, 'and was saved for next time');
});
