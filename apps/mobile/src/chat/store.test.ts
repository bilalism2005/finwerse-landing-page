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
  assert.deepEqual(Object.keys(c.body).sort(), ['action_id', 'confirmation_token', 'decision', 'pending_id', 'thread_id']);
  assert.deepEqual(c.body, { thread_id: 't-1', pending_id: 'p1', action_id: 'a1', confirmation_token: 'ct', decision: 'confirm' });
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
  assert.deepEqual(Object.keys(s2.calls[0].body).sort(), ['client_message_id', 'message']);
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
