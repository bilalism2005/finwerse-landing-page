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
  // Rule 69 (2026-12-22): the direct went-up / went-down models; the more probable one is shown with its track record.
  up_model?: number | null;
  down_model?: number | null;
  dir_shown?: 'up' | 'down' | null;
  dir_n?: number | null;
  dir_came_true?: number | null;
  dir_cases?: number | null;
  dir_lowest_year?: number | null;
  dir_highest_year?: number | null;
  // Rule 70 (2026-12-22): rose / fell touch_pct at some point in the period, with each band's track record.
  touch_pct?: number | null;
  tup_n?: number | null;
  tup_came_true?: number | null;
  tup_lowest_year?: number | null;
  tup_highest_year?: number | null;
  tdn_n?: number | null;
  tdn_came_true?: number | null;
  tdn_lowest_year?: number | null;
  tdn_highest_year?: number | null;
  // Rule 71 (2026-12-23): the biggest rise / fall reached at some point in mv_conf (60) of 100 similar past cases.
  mv_conf?: number | null;
  mv_up_pct?: number | null;
  mv_up_came_true?: number | null;
  mv_up_lowest_year?: number | null;
  mv_up_highest_year?: number | null;
  mv_dn_pct?: number | null;
  mv_dn_came_true?: number | null;
  mv_dn_lowest_year?: number | null;
  mv_dn_highest_year?: number | null;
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

// ---- Visual card (owner 2026-12-22: "too much text; understood in 3-5 seconds; best visual"). Short labels on
// screen, the full plain-language sentence kept as the accessibility label of every element.
export interface VisualStat {
  key: string; label: string; value: number; avg: number | null; higherIsBetter: boolean; a11y: string;
  // the direct model's row (rule 69): its past accuracy instead of the average-stock comparison
  accuracy?: { cameTrue: number; lowestYear: number | null; highestYear: number | null } | null;
  // a move-size row (rule 71): the big number is a size in %, the bar is scaled to the period's largest usual size
  valueText?: string;
  barPct?: number;
  caption?: string;
  // Owner 2026-12-24: words a 5th-class child gets in 5 seconds, read as one line: head, then the big number, then tail.
  head?: string; big?: string; tail?: string;
}
export interface VisualChip {
  key: string; dir: 'up' | 'down' | 'none'; label: string; value: string; avg: string | null; a11y: string;
  head?: string; big?: string; tail?: string;
}
export interface VisualCard {
  period: string;
  rank: { rank: number; total: number; group: string; position: number; a11y: string } | null;
  stats: VisualStat[];
  chips: VisualChip[];
  foot: string;
}

// A bottom-half stock shows the rise row only when its rise chance beats its fall chance by at least this many points
// (owner 2026-12-23; chosen from every stock-day 2016-2026, research/probability-p3/row-choice.md).
export const PROFIT_OVERRIDE_PTS = 7;

const SHORT_PERIOD: Record<ProbabilityRow['timeframe'], string> = { short: 'Next 2 weeks', medium: 'Next 1.5 months', long: 'Next 6 months' };

function shortGroup(g: number): string {
  const n = groupName(g).replace(/^the /, '');
  return n.charAt(0).toUpperCase() + n.slice(1).replace('the middle', 'middle');
}

