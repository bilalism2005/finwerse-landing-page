/**
 * Home-screen search state: local matching against the cached index, per-timeframe score map,
 * and the legacy network fallback (spec/capabilities/stock-search.md rules 21-24).
 */
import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { AppState } from 'react-native';
import type { Timeframe } from '../store';
import { searchStocks } from '../api/stockService';
import { search, type Match, type PreparedIndex } from './matcher';
import {
  FIRST_LOAD_TIMEOUT_MS,
  areScoresStale,
  isIndexStale,
  loadCachedIndex,
  loadCachedScores,
  refreshIndex,
  refreshScores,
  type ScoreMap,
} from './searchIndexService';

/** 'loading' = no cache yet and the first download is in flight (the only spinner case). */
export type IndexState = 'loading' | 'ready' | 'unavailable';

export interface SearchRow {
  symbol: string;
  name: string | null;
  alias?: string;
  /** Overall score for the selected timeframe; undefined = no score known (row shows none). */
  score?: number;
}

export interface StockSearchState {
  query: string; // trimmed raw query
  isActive: boolean;
  indexState: IndexState;
  rows: SearchRow[];
  /** Legacy fallback request in flight -- previous rows stay on screen while true. */
  legacyPending: boolean;
  /** Legacy request FAILED (network/server) -- distinct from a successful empty result. */
  legacyFailed: boolean;
  /** The last settled (non-stale) result set was empty -- lets the UI hold the no-results copy while typing continues. */
  lastSettledEmpty: boolean;
  /** The query the currently-shown rows were matched against (lags `query` while stale). */
  matchedQuery: string;
  /** Matcher input lags the field (useDeferredValue not yet caught up): never show "no results" while true. */
  isStale: boolean;
  refreshScoresNow: () => void;
}

type LegacyRow = { symbol: string; overall_score: number | null };

