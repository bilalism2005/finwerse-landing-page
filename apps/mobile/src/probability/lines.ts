// The plain-words lines of the new probability card (spec/capabilities/probability-scores.md rule 62).
// Pure, so it is tested under plain Node (src/probability/lines.test.ts). Every number comes from the stored row;
// nothing is computed here except "went down" = 100 - "went up" (they differ by under half a point: a stock ends
// exactly flat less than 0.4 times in 100). No buy / sell / invest wording (platform rule 1).

import { formatCount } from '../format/money.ts';

export interface ProbabilityRow {
  timeframe: 'short' | 'medium' | 'long';
  horizon_days: number;
  model_score: number;
  score_fifth: number;
  beats_most: number;
  nifty_fifth: number;
  beat_nifty: number | null;
  beat_nifty_avg: number | null;
  went_up: number | null;
  went_up_big: number | null;
  fell_big: number | null;
  usual_move_pct: number | null;
  usual_loss_pct: number | null;
  confidence: 'high' | 'medium' | 'low';
  shadow: boolean;
  limited_history: boolean;
  // Rule 65 (2026-12-22). Missing on rows stored before then: the card falls back to the fifth wording.
  score_rank?: number | null;
  rank_total?: number | null;
  score_group?: number | null;
  nifty_group?: number | null;
  beats_most_avg?: number | null;
  went_up_avg?: number | null;
  went_up_big_avg?: number | null;
  usual_loss_avg_pct?: number | null;
}

export interface CardLine { title: string; detail?: string }
export interface Card { heading: string; place: string; lines: CardLine[]; note: string }

export const PERIOD_WORDS: Record<ProbabilityRow['timeframe'], string> = {
  short: 'the next 2 weeks', medium: 'the next 1.5 months', long: 'the next 6 months',
};

export function fifthName(f: number): string {
  return ['the bottom fifth', 'the second fifth from the bottom', 'the middle fifth', 'the second fifth from the top', 'the top fifth'][
    Math.max(1, Math.min(5, Math.round(f))) - 1];
}

// Rank groups by share of the day's stocks, lowest score first (config/probability_groups.json edges
// 0,1,2,5,10,20,40,60,80,90,95,98,99,100).
const GROUP_NAMES = ['the bottom 1%', 'the bottom 2%', 'the bottom 5%', 'the bottom 10%', 'the bottom 20%', 'below the middle',
  'the middle', 'above the middle', 'the top 20%', 'the top 10%', 'the top 5%', 'the top 2%', 'the top 1%'];

export function groupName(g: number): string {
  return GROUP_NAMES[Math.max(0, Math.min(GROUP_NAMES.length - 1, Math.round(g)))];
}

export function ordinal(n: number): string {
  const v = n % 100;
  const suffix = v >= 11 && v <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th';
  return `${formatCount(n)}${suffix}`;
}

const pct = (x: number) => `${Math.round(x * 10) / 10}%`;
const avg = (n: number | null | undefined, unit = '') => (n != null ? ` (average stock: ${n}${unit})` : '');

export function cardFor(row: ProbabilityRow): Card {
  const period = PERIOD_WORDS[row.timeframe];
  const grouped = row.score_group != null;
  const where = (g: number | null | undefined, f: number) => (g != null ? groupName(g) : fifthName(f));
  const lines: CardLine[] = [
    { title: `Did better than most stocks: ${row.beats_most} times in 100${avg(row.beats_most_avg)}`, detail: `In past cases like this, over ${period}.` },
  ];
  if (row.beat_nifty != null && row.beat_nifty_avg != null) {
    lines.push(grouped
      ? { title: `Beat the Nifty 50: ${row.beat_nifty} times in 100${avg(row.beat_nifty_avg)}`, detail: `Its place against the Nifty 50: ${where(row.nifty_group, row.nifty_fifth)} of stocks.` }
      : { title: `Against the Nifty 50: ${fifthName(row.nifty_fifth)}`, detail: `Stocks ranked here beat the Nifty 50 about ${row.beat_nifty} times in 100. The average stock did it ${row.beat_nifty_avg} times.` });
  } else {
    lines.push({ title: `Against the Nifty 50: ${where(row.nifty_group, row.nifty_fifth)}` });
  }
  if (row.went_up != null) {
    // Show whichever is more likely, never both (owner decision); an even 50 shows the rise line.
    const usual = row.usual_move_pct != null ? pct(row.usual_move_pct) : null;
    const lossAvg = row.usual_loss_avg_pct != null ? ` (average stock: ${pct(row.usual_loss_avg_pct)})` : '';
    const loss = row.usual_loss_pct != null ? ` When it fell, the usual loss was about ${pct(row.usual_loss_pct)}${lossAvg}.` : '';
    if (row.went_up >= 50) {
      lines.push({
        title: `Went up: ${row.went_up} times in 100${avg(row.went_up_avg)}`,
        detail: (usual && row.went_up_big != null ? `Went up by more than ${usual} (its usual move in this time): ${row.went_up_big} times in 100${avg(row.went_up_big_avg)}.` : '') + loss,
      });
    } else {
      const fellBig = !grouped && usual && row.fell_big != null ? `Fell by more than ${usual} (its usual move in this time): ${row.fell_big} times in 100.` : '';
      lines.push({
        title: `Went down: ${100 - row.went_up} times in 100${avg(row.went_up_avg != null ? 100 - row.went_up_avg : null)}`,
        detail: fellBig + loss,
      });
    }
  }
  const notes = [
    'Live trial: these numbers come from similar past cases and are being checked on new days. Confidence: Low for now.',
    row.limited_history ? 'Limited history: we have less than 2 years of prices for this stock.' : '',
    'Not a recommendation.',
  ].filter(Boolean);
  const place = row.score_rank != null && row.rank_total != null
    ? `Ranked ${ordinal(row.score_rank)} of ${formatCount(row.rank_total)} stocks today${grouped ? ` (${groupName(row.score_group!)})` : ''}`
    : `Score place today: ${fifthName(row.score_fifth)} of all stocks`;
  return {
    heading: `What happened next in past cases like this: ${period}`,
    place,
    lines: lines.map((l) => ({ title: l.title, detail: l.detail?.trim() || undefined })),
    note: notes.join(' '),
  };
}
