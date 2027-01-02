/**
 * Pure copy and geometry helpers for Home, Health and Stock Detail (spec/ui.md "Home clarity fixes" and "Health fixes",
 * 2026-12-27). No React Native imports, so `npm run test:home` can run them under Node.
 */
import { getBand, type Band } from '../theme/score-band.ts';
import { formatCount, formatPrice } from '../format/money.ts';
import { displayName } from '../search/matcher.ts';

export type Period = 'short' | 'medium' | 'long';

export const PERIOD_NAME: Record<Period, string> = { short: 'Short', medium: 'Medium', long: 'Long' };
/** Shown under each segment name (12 px metadata line). */
export const PERIOD_RANGE: Record<Period, string> = { short: '7-30 days', medium: '1-4 months', long: '4-12 months' };
/** What a screen reader says for the range ("Short, 7 to 30 days"). */
export const PERIOD_RANGE_SPOKEN: Record<Period, string> = {
  short: '7 to 30 days',
  medium: '1 to 4 months',
  long: '4 to 12 months',
};

/** "Medium (1-4 months)". */
export function periodWithRange(p: Period): string {
  return `${PERIOD_NAME[p]} (${PERIOD_RANGE[p]})`;
}

/** Segmented-control options with the two-line label and the spoken label. */
export function periodSegments(): { value: Period; label: string; sublabel: string; accessibilityLabel: string }[] {
  return (['short', 'medium', 'long'] as Period[]).map((p) => ({
    value: p,
    label: PERIOD_NAME[p],
    sublabel: PERIOD_RANGE[p],
    accessibilityLabel: `${PERIOD_NAME[p]}, ${PERIOD_RANGE_SPOKEN[p]}`,
  }));
}

/** Fixed, true lines (no claim about the day), from OVERALL_WEIGHTS in apps/api/services/scoring.py. */
export const HORIZON_CONTEXT: Record<Period, string> = {
  short: 'Short is 7 to 30 days. The score leans most on recent price moves, and on news when we have it.',
  medium: "Medium is 1 to 4 months. The score leans on price trends and on the company's finances.",
  long: "Long is 4 to 12 months. The score leans on long price trends and on the company's finances.",
};

/** Lowest score that getBand puts in each band; the tip text is built from these so it cannot drift from the code. */
export const BAND_CUTOFFS = { strongFrom: 66, okayishFrom: 40 } as const;

export const SCORE_TIP =
  `Scores go from -100 to 100. Strong (green) is ${BAND_CUTOFFS.strongFrom} or more. ` +
  `Okayish (amber) is ${BAND_CUTOFFS.okayishFrom} to ${BAND_CUTOFFS.strongFrom - 1}. ` +
  `Weak (red) is under ${BAND_CUTOFFS.okayishFrom}.`;

/**
 * Home signal bar: fills from the centre. Returns the fill's left edge and width in percent of the whole track, and the
 * band of the rounded score (for the colour). 0 gives width 0; +50 gives left 50, width 25; -50 gives left 25, width 25.
 */
export function centreBar(score: number | null | undefined): { left: number; width: number; band: Band } | null {
  if (score === null || score === undefined || !Number.isFinite(score)) return null;
  const rounded = Math.round(score);
  const clamped = Math.max(-100, Math.min(100, score));
  const half = (Math.abs(clamped) / 100) * 50;
  return { left: clamped >= 0 ? 50 : 50 - half, width: half, band: getBand(rounded) };
}

// ---- Home top 10 by rank (owner 2027-01-02, spec/capabilities/probability-scores.md rule 73; spec/ui.md Home, 2027-01-02
// block). The list comes from GET /stocks/top-ranked already in display order; nothing here re-sorts it. Neutral words
// only: the rise level is what similar past cases reached, never a forecast.

export interface TopRankedItem {
  symbol: string;
  name: string | null;
  base_close: number | null;
  up_pct: number | null;
  up_price: number | null;
}

export interface TopRanked {
  timeframe: Period;
  score_date: string | null;
  mv_conf: number | null;
  /** Absent in a copy saved before the field existed; the help text then uses the no-number line. */
  rank_total: number | null;
  items: TopRankedItem[];
}

const num = (x: unknown): number | null => (typeof x === 'number' && Number.isFinite(x) ? x : null);
const str = (x: unknown): string | null => (typeof x === 'string' && x.trim() ? x.trim() : null);

/** Reads a GET /stocks/top-ranked body (or a saved copy). Keeps `items` in the order received; null when unusable. */
export function parseTopRanked(body: unknown, timeframe: Period): TopRanked | null {
  if (!body || typeof body !== 'object') return null;
  const b = body as Record<string, unknown>;
  if (!Array.isArray(b.items)) return null;
  const items: TopRankedItem[] = [];
  for (const raw of b.items) {
    if (!raw || typeof raw !== 'object') continue;
    const r = raw as Record<string, unknown>;
    const symbol = str(r.symbol);
    if (!symbol) continue;
    items.push({ symbol, name: str(r.name), base_close: num(r.base_close), up_pct: num(r.up_pct), up_price: num(r.up_price) });
  }
  return { timeframe, score_date: str(b.score_date), mv_conf: num(b.mv_conf), rank_total: num(b.rank_total), items };
}