export function useStockSearch(rawQuery: string, timeframe: Timeframe): StockSearchState {
  // Guard for typing responsiveness: the matcher input lags the field, previous results stay visible.
  const deferredQuery = useDeferredValue(rawQuery);
  const trimmed = rawQuery.trim();
  const deferredTrimmed = deferredQuery.trim();

  const [index, setIndex] = useState<PreparedIndex | null>(null);
  const [rawIndexState, setIndexState] = useState<IndexState>('loading');
  // A 'ready' index with no entries is unusable: treat as unavailable (legacy search + the "couldn't load" message).
  const indexState: IndexState =
    rawIndexState === 'ready' && index && index.items.length === 0 ? 'unavailable' : rawIndexState;
  const indexMeta = useRef<{ etag: string | null; fetchedAt: number } | null>(null);
  const inFlight = useRef(false);

  const [scoresByTf, setScoresByTf] = useState<Partial<Record<Timeframe, ScoreMap>>>({});
  const [legacy, setLegacy] = useState<LegacyRow[]>([]);
  // Key of the last legacy request that settled, and whether it failed. Pending is derived from the
  // key (not a flag set in an effect) so there is no render where a new query looks settled.
  const [legacySettled, setLegacySettled] = useState<{ key: string; failed: boolean } | null>(null);

  // -- index lifecycle ------------------------------------------------------
  const syncIndex = useCallback(async (hasCache: boolean) => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      const r = await refreshIndex(indexMeta.current, hasCache ? undefined : FIRST_LOAD_TIMEOUT_MS);
      if (r.result === 'updated' && r.loaded) {
        indexMeta.current = { etag: r.loaded.etag, fetchedAt: r.loaded.fetchedAt };
        setIndex(r.loaded.index);
        setIndexState('ready');
      } else if (r.result === 'not_modified') {
        if (indexMeta.current) indexMeta.current = { ...indexMeta.current, fetchedAt: Date.now() };
      } else if (!hasCache) {
        setIndexState('unavailable');
      }
    } finally {
      inFlight.current = false;
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const cached = await loadCachedIndex();
      if (cancelled) return;
      if (cached) {
        indexMeta.current = { etag: cached.etag, fetchedAt: cached.fetchedAt };
        setIndex(cached.index);
        setIndexState('ready');
        if (isIndexStale(cached.fetchedAt)) syncIndex(true); // background, never blocks
      } else {
        syncIndex(false);
      }
    })();

    // Retry once per app foreground: a failed first download, or a stale cache.
    const sub = AppState.addEventListener('change', (s) => {
      if (s !== 'active') return;
      const meta = indexMeta.current;
      if (!meta) syncIndex(false);
      else if (isIndexStale(meta.fetchedAt)) syncIndex(true);
    });
    return () => {
      cancelled = true;
      sub.remove();
    };
  }, [syncIndex]);

  // -- scores per timeframe --------------------------------------------------
  const loadScores = useCallback(async (tf: Timeframe, force: boolean) => {
    const cached = await loadCachedScores(tf);
    if (cached) setScoresByTf((prev) => (prev[tf] ? prev : { ...prev, [tf]: cached.scores }));
    if (!force && cached && !areScoresStale(cached.fetchedAt)) return;
    const fresh = await refreshScores(tf);
    if (fresh) setScoresByTf((prev) => ({ ...prev, [tf]: fresh }));
  }, []);

  useEffect(() => {
    loadScores(timeframe, false);
  }, [timeframe, loadScores]);

  const refreshScoresNow = useCallback(() => {
    loadScores(timeframe, true);
  }, [loadScores, timeframe]);

  // -- local matching (synchronous; no debounce, no network) -------------------
  const matches: Match[] = useMemo(
    () => (index && indexState === 'ready' ? search(index, deferredTrimmed) : []),
    [index, indexState, deferredTrimmed]
  );

  // -- legacy fallback (only when the index is unavailable) ---------------------
  const legacyActive = indexState === 'unavailable' && deferredTrimmed.length >= 2;
  const legacyKey = `${deferredTrimmed}|${timeframe}`;
  useEffect(() => {
    if (!legacyActive) return;
    let cancelled = false;
    const key = legacyKey;
    // Debounce applies to this network path only; previous results stay on screen meanwhile.
    const timer = setTimeout(() => {
      searchStocks(deferredTrimmed, timeframe)
        .then((r) => {
          if (!cancelled) {
            setLegacy(r);
            setLegacySettled({ key, failed: false });
          }
        })
        .catch(() => {
          if (!cancelled) {
            setLegacy([]);
            setLegacySettled({ key, failed: true });
          }
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [legacyActive, legacyKey, deferredTrimmed, timeframe]);

  const isStale = trimmed !== deferredTrimmed;
  const legacyPending = legacyActive && legacySettled?.key !== legacyKey;
  const legacyFailed = legacyActive && legacySettled?.key === legacyKey && legacySettled.failed;

  // -- rows (re-scored in place on timeframe change; matching is not re-run) ----
  const scoreMap = scoresByTf[timeframe];
  const rows: SearchRow[] = useMemo(() => {
    if (indexState === 'unavailable') {
      return deferredTrimmed.length >= 2
        ? legacy.map((r) => ({ symbol: r.symbol, name: null, score: r.overall_score !== null && Number.isFinite(r.overall_score) ? r.overall_score : undefined }))
        : [];
    }
    return matches.map((m) => ({
      symbol: m.symbol,
      name: m.name,
      alias: m.matchedVia === 'alias' ? m.alias : undefined,
      score: scoreMap?.[m.symbol],
    }));
  }, [indexState, deferredTrimmed, legacy, matches, scoreMap]);

  // Remember whether the last SETTLED result set was empty (render-time ref: derived, no extra render).
  const settledEmptyRef = useRef(false);
  if (trimmed.length === 0) settledEmptyRef.current = false;
  else if (!isStale && !legacyPending && indexState !== 'loading') settledEmptyRef.current = rows.length === 0 && !legacyFailed;

  return {
    query: trimmed,
    isActive: trimmed.length > 0,
    indexState,
    rows,
    legacyPending,
    legacyFailed,
    lastSettledEmpty: settledEmptyRef.current,
    matchedQuery: deferredTrimmed,
    isStale,
    refreshScoresNow,
  };
}
