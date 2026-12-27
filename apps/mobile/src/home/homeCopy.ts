/**
 * Pure copy and geometry helpers for Home, Health and Stock Detail (spec/ui.md "Home clarity fixes" and "Health fixes",
 * 2026-12-27). No React Native imports, so `npm run test:home` can run them under Node.
 */
import { getBand, type Band } from '../theme/score-band.ts';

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
