/**
 * Pure per-timeframe state for the Home "Strongest signals" list. A response only ever touches its own
 * timeframe's slot, so a late response for an old timeframe can never blank or replace the visible list.
 */
export type TopMap<T> = Partial<Record<string, T[]>>;

const EMPTY: never[] = [];

/** Returns a new map with `stocks` stored under `tf` (other timeframes untouched). */
export function applyTopResponse<T>(map: TopMap<T>, tf: string, stocks: T[]): TopMap<T> {
  return { ...map, [tf]: stocks };
}

/** Rows to show for the selected timeframe (stable empty array when its slot is empty). */
export function visibleTop<T>(map: TopMap<T>, tf: string): T[] {
  return (map[tf] as T[] | undefined) ?? (EMPTY as T[]);
}

/** Whether the selected timeframe's slot has rows (decides refresh-failed vs full error). */
export function hasRows<T>(map: TopMap<T>, tf: string): boolean {
  return visibleTop(map, tf).length > 0;
}

export type FailureKind = 'error' | 'refreshFailed';

/** A failed fetch: if rows are already showing for `tf` keep them and show the soft note; otherwise the error box. */
export function failureKind<T>(map: TopMap<T>, tf: string): FailureKind {
  return hasRows(map, tf) ? 'refreshFailed' : 'error';
}
