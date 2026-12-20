const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "2026-12-18" (or a full ISO timestamp) -> "18 Dec 2026". Unparseable input is returned as is. */
export function formatAsOf(value: string | null | undefined): string | null {
  if (!value) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!m) return value;
  const month = Number(m[2]);
  if (month < 1 || month > 12) return value;
  return `${Number(m[3])} ${MONTHS[month - 1]} ${m[1]}`;
}

export function isExpired(expiresAt: string | null | undefined, now: number = Date.now()): boolean {
  if (!expiresAt) return false;
  const t = Date.parse(expiresAt);
  return Number.isFinite(t) && t <= now;
}

/** Actions that remove something the user has (holding, alert, a recorded sale): Negative styling. */
export function isDestructiveAction(actionType: string | null | undefined): boolean {
  if (!actionType) return false;
  return /(remove|delete|sale|sell|clear|close)/i.test(actionType);
}