export function visualFor(row: ProbabilityRow, asOf?: string | null): VisualCard {
  const period = PERIOD_WORDS[row.timeframe];
  const stats: VisualStat[] = [];
  const chips: VisualChip[] = [];
  if (row.mv_up_pct != null && row.mv_dn_pct != null) {
    const conf = row.mv_conf ?? 60;
    const scale = { short: 10, medium: 20, long: 40 }[row.timeframe];        // bar full at this move size (%)
    const acc = (c: number | null | undefined, lo: number | null | undefined, hi: number | null | undefined) =>
      c != null ? { cameTrue: c, lowestYear: lo ?? null, highestYear: hi ?? null } : null;
    const sentence = (dir: 'rose' | 'fell', x: number, c: number | null | undefined) =>
      `In ${conf} of 100 similar past cases the price ${dir} at least ${pct(x)} at some point in ${period}.`
      + (c != null ? ` When the model said this before, it came true ${c} times in 100.` : '');   // no single-year range (owner 2026-12-24)
    stats.push({ key: 'move_up', label: 'Rose at some point', value: conf, valueText: `+${pct(row.mv_up_pct)}`, barPct: (100 * row.mv_up_pct) / scale,
      avg: null, higherIsBetter: true,
      accuracy: acc(row.mv_up_came_true, row.mv_up_lowest_year, row.mv_up_highest_year),
      a11y: sentence('rose', row.mv_up_pct, row.mv_up_came_true) });
    stats.push({ key: 'move_dn', label: 'Fell at some point', value: conf, valueText: `−${pct(row.mv_dn_pct)}`, barPct: (100 * row.mv_dn_pct) / scale,
      avg: null, higherIsBetter: false,
      accuracy: acc(row.mv_dn_came_true, row.mv_dn_lowest_year, row.mv_dn_highest_year),
      a11y: sentence('fell', row.mv_dn_pct, row.mv_dn_came_true) });
    // Owner 2026-12-23: show only ONE of the two rows. The rank decides (top half of the day's stocks: rise; bottom half:
    // fall), with ONE override, chosen from every stock-day 2016-2026: a bottom-half stock whose rise chance (past
    // accuracy) is at least PROFIT_OVERRIDE_PTS above its fall chance shows the rise (right 54-58 in 100). The reverse
    // override was wrong 52-67 times in 100 at every gap, so a top-half stock always shows the rise.
    const up = stats[stats.length - 2], dn = stats[stats.length - 1];
    const upC = up.accuracy?.cameTrue, dnC = dn.accuracy?.cameTrue;
    const lowerHalf = row.score_rank != null && row.rank_total != null && row.score_rank > row.rank_total / 2;
    const lossMoreLikely = lowerHalf && !(upC != null && dnC != null && upC - dnC >= PROFIT_OVERRIDE_PTS);
    stats.splice(stats.length - 2, 2, lossMoreLikely ? dn : up);
  } else if (row.tup_n != null && row.tdn_n != null && row.touch_pct) {
    const x = `${Math.round(row.touch_pct * 100)}%`;
    const acc = (c: number | null | undefined, lo: number | null | undefined, hi: number | null | undefined) =>
      c != null ? { cameTrue: c, lowestYear: lo ?? null, highestYear: hi ?? null } : null;
    stats.push({ key: 'touch_up', label: `Rose ${x}+ at some point`, value: row.tup_n, avg: null, higherIsBetter: true,
      accuracy: acc(row.tup_came_true, row.tup_lowest_year, row.tup_highest_year),
      a11y: `In similar past situations the price rose ${x} or more at some point in ${period}, ${row.tup_n} times in 100.`
        + (row.tup_came_true != null ? ` When the model said this before, it came true ${row.tup_came_true} times in 100.` : '') });
    stats.push({ key: 'touch_dn', label: `Fell ${x}+ at some point`, value: row.tdn_n, avg: null, higherIsBetter: false,
      accuracy: acc(row.tdn_came_true, row.tdn_lowest_year, row.tdn_highest_year),
      a11y: `In similar past situations the price fell ${x} or more at some point in ${period}, ${row.tdn_n} times in 100.`
        + (row.tdn_came_true != null ? ` When the model said this before, it came true ${row.tdn_came_true} times in 100.` : '') });
  } else if (row.dir_n != null && row.dir_shown) {
    const up = row.dir_shown === 'up';
    const label = up ? 'Went up' : 'Went down';
    const acc = row.dir_came_true != null
      ? { cameTrue: row.dir_came_true, lowestYear: row.dir_lowest_year ?? null, highestYear: row.dir_highest_year ?? null } : null;
    stats.push({ key: 'updown', label, value: row.dir_n, avg: null, higherIsBetter: up, accuracy: acc,
      a11y: `In similar past situations it ${up ? 'went up' : 'went down'} ${row.dir_n} times in 100 over ${period}.`
        + (acc ? ` When the model said this before, it came true ${acc.cameTrue} times in 100.` : '') });
  } else if (row.went_up != null) {
    const up = row.went_up >= 50;
    const value = up ? row.went_up : 100 - row.went_up;
    const avgV = row.went_up_avg != null ? (up ? row.went_up_avg : 100 - row.went_up_avg) : null;
    stats.push({ key: 'updown', label: up ? 'Went up' : 'Went down', value, avg: avgV, higherIsBetter: up,
      a11y: `${up ? 'Went up' : 'Went down'} ${value} times in 100 similar past cases over ${period}${avgV != null ? `; average stock ${avgV}` : ''}.` });
  }
  // Owner 2026-12-23: like the profit / loss row, each comparison shows its more telling side: a stock at or above the
  // average stock shows how often it did BETTER; one below average shows how often it did WORSE (100 - N, against the
  // average stock's 100 - M). Same past cases, so nothing new is claimed.
  const side = (n: number, avgN: number | null | undefined, better: string, worse: string, sayBetter: string, sayWorse: string, key: string) => {
    const ref = avgN ?? 50;
    if (n >= ref) {
      return { key, label: better, value: n, avg: avgN ?? null, higherIsBetter: true,
        a11y: `${sayBetter} ${n} times in 100 similar past cases${avgN != null ? `; average stock ${avgN}` : ''}.` };
    }
    return { key, label: worse, value: 100 - n, avg: avgN != null ? 100 - avgN : null, higherIsBetter: false,
      a11y: `${sayWorse} ${100 - n} times in 100 similar past cases${avgN != null ? `; average stock ${100 - avgN}` : ''}.` };
  };
  stats.push(side(row.beats_most, row.beats_most_avg, 'Beat most stocks', 'Did worse than most stocks',
    'Did better than most stocks', 'Did worse than most stocks', 'most'));
  if (row.beat_nifty != null) {
    stats.push(side(row.beat_nifty, row.beat_nifty_avg, 'Beat Nifty 50', 'Did worse than Nifty 50',
      'Beat the Nifty 50', 'Did worse than the Nifty 50', 'nifty'));
  } else if (row.nifty_group != null || row.nifty_fifth) {
    const where = row.nifty_group != null ? shortGroup(row.nifty_group) : fifthName(row.nifty_fifth).replace(/^the /, '');
    chips.push({ key: 'nifty', dir: 'none', label: 'Vs Nifty 50', value: where, avg: null, a11y: `Against the Nifty 50 it ranks in ${where.toLowerCase()} of stocks.` });
  }
  if (row.tup_n == null && row.mv_up_pct == null && row.went_up != null && row.went_up >= 50 && row.went_up_big != null && row.usual_move_pct != null) {
    chips.push({ key: 'big', dir: 'up', label: `Rose over ${pct(row.usual_move_pct)}`, value: `${row.went_up_big}/100`,
      avg: row.went_up_big_avg != null ? `${row.went_up_big_avg}` : null,
      a11y: `Went up by more than ${pct(row.usual_move_pct)}, its usual move, ${row.went_up_big} times in 100${row.went_up_big_avg != null ? `; average stock ${row.went_up_big_avg}` : ''}.` });
  }
  if (row.usual_loss_pct != null) {
    chips.push({ key: 'loss', dir: 'down', label: 'Usual loss', value: pct(row.usual_loss_pct),
      avg: row.usual_loss_avg_pct != null ? pct(row.usual_loss_avg_pct) : null,
      a11y: `When it fell, the usual loss was about ${pct(row.usual_loss_pct)}${row.usual_loss_avg_pct != null ? `; average stock ${pct(row.usual_loss_avg_pct)}` : ''}.` });
  }
  let rank: VisualCard['rank'] = null;
  if (row.score_rank != null && row.rank_total != null && row.rank_total > 0) {
    const group = row.score_group != null ? shortGroup(row.score_group) : fifthName(row.score_fifth).replace(/^the /, '');
    rank = { rank: row.score_rank, total: row.rank_total, group,
      position: row.rank_total > 1 ? 1 - (row.score_rank - 1) / (row.rank_total - 1) : 1,
      a11y: `Ranked ${ordinal(row.score_rank)} of ${formatCount(row.rank_total)} stocks today, ${group.toLowerCase()}.` };
  }
  plainWords(row, stats, chips);
  const foot = ['Live trial', 'Low confidence', row.limited_history ? 'Limited history' : '', 'Not a recommendation', asOf ?? '']
    .filter(Boolean).join(' · ');
  return { period: SHORT_PERIOD[row.timeframe], rank, stats, chips, foot };
}

