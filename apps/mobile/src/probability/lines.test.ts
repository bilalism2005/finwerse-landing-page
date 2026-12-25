// Run from apps/mobile: node --test src/probability/lines.test.ts   (npm run test:probability)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cardFor, fifthName, groupName, ordinal } from './lines.ts';
import type { ProbabilityRow } from './lines.ts';

const base: ProbabilityRow = {
  timeframe: 'short', horizon_days: 10, model_score: 54.9, score_fifth: 5, beats_most: 56, nifty_fifth: 5, beat_nifty: 47,
  beat_nifty_avg: 43, went_up: 54, went_up_big: 19, fell_big: 12, usual_move_pct: 6.3, usual_loss_pct: 3.5,
  confidence: 'low', shadow: true, limited_history: false,
};
const BANNED = /\b(buy|sell|avoid|invest|investing|recommend(ed|s)? to)\b/i;

test('Short card: beats most, Nifty rank with numbers, went up with usual move and loss (Reliance, 21 Dec)', () => {
  const c = cardFor(base);
  assert.equal(c.lines[0].title, 'Did better than most stocks: 56 times in 100');
  assert.equal(c.lines[1].title, 'Against the Nifty 50: the top fifth');
  assert.match(c.lines[1].detail!, /about 47 times in 100\. The average stock did it 43 times\./);
  assert.equal(c.lines[2].title, 'Went up: 54 times in 100');
  assert.match(c.lines[2].detail!, /more than 6\.3% .* 19 times in 100\. When it fell, the usual loss was about 3\.5%\./);
  assert.match(c.place, /top fifth/);
  assert.match(c.note, /Live trial/);
  assert.match(c.note, /Not a recommendation/);
});

test('falling more likely shows the fall line instead, never both', () => {
  const c = cardFor({ ...base, went_up: 45, score_fifth: 1 });
  assert.equal(c.lines[2].title, 'Went down: 55 times in 100');
  assert.match(c.lines[2].detail!, /Fell by more than 6\.3% .* 12 times in 100/);
  assert.equal(c.lines.filter((l) => /Went up/.test(l.title)).length, 0);
  assert.equal(cardFor({ ...base, went_up: 50 }).lines[2].title, 'Went up: 50 times in 100');
});

test('Long card: rank only against the Nifty, no up/down number', () => {
  const c = cardFor({ ...base, timeframe: 'long', beat_nifty: null, beat_nifty_avg: null, went_up: null, went_up_big: null, fell_big: null, usual_move_pct: null, usual_loss_pct: null });
  assert.equal(c.lines.length, 2);
  assert.equal(c.lines[1].detail, undefined);
  assert.match(c.heading, /next 6 months/);
});

test('fifths in words, limited history note, and no advice words anywhere', () => {
  assert.equal(fifthName(1), 'the bottom fifth');
  assert.equal(fifthName(3), 'the middle fifth');
  assert.match(cardFor({ ...base, limited_history: true }).note, /Limited history/);
  for (const r of [base, { ...base, went_up: 40 }, { ...base, timeframe: 'medium' as const }]) {
    const c = cardFor(r);
    const all = [c.heading, c.place, c.note, ...c.lines.flatMap((l) => [l.title, l.detail ?? ''])].join(' ');
    assert.ok(!BANNED.test(all), all);
  }
});

const grouped: ProbabilityRow = {
  ...base, beats_most: 58, beat_nifty: 48, went_up: 55, went_up_big: 20, usual_loss_pct: 3.2, fell_big: null,
  score_rank: 37, rank_total: 2014, score_group: 11, nifty_group: 12, beats_most_avg: 50, went_up_avg: 50,
  went_up_big_avg: 16, usual_loss_avg_pct: 4.3,
};

