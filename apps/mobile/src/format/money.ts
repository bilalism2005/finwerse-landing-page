// One rupee and count formatter for the whole app (UI audit 2026-12-22, research/mobile-ui-audit-2026-12-22.md #2, #6,
// #7, #10, #12). Indian digit grouping (12,34,567) done by hand: `toLocaleString('en-IN')` is not reliable on Android's
// JavaScript engine. Per-share prices keep paise; totals and profits are whole rupees.

function groupIndian(whole: string): string {
  const last3 = whole.slice(-3);
  const rest = whole.slice(0, -3);
  return rest ? `${rest.replace(/\B(?=(\d{2})+(?!\d))/g, ',')},${last3}` : last3;
}

function isNum(n: unknown): n is number {
  return typeof n === 'number' && Number.isFinite(n);
}

/** A per-share price: "₹1,235.50". Empty string for a missing value. */
export function formatPrice(n: unknown): string {
  if (!isNum(n)) return '';
  const [whole, dec] = Math.abs(n).toFixed(2).split('.');
  return `${n < 0 ? '-' : ''}\u20B9${groupIndian(whole)}.${dec}`;
}

/** A total, cost or profit in whole rupees: "₹12,35,500". Empty string for a missing value. */
export function formatAmount(n: unknown): string {
  if (!isNum(n)) return '';
  const r = Math.round(Math.abs(n));
  return `${n < 0 && r !== 0 ? '-' : ''}\u20B9${groupIndian(String(r))}`;
}

/** A whole count such as a share quantity: "12,500". */
export function formatCount(n: unknown): string {
  if (!isNum(n)) return '';
  const r = Math.round(Math.abs(n));
  return `${n < 0 && r !== 0 ? '-' : ''}${groupIndian(String(r))}`;
}

/** "1 share" / "12,500 shares", "1 trade" / "2 trades". */
export function plural(n: number, one: string, many: string): string {
  return `${formatCount(n)} ${Math.round(Math.abs(n)) === 1 ? one : many}`;
}
