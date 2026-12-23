// Show-the-last-copy-then-refresh cache (owner 2026-12-22: "make it snappy and instant").
// Every screen asks for data by a key; the last copy comes back at once (memory first, then the phone's storage), and a
// fresh copy is fetched quietly in the background when the saved one is older than `maxAgeMs`. Scores and rankings
// change once a day (the evening batch), so a saved copy is nearly always right.
//
// Private data (portfolio, health, alerts) is stored under the signed-in user's id and every entry is wiped on sign out
// (`clearAllCache`), so a second account on the same phone never sees the first one's data.
import { useCallback, useEffect, useRef, useState } from 'react';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { limited } from './limit';
export { FetchTimeout } from './limit';

const PREFIX = '@finwerse/cache_v1/';
type Entry<T> = { at: number; data: T };

const memory = new Map<string, Entry<unknown>>();
const inFlight = new Map<string, Promise<unknown>>();

export function peekCache<T>(key: string): Entry<T> | null {
  return (memory.get(key) as Entry<T> | undefined) ?? null;
}

export async function readCache<T>(key: string): Promise<Entry<T> | null> {
  const m = peekCache<T>(key);
  if (m) return m;
  try {
    const raw = await AsyncStorage.getItem(PREFIX + key);
    if (!raw) return null;
    const e = JSON.parse(raw) as Entry<T>;
    if (!e || typeof e.at !== 'number') return null;
    memory.set(key, e);
    return e;
  } catch {
    return null;
  }
}

export function writeCache<T>(key: string, data: T): Entry<T> {
  const e = { at: Date.now(), data };
  memory.set(key, e);
  AsyncStorage.setItem(PREFIX + key, JSON.stringify(e)).catch(() => {});
  return e;
}

/**
 * The longest one shared fetch may take. Before this limit (owner report 2026-12-23) a fetch that never finished stayed
 * "in flight" for good: every later refresh of that screen joined it, so the spinner turned forever and no new request
 * was ever sent. Now it fails after this long, the screen shows its "couldn't refresh" state and the next refresh starts
 * a new request.
 */
export const FETCH_LIMIT_MS = 45_000;


/** One request per key at a time: a second screen asking for the same data shares the first request. */
export function fetchShared<T>(key: string, fetcher: () => Promise<T>): Promise<T> {
  const running = inFlight.get(key) as Promise<T> | undefined;
  if (running) return running;
  const p = limited(fetcher(), FETCH_LIMIT_MS)
    .then((data) => { writeCache(key, data); return data; })
    .finally(() => { inFlight.delete(key); });
  inFlight.set(key, p);
  return p;
}

/** Warm the cache without showing anything (e.g. the other two timeframes, or a stock the finger just touched). */
export function prefetch<T>(key: string, fetcher: () => Promise<T>, maxAgeMs: number): void {
  const m = peekCache<T>(key);
  if (m && Date.now() - m.at < maxAgeMs) return;
  fetchShared(key, fetcher).catch(() => {});
}

export async function clearAllCache(): Promise<void> {
  memory.clear();
  try {
    const keys = (await AsyncStorage.getAllKeys()).filter((k) => k.startsWith(PREFIX));
    if (keys.length) await AsyncStorage.multiRemove(keys);
  } catch {
    // nothing saved, or storage unavailable
  }
}

export interface Cached<T> {
  data: T | null;
  /** True only while there is nothing at all to show (first visit, nothing saved). */
  loading: boolean;
  /** True while a fresh copy is being fetched behind data that is already showing. */
  refreshing: boolean;
  error: unknown;
  /** When the copy on screen was fetched (ms), or null. */
  fetchedAt: number | null;
  refresh: () => Promise<void>;
}

/**
 * React hook: the saved copy at once, then a fresh one in the background when older than `maxAgeMs`.
 * `key` null = nothing to load yet. Memory hits render on the first frame, with no placeholder flash.
 */
export function useCached<T>(key: string | null, fetcher: () => Promise<T>, maxAgeMs: number): Cached<T> {
  const first = key ? peekCache<T>(key) : null;
  const [entry, setEntry] = useState<Entry<T> | null>(first);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [settled, setSettled] = useState<boolean>(!!first);
  const keyRef = useRef(key);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  const revalidate = useCallback(async (k: string) => {
    setRefreshing(true);
    try {
      const data = await fetchShared(k, () => fetcherRef.current());
      if (keyRef.current === k) { setEntry(peekCache<T>(k) ?? { at: Date.now(), data }); setError(null); }
    } catch (e) {
      if (keyRef.current === k) setError(e);
    } finally {
      if (keyRef.current === k) { setRefreshing(false); setSettled(true); }
    }
  }, []);

  useEffect(() => {
    keyRef.current = key;
    if (!key) return;
    let alive = true;
    const m = peekCache<T>(key);
    setEntry(m);
    setSettled(!!m);
    setError(null);
    (async () => {
      const saved = m ?? (await readCache<T>(key));
      if (!alive || keyRef.current !== key) return;
      if (saved) { setEntry(saved); setSettled(true); }
      if (!saved || Date.now() - saved.at >= maxAgeMs) await revalidate(key);
    })();
    return () => { alive = false; };
  }, [key, maxAgeMs, revalidate]);

  const refresh = useCallback(async () => { if (keyRef.current) await revalidate(keyRef.current); }, [revalidate]);

  return {
    data: entry?.data ?? null,
    loading: !!key && !entry && !settled,
    refreshing,
    error,
    fetchedAt: entry?.at ?? null,
    refresh,
  };
}

export const MINUTE = 60_000;

/** The signed-in user's id, for keys of private data (portfolio, health, alerts); null when signed out. */
export async function currentUserId(): Promise<string | null> {
  try {
    const { sessionQuick } = await import('@finwerse/shared');
    const session = await sessionQuick();
    return session?.user?.id ?? null;
  } catch {
    return null;
  }
}

/**
 * For zustand stores: show the saved copy for `key` at once (start(true)), fetch a fresh one, save it and apply it.
 * When the fetch fails, a saved copy stays on screen (fail(err, true) should not show an error then).
 * `key` null (e.g. signed out) = no caching, just the fetch.
 */
export async function loadWithCache<T>(
  key: string | null,
  fetcher: () => Promise<T>,
  apply: (data: T) => void,
  start: (hasSaved: boolean) => void,
  fail: (err: any, hasSaved: boolean) => void,
): Promise<void> {
  const saved = key ? await readCache<T>(key) : null;
  if (saved) apply(saved.data);
  start(!!saved);
  try {
    const data = key ? await fetchShared(key, fetcher) : await fetcher();
    apply(data);
  } catch (err) {
    fail(err, !!saved);
  }
}