export const TOP_HEADING = 'Top 10 stocks by rank';
export const TOP_EMPTY = 'No top 10 for this period yet. Please check again later.';
export const TOP_ERROR = "Couldn't load the top 10 stocks. Check your connection.";
export const TOP_REFRESH_FAILED = "Couldn't refresh. Showing the last saved list.";

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "2027-01-01" -> "1 Jan 2027" (no leading zero), or null. */
export function shortDate(iso: string | null | undefined): string | null {
  const m = typeof iso === 'string' ? /^(\d{4})-(\d{2})-(\d{2})/.exec(iso) : null;
  if (!m) return null;
  const mo = Number(m[2]);
  const d = Number(m[3]);
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return null;
  return `${d} ${MONTHS[mo - 1]} ${m[1]}`;
}

/** The line under the heading: "From the close on 1 Jan 2027", or null without a date. */
export function topDateLine(scoreDate: string | null | undefined): string | null {
  const d = shortDate(scoreDate);
  return d ? `From the close on ${d}` : null;
}

/** The line under the list (rule 73e): the bracket only when every item shares one mv_conf. */
export function topBottomLine(mvConf: number | null | undefined): string {
  const bracket = num(mvConf) !== null ? ` (in ${Math.round(mvConf as number)} of 100 cases)` : '';
  return `\u25B2 = the price similar past cases reached at some point in this period${bracket}. Not a recommendation.`;
}

const pct1 = (x: number) => `+${Math.abs(x).toFixed(1)}%`;
const spokenRupees = (x: number) => {
  const p = Math.round(Math.abs(x) * 100);
  return `${formatCount(Math.floor(p / 100))} rupees${p % 100 ? ` ${p % 100} paise` : ''}`;
};

export interface TopTile {
  title: string;
  /** The ticker under the name; null when there is no name (the ticker is then the title). */
  subtitle: string | null;
  price: string | null;
  rise: string | null;
  a11y: string;
}

/** What one Home tile shows (rule 73d): name, ticker, price, rise level. Nothing else. */
export function topTile(item: TopRankedItem, scoreDate?: string | null): TopTile {
  const name = item.name ? displayName(item.name) : null;
  const hasPrice = item.base_close !== null;
  const price = hasPrice ? formatPrice(item.base_close) : null;
  let rise: string | null = null;
  let riseSpoken: string | null = null;
  if (item.up_pct !== null) {
    if (hasPrice && item.up_price !== null) {
      rise = `\u25B2 ${formatPrice(item.up_price)} (${pct1(item.up_pct)})`;
      riseSpoken = `Rise level ${spokenRupees(item.up_price)}, up ${Math.abs(item.up_pct).toFixed(1)} percent.`;
    } else {
      rise = `\u25B2 ${pct1(item.up_pct)}`;
      riseSpoken = `Rise level: up ${Math.abs(item.up_pct).toFixed(1)} percent.`;
    }
  }
  const date = shortDate(scoreDate);
  const parts = [name ? `${name}, ${item.symbol}.` : `${item.symbol}.`];
  if (hasPrice) parts.push(`Price ${spokenRupees(item.base_close as number)}${date ? `, the close on ${date}` : ''}.`);
  if (riseSpoken) parts.push(riseSpoken);
  return { title: name ?? item.symbol, subtitle: name ? item.symbol : null, price, rise, a11y: parts.join(' ') };
}

// ---- "How this list works" (rule 73h).
export const HELP_TITLE = 'How this list works';
export const HELP_BUTTON = { label: 'How this list works', hint: 'Opens a short explanation' } as const;
export const HELP_CLOSE = 'Got it';

/**
 * The stock count for sentence 1, from the response's rank_total: rounded DOWN to the nearest 100 with digit grouping
 * (1857 -> "1,800"); under 100 the exact count ("57"). Null for a missing, zero, negative or non-whole value.
 */
export function helpCount(rankTotal: unknown): string | null {
  if (typeof rankTotal !== 'number' || !Number.isInteger(rankTotal) || rankTotal <= 0) return null;
  return formatCount(rankTotal < 100 ? rankTotal : Math.floor(rankTotal / 100) * 100);
}

/** The five sentences of the help sheet, one per paragraph. */
export function helpSentences(rankTotal: unknown): string[] {
  const n = helpCount(rankTotal);
  const first = n === null
    ? 'Every day after the market closes, we look at all the stocks we score.'
    : `Every day after the market closes, we look at ${(rankTotal as number) >= 100 ? 'about ' : ''}${n} stocks.`;
  return [
    first,
    'For each stock, we look at times in the past when its chart looked like it does today.',
    'These 10 stocks did better than most other stocks in those past cases, for the period you picked.',
    'We then put them in order by how high their price went at some point in those cases. The \u25B2 price is that level.',
    'This is not advice. Any stock can still fall.',
  ];
}
