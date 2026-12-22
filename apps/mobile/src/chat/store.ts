// Ask AI v2 store logic as a factory so it can be tested under Node with a fake API and a fake
// fetch. The app binds the real ones in src/store/chatV2Store.ts. History lives on the server:
// the app sends the new message plus the thread id, never the history.
import { create } from 'zustand';
import { runChatStream } from './streamClient.ts';
import type { StreamDeps, StreamOptions, StreamRequest } from './streamClient.ts';
import { failureFromAxios } from './errors.ts';
import type { ChatFailure } from './errors.ts';
import { uuidv4 } from './uuid.ts';
import type {
  ChatEvent, ChoicesPayload, ConfirmPayload, ConsentState, ThreadDetail, ThreadSummary,
} from './types.ts';
import { MAX_MESSAGE_CHARS, DELETE_BUSY, DELETE_FAILED } from './copy.ts';
import { normalizeBlocks, normalizeChips, parseAnswerPayload } from './blocks.ts';
import type { Block, Chip } from './types.ts';

export interface ChatApi {
  listThreads: () => Promise<ThreadSummary[]>;
  getThread: (id: string) => Promise<ThreadDetail>;
  deleteAllThreads: () => Promise<void>;
  deleteThread: (id: string) => Promise<void>;
  sendFeedback: (b: { message_id: string; rating: 'up' | 'down'; reason_code?: string; reason_text?: string }) => Promise<void>;
  getConsent: () => Promise<ConsentState>;
  putConsent: (b: { accept_notice_version?: string; improvement_consent?: boolean }) => Promise<ConsentState>;
}

/** The last chat as the server sent it, saved on the phone so Ask AI opens instantly (UI pass 2026-12-22). */
export interface ChatSnapshot { consent: ConsentState; threads: ThreadSummary[]; thread: ThreadDetail | null }
export interface ChatSnapshotStore { load: () => Promise<ChatSnapshot | null>; save: (s: ChatSnapshot) => void }

export interface StoreDeps { api: ChatApi; stream: StreamDeps; streamOpts?: StreamOptions; snapshot?: ChatSnapshotStore }

export interface UiMessage {
  id: string;
  role: 'user' | 'assistant';
  kind: 'text' | 'choices' | 'confirm';
  content: string;
  choices?: ChoicesPayload;
  confirm?: ConfirmPayload;
  serverId?: string;
  /** v3 answer parts (spec/ui.md "Ask AI answer experience v3"). Present only when the server sent them. */
  summary?: string;
  meaning?: string;
  /** History only: the stored prose parts; live streams carry advice/limits inside summary/meaning. */
  advice?: string;
  limits?: string;
  blocks?: Block[];
  chips?: Chip[];
  dataAsOf?: string | null;
  dataGaps?: string[] | null;
  feedback?: 'up' | 'down' | null;
  /** Cards: what the user picked ("Confirmed", "Cancelled", an option label) once answered. */
  resolved?: string | null;
  /** Cards: a neutral, non-actionable state ("Skipped", "Earlier question"). */
  note?: string | null;
  expired?: boolean;
  busy?: boolean;
  streaming?: boolean;
  stopped?: boolean;
  /** Created during this session (not loaded from history): a screen reader should be moved to it. */
  fresh?: boolean;
}

export interface ChatError { message: string; retryable: boolean; code: string }

interface PendingRun { request: StreamRequest; cardId?: string; closeConfirms?: boolean }

export interface ChatV2State {
  initialized: boolean;
  loading: boolean;
  initFailed: boolean;
  threads: ThreadSummary[];
  threadId: string | null;
  messages: UiMessage[];
  streaming: boolean;
  statusLine: string | null;
  error: ChatError | null;
  consent: ConsentState | null;
  consentLoaded: boolean;
  noticeRequired: boolean;
  unavailable: boolean;