test('rule 65: rank first, finer group, and the average stock next to every number', () => {
  const c = cardFor(grouped);
  assert.equal(c.place, 'Ranked 37th of 2,014 stocks today (the top 2%)');
  assert.equal(c.lines[0].title, 'Did better than most stocks: 58 times in 100 (average stock: 50)');
  assert.equal(c.lines[1].title, 'Beat the Nifty 50: 48 times in 100 (average stock: 43)');
  assert.match(c.lines[1].detail!, /the top 1% of stocks/);
  assert.equal(c.lines[2].title, 'Went up: 55 times in 100 (average stock: 50)');
  assert.match(c.lines[2].detail!, /20 times in 100 \(average stock: 16\)\. When it fell, the usual loss was about 3\.2% \(average stock: 4\.3%\)\./);
});

test('rule 65: bottom group shows the fall line with its baseline and no "fell more than usual" line', () => {
  const c = cardFor({ ...grouped, went_up: 39, score_rank: 2001, score_group: 0, usual_loss_pct: 6.6 });
  assert.equal(c.place, 'Ranked 2,001st of 2,014 stocks today (the bottom 1%)');
  assert.equal(c.lines[2].title, 'Went down: 61 times in 100 (average stock: 50)');
  assert.equal(c.lines[2].detail, 'When it fell, the usual loss was about 6.6% (average stock: 4.3%).');
  assert.equal(groupName(6), 'the middle');
  assert.equal(ordinal(11), '11th');
  assert.equal(ordinal(22), '22nd');
  const all = [c.heading, c.place, c.note, ...c.lines.flatMap((l) => [l.title, l.detail ?? ''])].join(' ');
  assert.ok(!BANNED.test(all), all);
});

import { visualFor, CARD_TITLE, accuracyLine, rankLine } from './lines.ts';

test('visual card: big rank, three short stats with averages, two chips, one-line footer', () => {
  const v = visualFor(grouped, '22 Dec 2026');
  assert.equal(v.period, 'Next 2 weeks');
  assert.deepEqual([v.rank!.rank, v.rank!.total, v.rank!.group], [37, 2014, 'Top 2%']);
  assert.ok(v.rank!.position > 0.98 && v.rank!.position <= 1);
  assert.deepEqual(v.stats.map((s) => [s.label, s.value, s.avg]), [['Went up', 55, 50], ['Beat most stocks', 58, 50], ['Beat Nifty 50', 48, 43]]);
  assert.deepEqual(v.chips.map((c) => c.key), ['big', 'loss']);
  assert.equal(v.foot, 'Test version · Not advice · 22 Dec 2026');
  for (const s of v.stats) assert.ok(s.a11y.length > 20);
});

test('visual card: falling side flips to "Went down" (higher is worse) and shows no big-rise chip', () => {
  const v = visualFor({ ...grouped, went_up: 39, score_rank: 2001, score_group: 0, usual_loss_pct: 6.6 });
  assert.deepEqual([v.stats[0].label, v.stats[0].value, v.stats[0].avg, v.stats[0].higherIsBetter], ['Went down', 61, 50, false]);
  assert.deepEqual(v.chips.map((c) => c.key), ['loss']);
  assert.equal(v.rank!.group, 'Bottom 1%');
});

test('visual card: Long has one stat and the Nifty place as a chip; no advice words anywhere', () => {
  const v = visualFor({ ...grouped, timeframe: 'long', beat_nifty: null, beat_nifty_avg: null, went_up: null, went_up_big: null, usual_move_pct: null, usual_loss_pct: null, nifty_group: 6 });
  assert.deepEqual(v.stats.map((s) => s.key), ['most']);
  assert.deepEqual(v.chips.map((c) => [c.label, c.value]), [['Vs Nifty 50', 'Middle']]);
  const all = [v.period, v.foot, v.rank!.a11y, ...v.stats.flatMap((s) => [s.label, s.a11y]), ...v.chips.flatMap((c) => [c.label, c.value, c.a11y])].join(' ');
  assert.ok(!BANNED.test(all), all);
});

