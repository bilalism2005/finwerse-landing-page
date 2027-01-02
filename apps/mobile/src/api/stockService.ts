import AsyncStorage from '@react-native-async-storage/async-storage';
import { getSupabase } from '@finwerse/shared';
import { apiClient } from './client';
import { Timeframe } from '../store';
import { coerceScore } from '../search/indexUtils';
import { parseLivePrice } from '../probability/lines';
import type { LivePrice } from '../probability/lines';
import type { AxiosRequestConfig } from 'axios';

const CACHE_KEY_TOP_STOCKS = '@finwerse/top_stocks_cache_v2_';

export interface StockItem {
  symbol: string;
  score: number;
  sector?: string | null;
}

export interface StockScoreDetail {
  symbol: string;
  timeframe: string;
  overall: number | null;
  technical: number | null;
  safety: number | null;
  sentiment: string | number | null;
  last_updated?: string;
}

/**
 * Fetch the top stocks from the API, with the last answer cached for offline use
 */
export async function getTopStocks(
  scoreType: string = 'overall',
  timeframe: Timeframe = 'short',
  limit: number = 10
): Promise<{ stocks: StockItem[]; fromCache?: boolean }> {
  const cacheKey = `${CACHE_KEY_TOP_STOCKS}${scoreType}_${timeframe}`;

  // The server leaves out thinly traded stocks (the same rule as the chat's list), so this is not read straight
  // from Supabase: that cannot filter by traded value. A failure is thrown: the screen keeps the cached rows it
  // already shows and says they are not fresh, or shows its error state.
  const res = await apiClient.get(`/stocks/top?score_type=${scoreType}&timeframe=${timeframe}&limit=${limit}&liquid=true`);
  if (!Array.isArray(res.data)) throw new Error('unexpected top stocks response');
  const stocks: StockItem[] = res.data.map((item: any) => ({
    symbol: item.symbol,
    score: Number(item.score) || 0,
    sector: item.sector,
  }));
  if (stocks.length > 0) AsyncStorage.setItem(cacheKey, JSON.stringify(stocks)).catch(() => {});
  return { stocks };
}

/**
 * Get cached top stocks immediately (0ms synchronous-like read)
 */
export async function getCachedTopStocks(
  scoreType: string = 'overall',
  timeframe: Timeframe = 'short'
): Promise<StockItem[] | null> {
  try {
    const cacheKey = `${CACHE_KEY_TOP_STOCKS}${scoreType}_${timeframe}`;
    const cached = await AsyncStorage.getItem(cacheKey);
    return cached ? JSON.parse(cached) : null;
  } catch {
    return null;
  }
}

/**
 * Search stocks by symbol prefix with Supabase + API fallback
 */
export async function searchStocks(
  q: string,
  timeframe: Timeframe = 'short'
): Promise<Array<{ symbol: string; overall_score: number | null }>> {
  if (!q || q.trim().length < 2) return [];

  const cleanQuery = q.trim().toUpperCase();
  const colName = `overall_score_${timeframe}`;

  // 1. Direct Supabase Search
  try {
    const supabase = getSupabase();
    const { data, error } = await supabase
      .from('stock_scores')
      .select(`stock_symbol, ${colName}`)
      .ilike('stock_symbol', `%${cleanQuery}%`)
      .order(colName, { ascending: false, nullsFirst: false })
      .limit(10);

    if (!error && data) {
      return data.map((item: any) => ({
        symbol: item.stock_symbol,
        overall_score: coerceScore(item[colName]), // null stays null: row shows "No score yet"
      }));
    }
  } catch (err) {
    console.warn('Supabase stock search failed, falling back to API:', err);
  }

  // 2. API Fallback
  try {
    const res = await apiClient.get(`/stocks/search?q=${encodeURIComponent(cleanQuery)}&timeframe=${timeframe}`);
    return ((res.data || []) as any[]).map((r) => ({ symbol: r.symbol, overall_score: coerceScore(r.overall_score) }));
  } catch (e) {
    console.error('API search failed:', e);
    return [];
  }
}

/**
 * Get detailed score breakdown for a specific stock
 */
