/**
 * On-device search index + score-map cache (spec/capabilities/stock-search.md rules 21-24).
 * - Index: GET /stocks/search-index, cached in AsyncStorage with ETag, revalidated when > 24 h old.
 * - Scores: every stock's overall score for a timeframe (direct Supabase, paginated; API fallback), cached, > 6 h = stale.
 * No network call is ever made per keystroke.
 */
import AsyncStorage from '@react-native-async-storage/async-storage';
import { getSupabase } from '@finwerse/shared';
import { apiClient } from '../api/client';
import type { Timeframe } from '../store';
import { buildIndex, type IndexItem, type PreparedIndex } from './matcher';
import { fetchAllPages, isValidItems } from './indexUtils';

export const INDEX_SCHEMA = 1;
export const INDEX_STALE_MS = 24 * 60 * 60 * 1000;
export const SCORES_STALE_MS = 6 * 60 * 60 * 1000;
export const FIRST_LOAD_TIMEOUT_MS = 15_000;
const BACKGROUND_TIMEOUT_MS = 30_000;
const PAGE_SIZE = 1000;

const INDEX_KEY = '@finwerse/search_index_v1';
const SCORES_KEY = '@finwerse/search_scores_';

export type ScoreMap = Record<string, number>; // symbols with no score are simply absent

interface IndexCache {
  schema: number;
  etag: string | null;
  fetchedAt: number;
  items: IndexItem[];
}

interface ScoresCache {
  fetchedAt: number;
  scores: ScoreMap;
}

export type IndexRefreshResult = 'updated' | 'not_modified' | 'failed';

// -- Company name for a symbol (design review 2026-12-23, H2) ------------------
let nameMap: Map<string, string> | null = null;

/** The company name of `symbol` from the saved search list (no network); null when the list is not saved yet or has no such stock. */
export async function cachedCompanyName(symbol: string): Promise<string | null> {
  const sym = (symbol || '').toUpperCase();
  if (!sym) return null;
  if (!nameMap) {
    try {
      const raw = await AsyncStorage.getItem(INDEX_KEY);
      const cache = raw ? (JSON.parse(raw) as IndexCache) : null;
      if (!cache || !isValidItems(cache.items)) return null;
      nameMap = new Map(cache.items.map((it) => [String(it[0]).toUpperCase(), String(it[1] ?? '')]));
    } catch {
      return null;
    }
  }
  const n = nameMap.get(sym);
  return n && n.trim() ? n : null;
}

/** The company name when the name list is already in memory (no wait), so a screen can show it on its first frame. */
export function peekCompanyName(symbol: string): string | null {
  const n = nameMap?.get((symbol || '').toUpperCase());
  return n && n.trim() ? n : null;
}

// -- Index ------------------------------------------------------------------

export interface LoadedIndex {
  index: PreparedIndex;
  fetchedAt: number;
  etag: string | null;
}

/** Cached index from storage, or null (missing, corrupt, or a different schema -> discarded). */
export async function loadCachedIndex(): Promise<LoadedIndex | null> {
  try {
    const raw = await AsyncStorage.getItem(INDEX_KEY);
    if (!raw) return null;
    const cache = JSON.parse(raw) as IndexCache;
    // An empty list is as useless as a malformed one: discard so the next launch re-downloads.
    if (cache.schema !== INDEX_SCHEMA || !isValidItems(cache.items) || cache.items.length === 0) {
      AsyncStorage.removeItem(INDEX_KEY).catch(() => {});
      return null;
    }
    return { index: buildIndex(cache.items), fetchedAt: cache.fetchedAt ?? 0, etag: cache.etag ?? null };
  } catch {
    return null;
  }
}

export function isIndexStale(fetchedAt: number, now: number = Date.now()): boolean {
  return now - fetchedAt > INDEX_STALE_MS;
}

/**
 * Download or conditionally revalidate the index. Never throws.
 * 304 only bumps fetchedAt; 200 replaces the cache and resolves with the new prepared index.
 */