test('rule 69: the direct model\'s more probable direction is shown with its past accuracy, for every timeframe', () => {
  const up = visualFor({ ...grouped, dir_shown: 'up', dir_n: 72, up_model: 72, down_model: 30, dir_came_true: 67, dir_cases: 30000, dir_lowest_year: 33, dir_highest_year: 89 });
  assert.deepEqual([up.stats[0].label, up.stats[0].value, up.stats[0].accuracy?.cameTrue], ['Went up', 72, 67]);
  assert.match(up.stats[0].a11y, /it was right 67 of 100 times\.$/);
  const dn = visualFor({ ...grouped, timeframe: 'long', went_up: null, dir_shown: 'down', dir_n: 58, up_model: 44, down_model: 58, dir_came_true: 52 });
  assert.deepEqual([dn.stats[0].label, dn.stats[0].value, dn.stats[0].higherIsBetter], ['Went down', 58, false]);
  const all = [up, dn].flatMap((v) => v.stats.map((s) => s.a11y)).join(' ');
  assert.ok(!BANNED.test(all), all);
});

test('rule 70: rose / fell X% at some point replace the went up / went down row, each with its past accuracy', () => {
  const v = visualFor({ ...grouped, dir_shown: 'up', dir_n: 72, touch_pct: 0.05, tup_n: 68, tup_came_true: 71, tup_lowest_year: 55, tup_highest_year: 80,
    tdn_n: 25, tdn_came_true: 27, tdn_lowest_year: 18, tdn_highest_year: 39 });
  assert.deepEqual(v.stats.slice(0, 2).map((s) => [s.label, s.value, s.accuracy?.cameTrue]), [['Rose 5%+ at some point', 68, 71], ['Fell 5%+ at some point', 25, 27]]);
  assert.ok(!v.stats.some((s) => s.key === 'updown'));
  assert.ok(!v.chips.some((c) => c.key === 'big'));
  assert.match(v.stats[1].a11y, /fell 5% or more at some point in the next 2 weeks, 25 times in 100\. When we showed this before, it was right 27 of 100 times\.$/);
  const all = v.stats.map((s) => s.label + ' ' + s.a11y).join(' ');
  assert.ok(!BANNED.test(all), all);
});

test('rule 71: the biggest rise / fall reached in 60 of 100 cases replaces the touch rows, as a size with its accuracy', () => {
  const v = visualFor({ ...grouped, timeframe: 'medium', touch_pct: 0.1, tup_n: 29, tdn_n: 28, mv_conf: 60, mv_up_pct: 7.9, mv_up_came_true: 58,
    mv_up_lowest_year: 38, mv_up_highest_year: 72, mv_dn_pct: 7.0, mv_dn_came_true: 58, mv_dn_lowest_year: 34, mv_dn_highest_year: 79 });
  assert.deepEqual([v.stats[0].label, v.stats[0].valueText, v.stats[0].accuracy?.cameTrue], ['Rose at some point', '+7.9%', 58]);   // a tie shows the rise
  assert.ok(!v.stats.some((s) => s.key === 'move_dn'));
  assert.ok(!v.stats.some((s) => s.key === 'touch_up' || s.key === 'updown'));
  assert.equal(v.stats[0].barPct, 39.5);
  assert.match(v.stats[0].a11y, /In 60 of 100 similar past cases the price rose at least 7\.9% at some point in the next 1\.5 months\. When we showed this before, it was right 58 of 100 times\.$/);
  const all = v.stats.map((s) => [s.label, s.caption ?? '', s.a11y].join(' ')).join(' ');
  assert.ok(!BANNED.test(all), all);
});

test('owner 2026-12-23: one move row by rank, with a one-sided 7-point profit override for bottom-half stocks (the 2-week rule)', () => {
  const b = { ...grouped, timeframe: 'short' as const, rank_total: 2014, mv_conf: 60, mv_up_pct: 7.7, mv_dn_pct: 8.8,
    mv_up_lowest_year: 38, mv_up_highest_year: 72, mv_dn_lowest_year: 31, mv_dn_highest_year: 83 };
  const shown = (r: Partial<ProbabilityRow>) => visualFor({ ...b, ...r }).stats.filter((s) => s.key.startsWith('move')).map((s) => s.key);
  assert.deepEqual(shown({ score_rank: 100, mv_up_came_true: 64, mv_dn_came_true: 58 }), ['move_up']);    // top half: rise
  assert.deepEqual(shown({ score_rank: 100, mv_up_came_true: 50, mv_dn_came_true: 65 }), ['move_up']);    // top half: never switched to the fall
  assert.deepEqual(shown({ score_rank: 1769, mv_up_came_true: 58, mv_dn_came_true: 53 }), ['move_dn']);   // SYNCOMF: gap 5 < 7, the fall
  assert.deepEqual(shown({ score_rank: 1769, mv_up_came_true: 60, mv_dn_came_true: 53 }), ['move_up']);   // gap 7: the rise
  assert.deepEqual(shown({ score_rank: 1900, mv_up_came_true: 52, mv_dn_came_true: 58 }), ['move_dn']);
});