export async function getStockDetailScore(
  symbol: string,
  timeframe: Timeframe = 'short'
): Promise<StockScoreDetail> {
  const upperSymbol = symbol.toUpperCase();

  // 1. Direct Supabase Query
  try {
    const supabase = getSupabase();
    const { data, error } = await supabase
      .from('stock_scores')
      .select('*')
      .eq('stock_symbol', upperSymbol)
      .single();

    if (!error && data) {
      return {
        symbol: data.stock_symbol,
        timeframe,
        overall: data[`overall_score_${timeframe}`] != null ? Number(data[`overall_score_${timeframe}`]) : null,
        technical: data[`technical_score_${timeframe}`] != null ? Number(data[`technical_score_${timeframe}`]) : null,
        safety: data[`safety_score_${timeframe}`] != null ? Number(data[`safety_score_${timeframe}`]) : null,
        sentiment: data[`sentiment_score_${timeframe}`] ?? 'Not Available',
        last_updated: data.computed_at,
      };
    }
  } catch (err) {
    console.warn('Supabase stock detail failed, falling back to API:', err);
  }

  // 2. API Fallback
  const res = await apiClient.get(`/stocks/${upperSymbol}/score?timeframe=${timeframe}`);
  return res.data;
}

export type StockScoresAll = Record<Timeframe, StockScoreDetail>;

/**
 * All three timeframes of a stock in ONE request (the row holds them all). The stock screen caches this per symbol,
 * so switching Short / Medium / Long is instant (UI pass 2026-12-22: each tap used to re-download the row and blank the
 * screen). A missing overall score stays null; it is never shown as 0.
 */
export async function getStockDetailAll(symbol: string): Promise<StockScoresAll> {
  const upperSymbol = symbol.toUpperCase();
  const tfs: Timeframe[] = ['short', 'medium', 'long'];
  const num = (v: unknown) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null);
  try {
    const supabase = getSupabase();
    const { data, error } = await supabase.from('stock_scores').select('*').eq('stock_symbol', upperSymbol).single();
    if (!error && data) {
      const out = {} as StockScoresAll;
      for (const tf of tfs) {
        out[tf] = {
          symbol: data.stock_symbol, timeframe: tf,
          overall: num(data[`overall_score_${tf}`]),
          technical: num(data[`technical_score_${tf}`]),
          safety: num(data[`safety_score_${tf}`]),
          sentiment: data[`sentiment_score_${tf}`] ?? 'Not Available',
          last_updated: data.computed_at,
        };
      }
      return out;
    }
  } catch (err) {
    console.warn('Supabase stock detail failed, falling back to API:', err);
  }
  const parts = await Promise.all(tfs.map((tf) => apiClient.get(`/stocks/${upperSymbol}/score?timeframe=${tf}`)));
  const out = {} as StockScoresAll;
  tfs.forEach((tf, i) => { out[tf] = { ...parts[i].data, overall: num(parts[i].data?.overall) }; });
  return out;
}

export interface StockProbability {
  symbol: string;
  score_date: string;
  // Rule 72 (2027-01-02): the stored close the two levels are measured from; null when there is no candle that day,
  // missing on an API from before the change. Either way the card shows percentages only.
  base_close?: number | null;
  base_date?: string | null;
  timeframes: import('../probability/lines').ProbabilityRow[];
}

/** The new probability scores (rule 62), or null when the stock has none yet (404). */
export async function getStockProbability(symbol: string): Promise<StockProbability | null> {
  try {
    const res = await apiClient.get(`/stocks/${symbol.toUpperCase()}/probability`);
    return res.data as StockProbability;
  } catch (e: any) {
    if (e?.response?.status === 404) return null;
    throw e;
  }
}

/** Thrown by getLivePrice: the HTTP status (null for a network failure or an answer that is not the documented shape). */
export class LivePriceError extends Error {
  constructor(public status: number | null) { super(`live price failed (${status ?? 'network'})`); }
}

// The server caps its provider call at 4 s; the rest is network time on mobile data.
const LIVE_PRICE_TIMEOUT_MS = 12000;

/** One live price on tap (rule 72e, GET /stocks/{symbol}/live-price). Exactly one request: `_retry` switches off the
 *  client's cold-start retry, which would otherwise send a second request after a 503 or a timeout. Never cached. */
export async function getLivePrice(symbol: string): Promise<LivePrice> {
  const config: AxiosRequestConfig & { _retry: boolean } = { timeout: LIVE_PRICE_TIMEOUT_MS, _retry: true };
  let body: unknown;
  try {
    const res = await apiClient.get(`/stocks/${encodeURIComponent(symbol.toUpperCase())}/live-price`, config);
    body = res.data;
  } catch (e: unknown) {
    const status = (e as { response?: { status?: unknown } })?.response?.status;
    throw new LivePriceError(typeof status === 'number' ? status : null);
  }
  const live = parseLivePrice(body);
  if (!live) throw new LivePriceError(null);
  return live;
}
