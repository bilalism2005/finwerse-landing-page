/**
 * Pure copy, date checks and error reading for the Impulse Analyzer (spec/capabilities/impulse-analyzer.md I1-I6,
 * spec/ui.md "Impulse Analyzer clarity fixes", 2026-12-27). No React Native imports: `npm run test:impulse`.
 */

export const IMPULSE_SUBTITLE = 'Compare your trade dates with what the Finwerse score showed on those days.';
export const CHECK_BUTTON = 'Check my trades';
export const SUMMARY_LABEL = 'Timing cost by the score rule';
export const TRADE_COST_LABEL = 'Timing cost';
export const YOUR_DATES = 'Your dates';
export const RULE_DATES = 'Score rule dates';
export const EMPTY_RESULT = 'No timing cost found by the score rule.';
export const HOW_IT_WORKS_LABEL = 'How this works';

/** Rule I3, said once and neutrally. */
export const HOW_IT_WORKS =
  'We look at the Finwerse price-trend score for how long you held the stock (Short 7-30 days, Medium 1-4 months, ' +
  'Long 4-12 months). The rule counts a purchase day as matching when that score was 80 or more, and a sale day as ' +
  'matching when it was -80 or less. When a day did not match, we take the nearest day that did, before or after, ' +
  'however far away, and work out what the same money would have made on those days. The difference is the timing ' +
  'cost by the score rule. It is not what you should have done. The score can be wrong, and judging dates after the ' +
  'fact is easy.';

/** Rule I2: one sentence per reason. Unknown or missing reason (older API) gives null: show the amount as before. */
export function zeroCostSentence(reason: unknown): string | null {
  switch (reason) {
    case 'matched_rule':
      return 'Your purchase and sale dates already matched the score rule, so there is no timing cost.';
    case 'no_rule_date':
      return "The score never reached the rule's level for this stock in the history we have, so there is nothing to compare and no timing cost.";
    case 'rule_dates_not_better':
      return 'The dates the score rule picks would not have done better here, so there is no timing cost.';
    default:
      return null;
  }
}

/** Rule I4: "You entered ZOMATO. Results are for ETERNAL." when the entered symbol differs (trimmed, upper-cased). */
export function renameNote(inputSymbol: unknown, stockSymbol: unknown): string | null {
  if (typeof inputSymbol !== 'string' || typeof stockSymbol !== 'string') return null;
  const a = inputSymbol.trim().toUpperCase();
  const b = stockSymbol.trim().toUpperCase();
  if (!a || !b || a === b) return null;
  return `You entered ${a}. Results are for ${b}.`;
}

const BUCKET_TEXT: Record<string, string> = {
  short: 'Short (7-30 days)',
  medium: 'Medium (1-4 months)',
  long: 'Long (4-12 months)',
};

/** "Checked as Medium (1-4 months)", or null when the API sent no bucket (older API). */
export function bucketLine(bucket: unknown): string | null {
  const t = typeof bucket === 'string' ? BUCKET_TEXT[bucket.toLowerCase()] : undefined;
  return t ? `Checked as ${t}` : null;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

/** Parse "YYYY-MM-DD" as a real calendar date (UTC midnight), or null. */
export function parseISODate(s: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s.trim());
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return dt;
}

/** "10 Jan 2025". */
export function formatDay(dt: Date): string {
  return `${dt.getUTCDate()} ${MONTHS[dt.getUTCMonth()]} ${dt.getUTCFullYear()}`;
}

/** The phone's local date as "YYYY-MM-DD" (not UTC, which is a day behind in India before 5:30 AM). */
export function localISO(now: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`;
}

/** The nearest weekday on or before `iso` (moves Saturday and Sunday back to Friday). */
export function weekdayOnOrBefore(iso: string, daysBack = 0): string {
  const dt = parseISODate(iso);
  if (!dt) return iso;
  dt.setUTCDate(dt.getUTCDate() - daysBack);
  while (dt.getUTCDay() === 0 || dt.getUTCDay() === 6) dt.setUTCDate(dt.getUTCDate() - 1);
  return dt.toISOString().slice(0, 10);
}

/** Rule I6 checks for one date field; `todayISO` is the phone's local date. Null when the date is fine. */
export function dateProblem(value: string, todayISO: string): string | null {
  const dt = parseISODate(value);
  if (!dt) return 'Use the form 2025-01-10';
  const day = dt.getUTCDay();
  if (day === 0 || day === 6) return `${formatDay(dt)} is a ${DAYS[day]}. The market was closed.`;
  if (value.trim() > todayISO) return 'This date is in the future.';
  return null;
}

export const SELL_BEFORE_BUY = 'The sale date is before the purchase date.';

/** Both date checks of one trade, plus "sale before purchase" (shown under the sale date). */
export function tradeDateProblems(buyDate: string, sellDate: string, todayISO: string): { buy_date?: string; sell_date?: string } {
  const out: { buy_date?: string; sell_date?: string } = {};
  const b = dateProblem(buyDate, todayISO);
  const s = dateProblem(sellDate, todayISO);
  if (b) out.buy_date = b;
  if (s) out.sell_date = s;
  if (!b && !s && sellDate.trim() < buyDate.trim()) out.sell_date = SELL_BEFORE_BUY;
  return out;
}

export type AnalyzerError =
  | { kind: 'field'; trade: number; field: 'buy_date' | 'sell_date'; message: string }
  | { kind: 'general'; message: string };

const GENERAL_CUSTOM = "Couldn't check these trades. Please try again.";

/**
 * Reads a failed /analyzer/custom-impulse call. `422 not_trading_day` and `422 sell_before_buy` become a message under
 * the named trade's field (trade is 1-based, as the server sends it); a plain string `detail` (429, the 100-trade
 * limit) is shown as it is; anything else is a fixed sentence. Never a raw error body.
 */
export function readAnalyzerError(err: unknown): AnalyzerError {
  const e = err as { response?: { status?: number; data?: unknown } } | null | undefined;
  const status = e?.response?.status;
  let data: unknown = e?.response?.data;
  if (typeof data === 'string') {
    try { data = JSON.parse(data); } catch { data = null; }
  }
  const detail = data && typeof data === 'object' ? (data as { detail?: unknown }).detail : undefined;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const d = detail as { code?: unknown; trade?: unknown; field?: unknown; message?: unknown };
    const message = typeof d.message === 'string' && d.message.trim() ? d.message.trim() : null;
    const trade = typeof d.trade === 'number' && Number.isInteger(d.trade) && d.trade >= 1 ? d.trade : null;
    if (d.code === 'not_trading_day' && trade && (d.field === 'buy_date' || d.field === 'sell_date')) {
      return { kind: 'field', trade, field: d.field, message: message ?? 'The market was closed on this date.' };
    }
    if (d.code === 'sell_before_buy' && trade) {
      return { kind: 'field', trade, field: 'sell_date', message: message ?? SELL_BEFORE_BUY };
    }
    if (message) return { kind: 'general', message };
  }
  if (status === 401) return { kind: 'general', message: 'Please sign in again to check trades.' };
  if (typeof detail === 'string' && detail.trim() && detail.length <= 200 && status !== 404 && status !== 500) {
    return { kind: 'general', message: detail.trim() };
  }
  return { kind: 'general', message: GENERAL_CUSTOM };
}
