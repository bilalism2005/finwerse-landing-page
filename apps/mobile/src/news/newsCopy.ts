/**
 * Pure helpers for Market News and Article Detail (spec/capabilities/sentiment-feed.md N15-N19; spec/ui.md "News fixes",
 * 2026-12-27). No React Native imports: `npm run test:news`.
 */

export const SENTIMENT_WHO = 'Sentiment is set by an AI reading the headline and start of the article. It can be wrong.';
export const SEARCH_PLACEHOLDER = 'Search company or symbol';
export const ALSO_MENTIONED = 'Also mentioned';

export type Tone = 'positive' | 'warning' | 'negative';

/** N15: Positive / Neutral / Negative, only from `sentiment_label`. No label (null, missing, old API) shows nothing. */
export function sentimentBadge(label: unknown): { word: 'Positive' | 'Neutral' | 'Negative'; tone: Tone } | null {
  switch (typeof label === 'string' ? label.toLowerCase() : label) {
    case 'positive': return { word: 'Positive', tone: 'positive' };
    case 'neutral': return { word: 'Neutral', tone: 'warning' };
    case 'negative': return { word: 'Negative', tone: 'negative' };
    default: return null;
  }
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** The calendar date part of an ISO date or datetime ("2026-12-01T09:30:00" -> [2026, 12, 1]), or null. */
function datePart(iso: unknown): [number, number, number] | null {
  if (typeof iso !== 'string') return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso.trim());
  if (!m) return null;
  const y = Number(m[1]); const mo = Number(m[2]); const d = Number(m[3]);
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return null;
  return [y, mo, d];
}

/** "1 Dec 2026", or null for a value that is not a date. */
export function formatStoryDate(iso: unknown): string | null {
  const p = datePart(iso);
  return p ? `${p[2]} ${MONTHS[p[1] - 1]} ${p[0]}` : null;
}

/** Whole calendar days from the story's date to the phone's date (`today` in local time). */
export function calendarDaysSince(iso: unknown, today: Date): number | null {
  const p = datePart(iso);
  if (!p) return null;
  const story = Date.UTC(p[0], p[1] - 1, p[2]);
  const now = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
  return Math.round((now - story) / 86_400_000);
}

/**
 * N19: the subtitle and the paused note. `newest` undefined = still loading (empty subtitle, never "Real-time");
 * null = no stories. The note shows when the newest story is more than 2 calendar days old.
 */
export function freshnessLines(newest: string | null | undefined, today: Date): { subtitle: string; pausedNote: string | null } {
  if (newest === undefined) return { subtitle: '', pausedNote: null };
  const shown = formatStoryDate(newest);
  if (newest === null || !shown) return { subtitle: 'No stories yet', pausedNote: null };
  const age = calendarDaysSince(newest, today);
  return {
    subtitle: `Newest story: ${shown}`,
    pausedNote: age !== null && age > 2 ? `No new stories since ${shown}. News updates may be paused.` : null,
  };
}

/** The newest `article_date` of a list (fallback when the freshness endpoint is not on the server yet). */
export function newestDate(items: { article_date?: unknown }[]): string | null {
  let best: string | null = null;
  for (const it of items) {
    const d = typeof it.article_date === 'string' && datePart(it.article_date) ? it.article_date : null;
    if (d && (best === null || d > best)) best = d;
  }
  return best;
}

export type FeedRow<T> = { kind: 'article'; item: T } | { kind: 'header'; title: string };

/**
 * N18: the stock's own stories first, then "Also mentioned" with the `relevance: "mentioned"` rows; the header only when
 * there are any. `not_relevant` rows are never shown. Rows with no relevance (not re-scored, or older API) count as main.
 */
export function feedRows<T extends { relevance?: unknown }>(items: T[]): FeedRow<T>[] {
  const visible = items.filter((i) => i.relevance !== 'not_relevant');
  const main = visible.filter((i) => i.relevance !== 'mentioned');
  const mentioned = visible.filter((i) => i.relevance === 'mentioned');
  const rows: FeedRow<T>[] = main.map((item) => ({ kind: 'article', item }));
  if (mentioned.length) {
    rows.push({ kind: 'header', title: ALSO_MENTIONED });
    for (const item of mentioned) rows.push({ kind: 'article', item });
  }
  return rows;
}

/** Up to 2 more subject stocks for a card, without the card's own symbol. */
export function extraSymbols(own: string, others: unknown): string[] {
  if (!Array.isArray(others)) return [];
  const o = own.toUpperCase();
  return others.filter((s): s is string => typeof s === 'string' && s.trim() !== '' && s.toUpperCase() !== o).slice(0, 2);
}

/** Article Detail: "Also mentioned: HDFCBANK, ICICIBANK", or null. */
export function alsoMentionedLine(symbols: unknown): string | null {
  if (!Array.isArray(symbols)) return null;
  const list = symbols.filter((s): s is string => typeof s === 'string' && s.trim() !== '');
  return list.length ? `${ALSO_MENTIONED}: ${list.join(', ')}` : null;
}
