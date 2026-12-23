/**
 * Pure row-label / score-display helpers shared by the Home search rows and ranked-list rows
 * (spec/ui.md "Search behavior" -> Score display, Accessibility labels). No React Native imports.
 */
import { getBand, type Band } from '../theme/score-band.ts';

export interface ScoreDisplay {
  rounded: number;
  band: Band;
  /** The shared band word (design review 2026-12-23, C3: "Building" for a weak score contradicted every other screen). */
  word: 'Strong' | 'Okayish' | 'Weak';
}

/** Band is computed on the displayed integer so number and colour can never disagree. */
export function scoreDisplay(score: number | null | undefined): ScoreDisplay | null {
  if (score === null || score === undefined || !Number.isFinite(score)) return null;
  const rounded = Math.round(score);
  const band = getBand(rounded);
  return { rounded, band, word: band === 'green' ? 'Strong' : band === 'amber' ? 'Okayish' : 'Weak' };
}

export function buildRowLabel(opts: {
  symbol: string;
  rank?: number;
  companyName?: string | null;
  alias?: string;
  score?: number | null;
}): string {
  const parts: string[] = [];
  if (opts.rank !== undefined) parts.push(`rank ${opts.rank}`);
  parts.push(opts.symbol);
  if (opts.companyName) parts.push(opts.companyName);
  if (opts.alias) parts.push(`also known as ${opts.alias}`);
  const d = scoreDisplay(opts.score);
  parts.push(d ? `score ${d.rounded}, ${d.word}` : 'no score yet');
  return parts.join(', ');
}
