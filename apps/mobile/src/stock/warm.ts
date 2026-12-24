// Everything the stock screen shows, keyed in one place so the screen and the places that open it agree (owner
// 2026-12-24: the scores card loaded after the rest and made the screen jump). Home calls warmStockScreen when a finger
// touches a stock, so the requests are already on their way before the screen opens.
import { getStockDetailAll, getStockProbability } from '../api/stockService';
import { prefetch, MINUTE } from '../cache/cache';
import { cachedCompanyName } from '../search/searchIndexService';

/** Both come from the daily batch, so a saved copy is good for a while; pull to refresh asks again. */
export const STOCK_MAX_AGE = 10 * MINUTE;
export const PROBABILITY_MAX_AGE = 10 * MINUTE;

export const stockKey = (symbol: string) => `stock:${symbol.toUpperCase()}`;
// The key carries the row layout version: an app update never shows a copy saved in an older layout.
export const probabilityKey = (symbol: string) => `prob:v4:${symbol.toUpperCase()}`;

export function warmStockScreen(symbol: string): void {
  if (!symbol) return;
  prefetch(stockKey(symbol), () => getStockDetailAll(symbol), STOCK_MAX_AGE);
  prefetch(probabilityKey(symbol), () => getStockProbability(symbol), PROBABILITY_MAX_AGE);
  void cachedCompanyName(symbol);      // loads the name list into memory so the header has the name on its first frame
}