test('owner 2026-12-25: the side rule per period (2 weeks as before, 1.5 months 60%+ higher accuracy, 6 months top 20% rise)', () => {
  const b = { ...grouped, rank_total: 2014, mv_conf: 60, mv_up_pct: 5.7, mv_dn_pct: 4.6,
    mv_up_lowest_year: 38, mv_up_highest_year: 72, mv_dn_lowest_year: 31, mv_dn_highest_year: 83 };
  const card = (r: Partial<ProbabilityRow>) => visualFor({ ...b, ...r } as ProbabilityRow).stats.find((s) => s.key.startsWith('move'))!;
  // Reliance on 24 Dec: 2 weeks #121 rise 58 / fall 62 -> rise (top half, no top switch)
  assert.equal(card({ timeframe: 'short', score_rank: 121, mv_up_came_true: 58, mv_dn_came_true: 62 }).key, 'move_up');
  // 1.5 months #246 rise 58 / fall 65 -> fall (65 is 60%+ and higher), with the reason line
  const m = card({ timeframe: 'medium', score_rank: 246, mv_up_came_true: 58, mv_dn_came_true: 65 });
  assert.deepEqual([m.key, m.caption], ['move_dn', 'Shown because the fall reading has come true more often.']);
  // 1.5 months, neither side 60%+: the 2-week rule (top half -> rise, no line)
  const m2 = card({ timeframe: 'medium', score_rank: 246, mv_up_came_true: 55, mv_dn_came_true: 59 });
  assert.deepEqual([m2.key, m2.caption], ['move_up', undefined]);
  // 1.5 months bottom half, rise 61 / fall 57 -> rise with the reason line
  assert.equal(card({ timeframe: 'medium', score_rank: 1800, mv_up_came_true: 61, mv_dn_came_true: 57 }).caption, 'Shown because the rise reading has come true more often.');
  // 6 months #603 (not top 20%) rise 66 / fall 53 -> rise; #300 (top 20%) rise 50 / fall 60 -> rise
  assert.equal(card({ timeframe: 'long', score_rank: 603, mv_up_came_true: 66, mv_dn_came_true: 53 }).key, 'move_up');
  assert.equal(card({ timeframe: 'long', score_rank: 300, mv_up_came_true: 50, mv_dn_came_true: 60 }).key, 'move_up');
  // 6 months #603 rise 53 / fall 60 -> fall, even though in the top half (with the reason line)
  const l = card({ timeframe: 'long', score_rank: 603, mv_up_came_true: 53, mv_dn_came_true: 60 });
  assert.deepEqual([l.key, l.caption], ['move_dn', 'Shown because the fall reading has come true more often.']);
  // 6 months bottom half, a tie -> rise, "as often"
  assert.equal(card({ timeframe: 'long', score_rank: 1800, mv_up_came_true: 55, mv_dn_came_true: 55 }).caption, 'Shown because the rise reading has come true as often.');
});