export async function refreshIndex(
  current: { etag: string | null; fetchedAt: number } | null,
  timeoutMs: number = BACKGROUND_TIMEOUT_MS
): Promise<{ result: IndexRefreshResult; loaded?: LoadedIndex }> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await apiClient.get('/stocks/search-index', {
      headers: current?.etag ? { 'If-None-Match': current.etag } : undefined,
      validateStatus: (s) => s === 200 || s === 304,
      signal: controller.signal,
    });

    if (res.status === 304 && current) {
      const raw = await AsyncStorage.getItem(INDEX_KEY);
      if (raw) {
        const cache = JSON.parse(raw) as IndexCache;
        cache.fetchedAt = Date.now();
        await AsyncStorage.setItem(INDEX_KEY, JSON.stringify(cache));
        return { result: 'not_modified', loaded: undefined };
      }
      return { result: 'failed' };
    }

    const body = res.data as { schema?: number; items?: unknown };
    if (res.status !== 200 || body?.schema !== INDEX_SCHEMA || !isValidItems(body.items) || body.items.length === 0) {
      return { result: 'failed' };
    }
    const etag = (res.headers?.etag as string | undefined) ?? null;
    const fetchedAt = Date.now();
    const cache: IndexCache = { schema: INDEX_SCHEMA, etag, fetchedAt, items: body.items };
    AsyncStorage.setItem(INDEX_KEY, JSON.stringify(cache)).catch(() => {});
    return { result: 'updated', loaded: { index: buildIndex(body.items), fetchedAt, etag } };
  } catch (e) {
    console.warn('Search index refresh failed:', e);
    return { result: 'failed' };
  } finally {
    clearTimeout(timer);
  }
}

// -- Scores -----------------------------------------------------------------

export async function loadCachedScores(timeframe: Timeframe): Promise<{ scores: ScoreMap; fetchedAt: number } | null> {
  try {
    const raw = await AsyncStorage.getItem(`${SCORES_KEY}${timeframe}`);
    if (!raw) return null;
    const cache = JSON.parse(raw) as ScoresCache;
    if (!cache || typeof cache.scores !== 'object') return null;
    return { scores: cache.scores, fetchedAt: cache.fetchedAt ?? 0 };
  } catch {
    return null;
  }
}

export function areScoresStale(fetchedAt: number, now: number = Date.now()): boolean {
  return now - fetchedAt > SCORES_STALE_MS;
}

async function fetchScoresSupabase(timeframe: Timeframe): Promise<ScoreMap> {
  const supabase = getSupabase();
  const col = `overall_score_${timeframe}`;
  const out: ScoreMap = {};
  // Loop until an EMPTY page: Supabase max-rows may be below PAGE_SIZE, so a short page is not the end.
  const rows = await fetchAllPages<any>(async (from) => {
    const { data, error } = await supabase
      .from('stock_scores')
      .select(`stock_symbol, ${col}`)
      .order('stock_symbol', { ascending: true })
      .range(from, from + PAGE_SIZE - 1);
    if (error) throw error;
    return (data ?? []) as any[];
  }, undefined, (r) => String(r.stock_symbol));
  for (const r of rows) {
    const v = r[col];
    if (v !== null && v !== undefined && Number.isFinite(Number(v))) out[r.stock_symbol] = Number(v);
  }
  return out;
}

async function fetchScoresApi(timeframe: Timeframe): Promise<ScoreMap> {
  const res = await apiClient.get(`/stocks/top?score_type=overall&timeframe=${timeframe}&limit=5000`);
  const out: ScoreMap = {};
  if (Array.isArray(res.data)) {
    for (const r of res.data) {
      if (r?.symbol && r.score !== null && r.score !== undefined && Number.isFinite(Number(r.score))) {
        out[r.symbol] = Number(r.score);
      }
    }
  }
  return out;
}

/** Fetch all overall scores for a timeframe (Supabase first, API fallback), cache them. Resolves null on total failure. */
export async function refreshScores(timeframe: Timeframe): Promise<ScoreMap | null> {
  let scores: ScoreMap | null = null;
  try {
    const s = await fetchScoresSupabase(timeframe);
    if (Object.keys(s).length > 0) scores = s;
  } catch (e) {
    console.warn('Supabase score map fetch failed, falling back to API:', e);
  }
  if (!scores) {
    try {
      const s = await fetchScoresApi(timeframe);
      if (Object.keys(s).length > 0) scores = s;
    } catch (e) {
      console.warn('API score map fetch failed:', e);
    }
  }
  if (!scores) return null;
  const cache: ScoresCache = { fetchedAt: Date.now(), scores };
  AsyncStorage.setItem(`${SCORES_KEY}${timeframe}`, JSON.stringify(cache)).catch(() => {});
  return scores;
}