  init: () => Promise<void>;
  reinit: () => Promise<void>;
  loadConsent: () => Promise<boolean>;
  loadThreads: () => Promise<void>;
  openThread: (id: string, opts?: { quiet?: boolean }) => Promise<void>;
  newChat: () => void;
  sendMessage: (text: string) => Promise<void>;
  tapChip: (messageId: string, chipId: string) => Promise<void>;
  chooseOption: (cardId: string, optionId: string, label: string) => Promise<void>;
  answerFreeText: (cardId: string, text: string) => Promise<void>;
  decide: (cardId: string, decision: 'confirm' | 'cancel') => Promise<void>;
  retry: () => Promise<void>;
  stop: () => void;
  dismissError: () => void;
  rate: (messageId: string, rating: 'up' | 'down', reasonCode?: string, reasonText?: string) => Promise<boolean>;
  acceptNotice: (improve: boolean) => Promise<boolean>;
  setImprovement: (on: boolean) => Promise<boolean>;
  deleteAll: () => Promise<{ ok: boolean; message?: string }>;
  deleteCurrent: () => Promise<{ ok: boolean; message?: string }>;
}

const toError = (f: ChatFailure): ChatError => ({ message: f.message, retryable: f.retryable, code: f.code });
export const NOTE_SKIPPED = 'Skipped';
export const NOTE_EARLIER_QUESTION = 'Earlier question';
export const NOTE_EARLIER_REQUEST = 'Earlier request';
export const NOTE_ANSWERED_BY_REPLY = 'Answered by your reply';

/** History -> UI messages. Only a card the server still reports as pending is actionable. */
export function mapServerMessages(d: ThreadDetail): UiMessage[] {
  const sorted = [...d.messages].sort((a, b) => String(a.created_at ?? '').localeCompare(String(b.created_at ?? '')));
  return sorted.map((m) => {
    const base: UiMessage = {
      id: m.id, serverId: m.id, role: m.role, kind: m.kind, content: m.content ?? '', feedback: m.feedback ?? null,
    };
    if ((m.kind === 'choices' || m.kind === 'confirm') && m.payload) {
      const p = m.payload;
      const open = !!d.pending && d.pending.pending_id === p.pending_id;
      const serverExpired = p.expired === true || p.state === 'expired';
      const serverResolved = typeof p.resolved === 'string' && p.resolved ? p.resolved : null;
      const state: Partial<UiMessage> = open
        ? {}
        : serverResolved ? { resolved: serverResolved }
        : serverExpired ? { expired: true }
        : { note: m.kind === 'choices' ? NOTE_EARLIER_QUESTION : NOTE_EARLIER_REQUEST };
      return m.kind === 'choices'
        ? { ...base, ...state, choices: p, content: p.prompt ?? base.content }
        : { ...base, ...state, confirm: p, content: p.summary ?? base.content };
    }
    if (m.role === 'assistant' && m.kind === 'text') {
      const a = parseAnswerPayload(m.payload);
      if (a) {
        return {
          ...base, summary: a.summary, advice: a.advice, meaning: a.meaning, limits: a.limits,
          blocks: a.blocks, chips: a.chips, dataAsOf: a.dataAsOf,
        };
      }
    }
    return base;
  });
}

/** The newest assistant message of the thread: the only one whose chips can be tapped. */
export function latestAssistantId(messages: UiMessage[]): string | null {
  for (let i = messages.length - 1; i >= 0; i--) if (messages[i].role === 'assistant') return messages[i].id;
  return null;
}

const hasBody = (m: UiMessage) => m.content !== '' || !!(m.blocks && m.blocks.length) || !!m.summary || !!m.meaning;

