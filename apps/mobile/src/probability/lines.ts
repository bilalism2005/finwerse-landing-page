// The plain-words lines of the new probability card (spec/capabilities/probability-scores.md rule 62).
// Pure, so it is tested under plain Node (src/probability/lines.test.ts). Every number comes from the stored row;
// nothing is computed here except "went down" = 100 - "went up" (they differ by under half a point: a stock ends
// exactly flat less than 0.4 times in 100). No buy / sell / invest wording (platform rule 1).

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

const pct = (x: number) => `${Math.round(x * 10) / 10}%`;

export function cardFor(row: ProbabilityRow): Card {
  const period = PERIOD_WORDS[row.timeframe];
  const lines: CardLine[] = [
    { title: `Did better than most stocks: ${row.beats_most} times in 100`, detail: `In past cases like this, over ${period}.` },
  ];
  const nifty: CardLine = { title: `Against the Nifty 50: ${fifthName(row.nifty_fifth)}` };
  if (row.beat_nifty != null && row.beat_nifty_avg != null) {
    nifty.detail = `Stocks ranked here beat the Nifty 50 about ${row.beat_nifty} times in 100. The average stock did it ${row.beat_nifty_avg} times.`;
  }
  lines.push(nifty);
  if (row.went_up != null) {
    // Show whichever is more likely, never both (owner decision); an even 50 shows the rise line.
    const usual = row.usual_move_pct != null ? pct(row.usual_move_pct) : null;
    const loss = row.usual_loss_pct != null ? ` When it fell, the usual loss was about ${pct(row.usual_loss_pct)}.` : '';
    if (row.went_up >= 50) {
      lines.push({
        title: `Went up: ${row.went_up} times in 100`,
        detail: (usual && row.went_up_big != null ? `Went up by more than ${usual} (its usual move in this time): ${row.went_up_big} times in 100.` : '') + loss,
      });
    } else {
      lines.push({
        title: `Went down: ${100 - row.went_up} times in 100`,
        detail: (usual && row.fell_big != null ? `Fell by more than ${usual} (its usual move in this time): ${row.fell_big} times in 100.` : '') + loss,
      });
    }
  }
  const notes = [
    'Live trial: these numbers come from similar past cases and are being checked on new days. Confidence: Low for now.',
    row.limited_history ? 'Limited history: we have less than 2 years of prices for this stock.' : '',
    'Not a recommendation.',
  ].filter(Boolean);
  return {
    heading: `What happened next in past cases like this: ${period}`,
    place: `Score place today: ${fifthName(row.score_fifth)} of all stocks`,
    lines: lines.map((l) => ({ title: l.title, detail: l.detail?.trim() || undefined })),
    note: notes.join(' '),
  };
}
