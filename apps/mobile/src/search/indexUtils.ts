/**
 * Pure helpers for the search index service (no React Native imports, so they run under plain Node tests).
 */
import type { IndexItem } from './matcher';

/**
 * True only when every element is a well-formed index tuple:
 * [symbol: string, name: string | null, aliases: string[], tier: number, priority?: number].
 * A malformed cached/fetched index is discarded by callers instead of throwing in the matcher.
 */
export function isValidItems(items: unknown): items is IndexItem[] {
  return (
    Array.isArray(items) &&
    items.every(
      (it) =>
        Array.isArray(it) &&
        (it.length === 4 || it.length === 5) &&
        typeof it[0] === 'string' &&
        (it[1] === null || typeof it[1] === 'string') &&
        Array.isArray(it[2]) &&
        it[2].every((a: unknown) => typeof a === 'string') &&
        typeof it[3] === 'number' &&
        Number.isFinite(it[3]) &&
        (it.length === 4 || it[4] === undefined || (typeof it[4] === 'number' && Number.isFinite(it[4])))
    )
  );
}

/** Score from an untrusted legacy-search row: null/undefined/blank/non-finite -> null (never coerced to 0). */
export function coerceScore(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

/** Safety cap on pages: 100 pages x PAGE_SIZE rows is far above the ~2,440-stock universe. */
export const MAX_SCORE_PAGES = 100;

/**
 * Fetch pages until one comes back EMPTY (not merely short: the server's max-rows setting may be
 * smaller than the requested page size). `fetchPage(from)` returns the rows starting at offset `from`;
 * each page advances the offset by the number of rows actually received.
 */
export async function fetchAllPages<T>(
  fetchPage: (from: number) => Promise<T[]>,
  maxPages: number = MAX_SCORE_PAGES,
  /** Optional row key: a later page starting with the first page's first key means the server ignored the range. */
  keyOf?: (row: T) => string
): Promise<T[]> {
  const all: T[] = [];
  let firstKey: string | undefined;
  for (let page = 0; page < maxPages; page++) {
    const rows = await fetchPage(all.length);
    if (rows.length === 0) break;
    if (keyOf) {
      const k = keyOf(rows[0]);
      if (page === 0) firstKey = k;
      else if (k === firstKey) break; // repeated first page: server ignoring ranges
    }
    all.push(...rows);
  }
  return all;
}