export function createChatV2Store(deps: StoreDeps) {
  let controller: AbortController | null = null;
  let pendingRun: PendingRun | null = null;
  let counter = 0;
  let runSeq = 0; // bumped for every run and every reset: a stale run must not touch the new state
  const localId = () => `m${Date.now().toString(36)}${(counter++).toString(36)}`;
  const { api } = deps;

  return create<ChatV2State>((set, get) => {
    const patch = (id: string, change: Partial<UiMessage>) =>
      set((s) => ({ messages: s.messages.map((m) => (m.id === id ? { ...m, ...change } : m)) }));

    const upsert = (id: string, change: (m: UiMessage) => Partial<UiMessage>) =>
      set((s) => (s.messages.some((m) => m.id === id)
        ? { messages: s.messages.map((m) => (m.id === id ? { ...m, ...change(m) } : m)) }
        : { messages: [...s.messages, { id, role: 'assistant', kind: 'text', content: '', streaming: true, fresh: true, ...change({ id, role: 'assistant', kind: 'text', content: '' }) }] }));

    const isOpen = (m: UiMessage) => (m.kind === 'choices' || m.kind === 'confirm') && !m.resolved && !m.note && !m.expired;

    const dismissOpenCards = (keepConfirm: boolean) =>
      set((s) => ({
        messages: s.messages.map((m) =>
          isOpen(m) && !(keepConfirm && m.kind === 'confirm') ? { ...m, note: NOTE_SKIPPED } : m),
      }));

    async function run(request: StreamRequest, cardId?: string, closeConfirms = false) {
      pendingRun = { request, cardId, closeConfirms };
      controller?.abort();
      const ctl = new AbortController();
      controller = ctl;
      const assistantId = localId();
      const mySeq = ++runSeq;
      const isCurrent = () => mySeq === runSeq;
      let cardShown = false;
      let finished = false; // a late event after `done` must change nothing
      // No empty assistant bubble before the first token: "Thinking..." is drawn by the screen.
      set({ streaming: true, error: null, statusLine: null });

      const onEvent = (e: ChatEvent) => {
        if (!isCurrent()) return;
        switch (e.type) {
          case 'tool_status':
            if (e.state !== 'failed') set({ statusLine: e.label });
            break;
          case 'token': {
            if (finished || typeof e.text !== 'string') break;
            const text = e.text;
            upsert(assistantId, (m) => {
              // An untagged token inside an answer that already has parts continues the current part.
              const part = e.part === 'summary' || e.part === 'meaning' ? e.part
                : m.meaning !== undefined ? 'meaning' : m.summary !== undefined ? 'summary' : null;
              return {
                content: m.content + text,
                ...(part === 'summary' ? { summary: (m.summary ?? '') + text } : {}),
                ...(part === 'meaning' ? { meaning: (m.meaning ?? '') + text } : {}),
              };
            });
            break;
          }
          case 'blocks':
            // Replaces (never appends) so a repeated event is harmless; bad blocks are dropped here.
            if (!finished) upsert(assistantId, () => ({ blocks: normalizeBlocks(e.blocks) }));
            break;
          case 'chips':
            if (!finished) upsert(assistantId, () => ({ chips: normalizeChips(e.chips) }));
            break;
          case 'choices':
          case 'confirm': {
            cardShown = true;
            const card: UiMessage = e.type === 'choices'
              ? { id: localId(), role: 'assistant', kind: 'choices', content: e.prompt, choices: e, fresh: true }
              : { id: localId(), role: 'assistant', kind: 'confirm', content: e.summary, confirm: e, fresh: true };
            // A card awaiting an answer ends the visible "thinking" state; the stream may close later.
            set((s) => {
              const dup = s.messages.findIndex((m) => m.kind === card.kind && isOpen(m) && !m.busy && m.content === card.content);
              const base = s.messages
                .map((m) => (m.id === assistantId ? { ...m, streaming: false } : m))
                .filter((m) => !(m.id === assistantId && !hasBody(m)));
              const di = dup < 0 ? -1 : base.findIndex((m) => m.id === s.messages[dup].id);
              const messages = di >= 0 ? base.map((m, i) => (i === di ? { ...card, id: m.id } : m)) : [...base, card];
              return { messages, streaming: false, statusLine: null };
            });
            break;
          }
          case 'done':
            finished = true;
            patch(assistantId, {
              serverId: e.message_id, dataAsOf: e.data_as_of ?? null, dataGaps: e.data_gaps ?? null, streaming: false,
            });
            if (e.thread_id) set({ threadId: e.thread_id });
            break;
          default:
            break;
        }
      };

      const outcome = await runChatStream(
        request,
        {
          onEvent,
          onThreadId: (id) => set({ threadId: id }),
          onReset: () => {
            if (isCurrent()) {
              patch(assistantId, { content: '', summary: undefined, meaning: undefined, blocks: undefined, chips: undefined });
              set({ statusLine: null });
            }
          },
        },
        ctl.signal,
        deps.stream,
        deps.streamOpts,
      );
      if (controller === ctl) controller = null;

      const finish = (stopped = false) =>
        set((s) => ({
          ...(isCurrent() ? { streaming: false, statusLine: null } : {}),
          messages: s.messages
            .map((m) => (m.id === assistantId ? { ...m, streaming: false, stopped: stopped || undefined } : m))
            .filter((m) => !(m.id === assistantId && !hasBody(m) && !stopped)),
        }));

      if (outcome.status === 'done') {
        if (isCurrent()) pendingRun = null;
        if (cardId) patch(cardId, { busy: false });
        // A typed "yes"/"confirm" is answered by the server; only now is the card closed locally.
        if (closeConfirms) {
          set((s) => ({
            messages: s.messages.map((m) => (m.kind === 'confirm' && isOpen(m) ? { ...m, note: NOTE_ANSWERED_BY_REPLY } : m)),
          }));
        }
        finish();
        void get().loadThreads();
        return;
      }
      if (outcome.status === 'aborted') {
        if (cardId) patch(cardId, { busy: false });
        finish(true);
        return;
      }
      const f = outcome.failure;
      if (!isCurrent() || (cardShown && f.code !== 'notice_required')) {
        // Stale run, or the stream broke after the card was already shown: the card is the answer.
        if (cardId) patch(cardId, { busy: false });
        finish();
        if (cardShown && isCurrent()) pendingRun = null;
        return;
      }
      if (cardId) patch(cardId, { busy: false, ...(f.code === 'pending_expired' ? { expired: true } : {}) });
      finish();
      if (f.code === 'notice_required') {
        set({ noticeRequired: true, error: null });
        if (f.noticeVersion) {
          set((s) => ({ consent: s.consent ? { ...s.consent, current_notice_version: f.noticeVersion! } : s.consent }));
        }
        return; // pendingRun is kept: it is replayed after the notice is accepted
      }
      if (f.code === 'thread_not_found') set({ threadId: null });
      if (f.code === 'not_configured' || f.code === 'unavailable') set({ unavailable: true });
      if (f.code === 'pending_expired' || f.code === 'thread_not_found') pendingRun = null;
      set({ error: toError(f) });
    }

    return {
      initialized: false, loading: false, initFailed: false, threads: [], threadId: null, messages: [],
      streaming: false, statusLine: null, error: null, consent: null, consentLoaded: false,
      noticeRequired: false, unavailable: false,

      init: async () => {
        if (get().initialized) return;
        set({ initialized: true, loading: true, initFailed: false });
        // The last saved chat shows at once (only when its privacy notice is still the current one); the network
        // calls below then refresh it quietly, without a loading spinner over the saved messages.
        let shownSaved = false;
        try {
          const snap = deps.snapshot ? await deps.snapshot.load() : null;
          if (snap && snap.consent.notice_version_accepted === snap.consent.current_notice_version
              && get().messages.length === 0 && !get().threadId) {
            set({
              consent: snap.consent, consentLoaded: true, noticeRequired: false, threads: snap.threads,
              threadId: snap.thread?.id ?? null, messages: snap.thread ? mapServerMessages(snap.thread) : [], loading: false,
            });
            shownSaved = true;
          }
        } catch {
          // nothing saved, or unreadable: load normally
        }
        try {
          const consent = await api.getConsent();
          set({
            consent, consentLoaded: true,
            noticeRequired: consent.notice_version_accepted !== consent.current_notice_version,
          });
        } catch (err) {
          // Not initialised: the next init() / reinit() runs again.
          const f = failureFromAxios(err);
          const off = f.code === 'unavailable' || f.code === 'not_configured';
          if (shownSaved) { set({ loading: false }); return; }   // offline: keep the saved chat on screen
          set({ initialized: false, loading: false, unavailable: off, initFailed: !off, error: off ? null : toError(f) });
          return;
        }
        await get().loadThreads();
        const first = get().threads[0];
        if (shownSaved) {
          // refresh the chat that is showing (or the newest one) without a spinner
          const id = get().threadId ?? first?.id;
          if (id && !get().streaming) await get().openThread(id, { quiet: true });
        } else if (first && get().messages.length === 0 && !get().streaming && !get().threadId) {
          await get().openThread(first.id);
        }
        set({ loading: false });
      },

      reinit: async () => {
        set({ initialized: false, initFailed: false, unavailable: false, error: null });
        await get().init();
      },

      loadConsent: async () => {
        try {
          set({ consent: await api.getConsent() });
          return true;
        } catch {
          return false;
        }
      },

      loadThreads: async () => {
        try {
          set({ threads: await api.listThreads() });
        } catch {
          // The list is a convenience; a failure here must not break the chat.
        }
      },

      openThread: async (id, opts) => {
        const quiet = !!opts?.quiet;
        if (!quiet) { controller?.abort(); runSeq++; }
        const seq = runSeq;
        if (!quiet) set({ loading: true, error: null });
        try {
          const d = await api.getThread(id);
          // a quiet refresh never replaces a chat the user has since changed (sent a message, switched chats)
          if (quiet && (seq !== runSeq || get().streaming || (get().threadId && get().threadId !== d.id))) return;
          set({ threadId: d.id, messages: mapServerMessages(d), streaming: false, statusLine: null });
          const c = get().consent;
          if (c && deps.snapshot) deps.snapshot.save({ consent: c, threads: get().threads, thread: d });
        } catch (err) {
          if (!quiet) set({ error: toError(failureFromAxios(err, { hasThread: true })) });
        } finally {
          if (!quiet) set({ loading: false });
        }
      },

      newChat: () => {
        controller?.abort();
        runSeq++;
        pendingRun = null;
        set({ threadId: null, messages: [], streaming: false, statusLine: null, error: null });
      },

      sendMessage: async (text) => {
        const message = text.trim();
        if (!message || get().streaming) return;
        if (message.length > MAX_MESSAGE_CHARS) return;
        const lower = message.toLowerCase();
        const typedYes = lower === 'yes' || lower === 'confirm';
        // A typed yes/confirm leaves an open confirm card alone until the server answers.
        dismissOpenCards(typedYes);
        set((s) => ({ messages: [...s.messages, { id: localId(), role: 'user', kind: 'text', content: message }] }));
        const body: Record<string, unknown> = { message, client_message_id: uuidv4(), blocks_v: 1 };
        if (get().threadId) body.thread_id = get().threadId;
        await run({ path: '/chat/stream', body }, undefined, typedYes);
      },

      tapChip: async (messageId, chipId) => {
        const st = get();
        if (st.streaming) return; // chips are disabled while a turn runs
        const msg = st.messages.find((m) => m.id === messageId);
        const chip = msg?.chips?.find((c) => c.id === chipId);
        // Only the newest answer's chips work, and only once the server has stored the message.
        if (!msg || !chip || !msg.serverId || latestAssistantId(st.messages) !== msg.id) return;
        dismissOpenCards(false);
        set((s) => ({ messages: [...s.messages, { id: localId(), role: 'user', kind: 'text', content: chip.label }] }));
        // The id is sent, never text: the server runs the stored intent and records the label itself.
        const body: Record<string, unknown> = {
          client_message_id: uuidv4(), blocks_v: 1, chip: { message_id: msg.serverId, chip_id: chip.id },
        };
        if (st.threadId) body.thread_id = st.threadId;
        await run({ path: '/chat/stream', body });
      },

      chooseOption: async (cardId, optionId, label) => {
        const card = get().messages.find((m) => m.id === cardId);
        if (!card?.choices || get().streaming || card.busy || card.resolved || card.note) return;
        patch(cardId, { busy: true, resolved: label });
        const body: Record<string, unknown> = {
          thread_id: get().threadId, client_message_id: uuidv4(), blocks_v: 1,
          resume: { pending_id: card.choices.pending_id, option_id: optionId },
        };
        await run({ path: '/chat/stream', body }, cardId);
        if (get().error) patch(cardId, { resolved: null });
      },

      answerFreeText: async (cardId, text) => {
        const card = get().messages.find((m) => m.id === cardId);
        const t = text.trim();
        if (!card?.choices || !t || get().streaming || card.busy || card.resolved || card.note) return;
        patch(cardId, { busy: true, resolved: t });
        const body: Record<string, unknown> = {
          thread_id: get().threadId, client_message_id: uuidv4(), blocks_v: 1,
          resume: { pending_id: card.choices.pending_id, text: t.slice(0, MAX_MESSAGE_CHARS) },
        };
        await run({ path: '/chat/stream', body }, cardId);
        if (get().error) patch(cardId, { resolved: null });
      },

      decide: async (cardId, decision) => {
        const card = get().messages.find((m) => m.id === cardId);
        if (!card?.confirm || get().streaming || card.busy || card.resolved || card.note) return;
        patch(cardId, { busy: true, resolved: decision === 'confirm' ? 'Confirmed' : 'Cancelled' });
        const c = card.confirm;
        // Exactly the spec/api.md body; the endpoint records "tapped" itself.
        const body: Record<string, unknown> = {
          thread_id: get().threadId, pending_id: c.pending_id, action_id: c.action_id,
          confirmation_token: c.confirmation_token, decision, blocks_v: 1,
        };
        await run({ path: '/chat/confirm', body }, cardId);
        if (get().error) patch(cardId, { resolved: null });
      },

      retry: async () => {
        if (!pendingRun || get().streaming) return;
        const { request, cardId, closeConfirms } = pendingRun;
        if (cardId) patch(cardId, { busy: true });
        await run(request, cardId, closeConfirms); // same client_message_id: the server replays
      },

      stop: () => controller?.abort(),
      dismissError: () => set({ error: null }),

      rate: async (messageId, rating, reasonCode, reasonText) => {
        const prev = get().messages.find((m) => m.serverId === messageId)?.feedback ?? null;
        set((s) => ({ messages: s.messages.map((m) => (m.serverId === messageId ? { ...m, feedback: rating } : m)) }));
        try {
          await api.sendFeedback({
            message_id: messageId, rating,
            ...(reasonCode ? { reason_code: reasonCode } : {}),
            ...(reasonText ? { reason_text: reasonText.slice(0, 500) } : {}),
          });
          return true;
        } catch {
          set((s) => ({ messages: s.messages.map((m) => (m.serverId === messageId ? { ...m, feedback: prev } : m)) }));
          return false;
        }
      },

      acceptNotice: async (improve) => {
        try {
          // The notice version always comes from the API; fetch it if we do not have it yet.
          let version = get().consent?.current_notice_version;
          if (!version) version = (await api.getConsent()).current_notice_version;
          const updated = await api.putConsent({ accept_notice_version: version, improvement_consent: improve });
          set({ consent: updated, consentLoaded: true, noticeRequired: false, error: null });
          if (pendingRun && !get().streaming) {
            const { request, cardId, closeConfirms } = pendingRun;
            void run(request, cardId, closeConfirms);
          }
          return true;
        } catch (err) {
          set({ error: toError(failureFromAxios(err)) });
          return false;
        }
      },

      setImprovement: async (on) => {
        try {
          set({ consent: await api.putConsent({ improvement_consent: on }) });
          return true;
        } catch (err) {
          set({ error: toError(failureFromAxios(err)) });
          return false;
        }
      },

      deleteAll: async () => {
        try {
          await api.deleteAllThreads();
          get().newChat();
          set({ threads: [] });
          return { ok: true };
        } catch (err) {
          return { ok: false, message: failureFromAxios(err).code === 'thread_busy' ? DELETE_BUSY : DELETE_FAILED };
        }
      },

      deleteCurrent: async () => {
        const id = get().threadId;
        if (!id) return { ok: true };
        try {
          await api.deleteThread(id);
        } catch (err) {
          // 404 means it is already gone, which is what the user wanted.
          const f = failureFromAxios(err, { hasThread: true });
          if (f.code !== 'thread_not_found') {
            return { ok: false, message: f.code === 'thread_busy' ? DELETE_BUSY : DELETE_FAILED };
          }
        }
        get().newChat();
        await get().loadThreads();
        return { ok: true };
      },
    };
  });
}
