export { withAlphaHex as withAlpha } from '@/src/theme/color';

export { formatPrice, formatAmount, formatCount, plural } from '@/src/format/money';
import { formatAmount } from '@/src/format/money';

/** Totals in whole rupees (kept for existing callers). Per-share prices use formatPrice. */
export function formatRupees(amount: number): string {
  return formatAmount(amount);
}

export function todayISO(): string {
  return new Date().toISOString().split('T')[0];
}