test('owner 2026-12-23: beat-most and beat-Nifty show the more telling side against the average stock', () => {
  const top = visualFor({ ...grouped, beats_most: 58, beats_most_avg: 50, beat_nifty: 49, beat_nifty_avg: 45 });
  const row = (v: ReturnType<typeof visualFor>, k: string) => v.stats.find((s) => s.key === k)!;
  assert.deepEqual([row(top, 'most').label, row(top, 'most').value, row(top, 'most').avg], ['Beat most stocks', 58, 50]);
  assert.deepEqual([row(top, 'nifty').label, row(top, 'nifty').value, row(top, 'nifty').avg], ['Beat Nifty 50', 49, 45]);
  const low = visualFor({ ...grouped, beats_most: 37, beats_most_avg: 50, beat_nifty: 36, beat_nifty_avg: 45, score_rank: 2000 });
  assert.deepEqual([row(low, 'most').label, row(low, 'most').value, row(low, 'most').avg, row(low, 'most').higherIsBetter], ['Did worse than most stocks', 63, 50, false]);
  assert.deepEqual([row(low, 'nifty').label, row(low, 'nifty').value, row(low, 'nifty').avg], ['Did worse than Nifty 50', 64, 55]);
  assert.match(row(low, 'nifty').a11y, /Did worse than the Nifty 50 64 of 100 times in similar past cases; usual stock 55\./);
  const mid = visualFor({ ...grouped, beat_nifty: 45, beat_nifty_avg: 45 });
  assert.equal(row(mid, 'nifty').label, 'Beat Nifty 50');            // exactly average shows the better side
});

test('owner 2026-12-24: no "at least this much in 60 of 100 cases" line and no single-year range anywhere', () => {
  const rows: Partial<ProbabilityRow>[] = [
    { timeframe: 'medium', mv_conf: 60, mv_up_pct: 4.8, mv_up_came_true: 64, mv_up_lowest_year: 45, mv_up_highest_year: 81, mv_dn_pct: 6, mv_dn_came_true: 55, mv_dn_lowest_year: 30, mv_dn_highest_year: 70 },
    { touch_pct: 0.05, tup_n: 68, tup_came_true: 71, tup_lowest_year: 55, tup_highest_year: 80, tdn_n: 25, tdn_came_true: 27, tdn_lowest_year: 18, tdn_highest_year: 39 },
    { dir_shown: 'up', dir_n: 72, dir_came_true: 67, dir_lowest_year: 33, dir_highest_year: 89 },
  ];
  for (const r of rows) {
    const v = visualFor({ ...grouped, ...r });
    for (const st of v.stats) {
      assert.equal(st.caption, undefined);
      assert.ok(!/single years|years:|at least this much/.test(st.a11y + st.label), st.a11y);
    }
  }
});

test('owner 2026-12-24: short plain words; accuracy as a percent; "others" for the comparison', () => {
  const v = visualFor({ ...grouped, timeframe: 'short', score_rank: 15, rank_total: 2054, mv_conf: 60, mv_up_pct: 3.1, mv_up_came_true: 58, mv_dn_pct: 3, mv_dn_came_true: 50,
    beats_most: 58, beats_most_avg: 50, beat_nifty: 48, beat_nifty_avg: 43, usual_loss_pct: 3.2, usual_loss_avg_pct: 4.3 });
  const mv = v.stats[0];
  assert.deepEqual([mv.head, mv.big], ['Went up 3.1% or more', '+3.1%']);
  assert.equal(accuracyLine(mv.accuracy!.cameTrue), 'Accuracy 58%');
  const most = v.stats.find((s) => s.key === 'most')!;
  assert.deepEqual([most.head, most.big, most.tail], ['Beat most stocks', 'times out of 100', '']);
  const nifty = v.stats.find((s) => s.key === 'nifty')!;
  assert.deepEqual([nifty.head, nifty.tail], ['Beat the market (Nifty 50)', '']);
  const loss = v.chips.find((c) => c.key === 'loss')!;
  assert.deepEqual([loss.head, loss.big, loss.tail], ['If it fell: usually', '\u22123.2%', 'others \u22124.3%']);
  assert.equal(rankLine(15, 2054), '#15 of 2,054 stocks today');
  assert.equal(CARD_TITLE, 'How this stock did in times like now');
  assert.ok(!/[,.;:!?]/.test(CARD_TITLE));
  const all = [CARD_TITLE, v.foot, ...v.stats.flatMap((s) => [s.head, s.big, s.tail]), ...v.chips.flatMap((c) => [c.head, c.big, c.tail])].join(' ');
  assert.ok(!BANNED.test(all), all);
});
