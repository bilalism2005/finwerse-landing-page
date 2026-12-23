import { createClient, SupabaseClient } from '@supabase/supabase-js';
import type { Session } from '@supabase/supabase-js';

let supabase: SupabaseClient | null = null;
// The last session the client reported (sign-in, token renewal, sign-out). Used when reading the session takes too long.
let lastSession: Session | null = null;

/** Every Supabase network call (database reads, sign-in renewal) is limited to this long (owner report 2026-12-23). */
export const SUPABASE_FETCH_TIMEOUT_MS = 15_000;
/** Reading the session (which waits for any sign-in renewal in progress) is limited to this long before a request. */
export const SESSION_WAIT_MS = 5_000;

/**
 * fetch with a time limit. Without one, a call that stalls on a weak mobile connection never ends; Supabase holds its
 * sign-in lock while renewing, so ONE stalled renewal made every screen wait forever (spinners that never stopped and no
 * request reaching the server). An abort makes the call fail instead, and the screens show their "couldn't refresh" state.
 */
export function fetchWithTimeout(ms: number = SUPABASE_FETCH_TIMEOUT_MS): typeof fetch {
  return (input: any, init?: any) => {
    const ctrl = new AbortController();
    const outer: AbortSignal | undefined = init?.signal;
    if (outer) {
      if (outer.aborted) ctrl.abort();
      else outer.addEventListener('abort', () => ctrl.abort());
    }
    const timer = setTimeout(() => ctrl.abort(), ms);
    return fetch(input, { ...(init ?? {}), signal: ctrl.signal }).finally(() => clearTimeout(timer));
  };
}

export function initSupabase(
  url: string,
  anonKey: string,
  options?: Parameters<typeof createClient>[2]
) {
  if (!supabase) {
    const opts: any = options ?? {};
    supabase = createClient(url, anonKey, {
      ...opts,
      global: { ...(opts.global ?? {}), fetch: opts.global?.fetch ?? fetchWithTimeout() },
    });
    supabase.auth.onAuthStateChange((_event, session) => {
      lastSession = session;
    });
  }
  return supabase;
}

export function getSupabase() {
  if (!supabase) throw new Error('Call initSupabase() before using getSupabase()');
  return supabase;
}

/** Resolve `p`, or `fallback` after `ms` (the slow call keeps running in the background). */
export function withTimeout<T>(p: Promise<T>, ms: number, fallback: T): Promise<T> {
  return new Promise<T>((resolve) => {
    const timer = setTimeout(() => resolve(fallback), ms);
    p.then(
      (v) => { clearTimeout(timer); resolve(v); },
      () => { clearTimeout(timer); resolve(fallback); },
    );
  });
}

/**
 * The current session for a request, never waiting more than SESSION_WAIT_MS: when reading it takes longer (a sign-in
 * renewal is slow), the last session the client reported is used instead, so the request still goes out.
 */
export async function sessionQuick(ms: number = SESSION_WAIT_MS): Promise<Session | null> {
  const read = getSupabase().auth.getSession().then(({ data }) => data.session);
  return withTimeout(read, ms, lastSession);
}