// ---- Plain words (owner 2026-12-24: "a new guy wonders what 58 in 100 or +3.1% means; a 5th standard kid should get it in
// 5 seconds"). Every number on the card is said as part of a short sentence; nothing new is computed.
export const WITHIN: Record<ProbabilityRow['timeframe'], string> = {
  short: 'within 2 weeks', medium: 'within 1.5 months', long: 'within 6 months',
};
export const INTRO = 'When stocks looked like this before, here is what happened next.';
export const rightLine = (cameTrue: number) => `When we showed this before, it was right ${cameTrue} of 100 times.`;
export const rankLine = (rank: number, total: number, group: string) =>
  `Rank today: ${formatCount(rank)} of ${formatCount(total)} stocks (${group.toLowerCase()})`;

function plainWords(row: ProbabilityRow, stats: VisualStat[], chips: VisualChip[]): void {
  const within = WITHIN[row.timeframe];
  for (const st of stats) {
    const up = st.higherIsBetter;
    if (st.key === 'move_up' || st.key === 'move_dn') {
      Object.assign(st, { head: up ? 'The price went up at least' : 'The price went down at least', big: st.valueText, tail: `at some time ${within}` });
    } else if (st.key === 'touch_up' || st.key === 'touch_dn') {
      const x = row.touch_pct ? `${Math.round(row.touch_pct * 100)}%` : '';
      Object.assign(st, { head: `The price went ${up ? 'up' : 'down'} ${x} or more`, big: `${st.value} of 100`, tail: `times, ${within}` });
    } else if (st.key === 'updown') {
      Object.assign(st, { head: `The price ended ${up ? 'higher' : 'lower'}`, big: `${st.value} of 100`, tail: `times, after ${PERIOD_WORDS[row.timeframe].replace(/^the next /, '')}` });
    } else if (st.key === 'most') {
      Object.assign(st, { head: up ? 'Did better than most stocks' : 'Did worse than most stocks', big: `${st.value} of 100`, tail: st.avg != null ? `times · usual stock: ${st.avg}` : 'times' });
    } else if (st.key === 'nifty') {
      Object.assign(st, { head: up ? 'Did better than the Nifty 50' : 'Did worse than the Nifty 50', big: `${st.value} of 100`, tail: st.avg != null ? `times · usual stock: ${st.avg}` : 'times' });
    }
  }
  for (const c of chips) {
    if (c.key === 'loss') Object.assign(c, { head: 'When it fell, it usually fell', big: c.value, tail: c.avg ? `Usual stock: ${c.avg}` : '' });
    else if (c.key === 'big') Object.assign(c, { head: `Went up more than ${c.label.replace(/^Rose over /, '')}`, big: `${c.value.replace('/100', '')} of 100 times`, tail: c.avg ? `Usual stock: ${c.avg}` : '' });
    else if (c.key === 'nifty') Object.assign(c, { head: 'Against the Nifty 50, it sits in', big: c.value.toLowerCase(), tail: 'of stocks' });
  }
}
