// Streaming client for POST /chat/stream and POST /chat/confirm (server-sent events).
//
// Expo SDK 57: React Native's built-in fetch does not stream a response body, but `expo/fetch`
// does (response.body is a ReadableStream). The real binding lives in defaultFetch.ts so this file
// stays free of native imports and can be tested under plain Node with a fake fetch.
import { SseParser, toChatEvent } from './sse.ts';
import { NETWORK_FAILURE, failureFromHttp, failureFromErrorEvent } from './errors.ts';
import type { ChatFailure } from './errors.ts';
import type { ChatEvent } from './types.ts';

export type FetchLike = (url: string, init: any) => Promise<any>;

export interface StreamDeps {
  fetchImpl: FetchLike;
  getToken: () => Promise<string | null>;
  baseUrl: string;
  sleep?: (ms: number) => Promise<void>;
}

export interface StreamRequest {
  path: '/chat/stream' | '/chat/confirm';
  body: Record<string, unknown>;
}

export interface StreamHandlers {
  onEvent: (e: ChatEvent) => void;
  onThreadId?: (id: string) => void;
  /** Called before a reconnect: the server replays the stored answer from the start. */
  onReset?: () => void;
}

export type StreamOutcome =
  | { status: 'done' }
  | { status: 'error'; failure: ChatFailure } // terminal `error` event
  | { status: 'failed'; failure: ChatFailure } // HTTP error before the stream, or the link dropped for good
  | { status: 'aborted' };

export interface StreamOptions {
  maxReconnects?: number;
  backoffMs?: number[];
  idleTimeoutMs?: number;
}

const defaultSleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

async function readJson(resp: any): Promise<unknown> {
  try {
    return await resp.json();
  } catch {
    return null;
  }
}

export async function runChatStream(
  req: StreamRequest,
  handlers: StreamHandlers,
  signal: AbortSignal,
  deps: StreamDeps,
  opts: StreamOptions = {},
): Promise<StreamOutcome> {
  const maxReconnects = opts.maxReconnects ?? 2;
  const backoff = opts.backoffMs ?? [600, 1800];
  const idleMs = opts.idleTimeoutMs ?? 45000; // server keepalive is about every 15 s
  const sleep = deps.sleep ?? defaultSleep;
  const hasThread = typeof req.body.thread_id === 'string';

  for (let attempt = 0; ; attempt++) {
    if (signal.aborted) return { status: 'aborted' };
    if (attempt > 0) {
      handlers.onReset?.();
      await sleep(backoff[Math.min(attempt - 1, backoff.length - 1)]);
      if (signal.aborted) return { status: 'aborted' };
    }

    // One controller per attempt so the idle watchdog can cut a stalled link without ending the run.
    const attemptCtl = new AbortController();
    const onOuterAbort = () => attemptCtl.abort();
    signal.addEventListener('abort', onOuterAbort);
    let idleTimer: ReturnType<typeof setTimeout> | undefined;
    const bump = () => {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => { attemptCtl.abort(); }, idleMs);
    };
    const cleanup = () => {
      if (idleTimer) clearTimeout(idleTimer);
      signal.removeEventListener('abort', onOuterAbort);
    };

    try {
      const token = await deps.getToken();
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      };
      if (token) headers.Authorization = `Bearer ${token}`;

      bump();
      const resp = await deps.fetchImpl(`${deps.baseUrl}${req.path}`, {
        method: 'POST',
        headers,
        body: JSON.stringify(req.body),
        signal: attemptCtl.signal,
      });

      if (!resp.ok) {
        const body = await readJson(resp);
        const retryAfter = resp.headers?.get?.('Retry-After') ?? null;
        return { status: 'failed', failure: failureFromHttp(resp.status, body, retryAfter, { hasThread }) };
      }

      const threadId = resp.headers?.get?.('X-Thread-Id');
      if (threadId) handlers.onThreadId?.(threadId);

      if (!resp.body || typeof resp.body.getReader !== 'function') {
        return { status: 'failed', failure: NETWORK_FAILURE };
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      const parser = new SseParser();
      let lastSeq = -1;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        bump();
        const text = typeof value === 'string' ? value : decoder.decode(value, { stream: true });
        for (const raw of parser.feed(text)) {
          const ev = toChatEvent(raw);
          if (!ev) continue;
          if (typeof ev.seq === 'number') {
            if (ev.seq <= lastSeq) continue; // already seen in this attempt
            lastSeq = ev.seq;
          }
          if (ev.type === 'done') {
            if (ev.thread_id) handlers.onThreadId?.(ev.thread_id);
            handlers.onEvent(ev);
            return { status: 'done' };
          }
          if (ev.type === 'error') {
            handlers.onEvent(ev);
            return { status: 'error', failure: failureFromErrorEvent(ev) };
          }
          handlers.onEvent(ev);
        }
      }
      // The stream closed without a terminal event: treat as a dropped connection and replay.
      if (attempt >= maxReconnects) return { status: 'failed', failure: NETWORK_FAILURE };
    } catch {
      if (signal.aborted) return { status: 'aborted' };
      // Dropped or stalled link: replay with the same client_message_id (nothing runs twice).
      if (attempt >= maxReconnects) return { status: 'failed', failure: NETWORK_FAILURE };
    } finally {
      cleanup();
    }
  }
}
