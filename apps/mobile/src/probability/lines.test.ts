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

import { visualFor, CARD_TITLE, accuracyLine, rankLine, moveLinesFor, liveNowLine, liveDistance, liveErrorText, parseLivePrice,
  LIVE_BUTTON, LIVE_STALE, PAST_ACCURACY } from './lines.ts';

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

// ---- Rule 72 (owner 2027-01-02): both move lines, as price levels, with the live price on tap.
const mvRow: ProbabilityRow = { ...grouped, timeframe: 'short', mv_conf: 60, mv_up_pct: 4.2, mv_up_came_true: 58, mv_up_lowest_year: 38, mv_up_highest_year: 72,
  mv_dn_pct: 3.7, mv_dn_came_true: 57, mv_dn_lowest_year: 31, mv_dn_highest_year: 83, mv_up_price: 1286.4, mv_dn_price: 1188.85 };
const mvBase = { base_close: 1234.55, base_date: '2027-01-01' };

test('rule 72: both tiles, rise first, with the level, the rupee and percent change and each side\'s own accuracy', () => {
  const m = moveLinesFor(mvRow, mvBase)!;
  assert.equal(m.baseLine, 'From \u20B91,234.55 (close on 1 Jan 2027)');
  assert.deepEqual([m.rise.label, m.rise.big, m.rise.change, m.rise.cameTrue, m.rise.accuracy],
    ['\u25B2 Rose to', '\u20B91,286.40', '+\u20B951.85 \u00B7 +4.2%', 58, '58 in 100']);
  assert.deepEqual([m.fall.label, m.fall.big, m.fall.change, m.fall.cameTrue, m.fall.accuracy],
    ['\u25BC Fell to', '\u20B91,188.85', '\u2212\u20B945.70 \u00B7 \u22123.7%', 57, '57 in 100']);
  assert.equal(PAST_ACCURACY, 'Past accuracy');
  assert.equal(m.shared, 'In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen.');
  assert.deepEqual(m.levels, { base: 1234.55, up: 1286.4, dn: 1188.85 });
  assert.equal(m.a11y, 'Next 2 weeks, from 1,234 rupees 55 paise, the close on 1 Jan 2027. In 60 of 100 similar past cases the price rose to at least '
    + '1,286 rupees 40 paise, up 4.2 percent, and fell to 1,188 rupees 85 paise or lower, down 3.7 percent, at some point. Both can happen. '
    + 'Past accuracy: the rise reading was right 58 of 100 times, the fall reading 57 of 100 times.');
  // the move rows never appear among the stats any more, so there is no side choice and no "Shown because" line
  const v = visualFor(mvRow);
  assert.ok(!v.stats.some((s) => s.key.startsWith('move') || s.key.startsWith('touch') || s.key === 'updown'));
  const all = [m.baseLine, m.rise.label, m.rise.big, m.rise.change, m.fall.label, m.fall.big, m.fall.change, m.shared, m.a11y].join(' ');
  assert.ok(!BANNED.test(all) && !/Shown because|target|stop|chance|probab/i.test(all), all);
});

test('rule 72: every period shows both sides the same way, whatever the rank or accuracies', () => {
  for (const timeframe of ['short', 'medium', 'long'] as const) {
    for (const r of [{ score_rank: 1, mv_up_came_true: 40, mv_dn_came_true: 70 }, { score_rank: 2000, mv_up_came_true: 70, mv_dn_came_true: 40 }]) {
      const m = moveLinesFor({ ...mvRow, timeframe, ...r }, mvBase)!;
      assert.deepEqual([m.rise.label, m.fall.label], ['\u25B2 Rose to', '\u25BC Fell to']);
      assert.deepEqual([m.rise.cameTrue, m.fall.cameTrue], [r.mv_up_came_true, r.mv_dn_came_true]);
    }
  }
  assert.match(moveLinesFor({ ...mvRow, timeframe: 'long' }, mvBase)!.a11y, /^Next 6 months, from/);
});

test('rule 72: one decimal always, a zero fall has no sign, a null accuracy hides that side\'s ring', () => {
  const m = moveLinesFor({ ...mvRow, mv_up_pct: 4, mv_dn_pct: 0, mv_up_price: 104, mv_dn_price: 100, mv_dn_came_true: null }, { base_close: 100, base_date: '2026-12-31' })!;
  assert.equal(m.baseLine, 'From \u20B9100.00 (close on 31 Dec 2026)');
  assert.deepEqual([m.rise.big, m.rise.change], ['\u20B9104.00', '+\u20B94.00 \u00B7 +4.0%']);
  assert.deepEqual([m.fall.big, m.fall.change, m.fall.cameTrue, m.fall.accuracy], ['\u20B9100.00', '\u20B90.00 \u00B7 0.0%', null, null]);
  assert.match(m.a11y, /from 100 rupees, the close on 31 Dec 2026\./);
  assert.match(m.a11y, /Past accuracy: the rise reading was right 58 of 100 times\.$/);
  const none = moveLinesFor({ ...mvRow, mv_up_came_true: null, mv_dn_came_true: null }, mvBase)!;
  assert.ok(!/Past accuracy/.test(none.a11y));
  // Indian grouping above a lakh
  assert.equal(moveLinesFor({ ...mvRow, mv_up_price: 1234567.85 }, { base_close: 1200000, base_date: '2027-01-01' })!.rise.big, '\u20B912,34,567.85');
});

test('rule 72: no base price (or an older API without levels) shows percentages only and no base line', () => {
  for (const [row, base] of [[mvRow, { base_close: null, base_date: null }], [{ ...mvRow, mv_up_price: undefined, mv_dn_price: undefined }, mvBase],
    [mvRow, {}]] as const) {
    const m = moveLinesFor(row as ProbabilityRow, base)!;
    assert.equal(m.baseLine, null);
    assert.deepEqual([m.rise.big, m.rise.change, m.fall.big, m.fall.change], ['+4.2%', null, '\u22123.7%', null]);
    assert.equal(m.levels, null);
    assert.equal(m.shared, 'In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen.');
    assert.equal(m.a11y, 'Next 2 weeks. In 60 of 100 similar past cases the price rose at least 4.2 percent and fell at least 3.7 percent at some point. '
      + 'Both can happen. Past accuracy: the rise reading was right 58 of 100 times, the fall reading 57 of 100 times.');
  }
});

test('rule 72: older rows without move numbers keep the touch and went-up fallbacks unchanged', () => {
  assert.equal(moveLinesFor(grouped, mvBase), null);
  const touch = visualFor({ ...grouped, touch_pct: 0.05, tup_n: 68, tup_came_true: 71, tdn_n: 25, tdn_came_true: 27 });
  assert.deepEqual(touch.stats.slice(0, 2).map((s) => s.label), ['Rose 5%+ at some point', 'Fell 5%+ at some point']);
  assert.equal(visualFor(grouped).stats[0].label, 'Went up');
});

test('rule 72: "Now" line with the IST time, market closed, and the date when it is not today', () => {
  const now = new Date('2027-01-02T08:40:00Z');            // 2:10 PM IST on 2 Jan
  assert.equal(liveNowLine({ price: 1250.1, as_of: '2027-01-02T14:05:12+05:30', market_open: true }, now), 'Now \u20B91,250.10 (2:05 PM)');
  assert.equal(liveNowLine({ price: 1250.1, as_of: '2027-01-02T15:29:59+05:30', market_open: false }, now), 'Now \u20B91,250.10 (3:29 PM, market closed)');
  assert.equal(liveNowLine({ price: 1250.1, as_of: '2026-12-31T15:29:00+05:30', market_open: false }, now), 'Now \u20B91,250.10 (31 Dec, 3:29 PM, market closed)');
  assert.equal(liveNowLine({ price: 98, as_of: '2027-01-02T04:05:00Z', market_open: true }, now), 'Now \u20B998.00 (9:35 AM)');
  // 6:45 PM UTC on 1 Jan is already 2 Jan in IST: still "today"
  assert.equal(liveNowLine({ price: 98, as_of: '2027-01-01T18:45:00Z', market_open: false }, now), 'Now \u20B998.00 (12:15 AM, market closed)');
  assert.equal(liveNowLine({ price: 98, as_of: 'not a date', market_open: false }, now), 'Now \u20B998.00');
});

test('rule 72: distances are level minus live and live minus fall level, to the paisa; equal counts as "Already"', () => {
  const lv = { base: 1234.55, up: 1286.4, dn: 1188.85 };
  assert.deepEqual(liveDistance(1250.1, lv), { text: '\u20B936.30 below the rise level \u00B7 \u20B961.25 above the fall level', stale: false });
  assert.equal(liveDistance(1286.4, lv).text, 'Already above the rise level today \u00B7 \u20B997.55 above the fall level');
  assert.equal(liveDistance(1290, lv).text, 'Already above the rise level today \u00B7 \u20B9101.15 above the fall level');
  assert.equal(liveDistance(1188.85, lv).text, '\u20B997.55 below the rise level \u00B7 Already below the fall level today');
  assert.equal(liveDistance(1100.2, lv).text, '\u20B9186.20 below the rise level \u00B7 Already below the fall level today');
  // float noise never shows: sums stay exact in paise
  assert.equal(liveDistance(100.3, { base: 100, up: 100.6, dn: 99.95 }).text, '\u20B90.30 below the rise level \u00B7 \u20B90.35 above the fall level');
});

test('rule 72: a live price outside 0.6x-1.6x of the base close hides the distances and says the levels may be out of date', () => {
  const lv = { base: 1000, up: 1050, dn: 950 };
  for (const p of [599.95, 1600.05, 300]) assert.deepEqual(liveDistance(p, lv), { text: null, stale: true });
  for (const p of [600, 1600]) assert.equal(liveDistance(p, lv).stale, false);
  assert.equal(LIVE_STALE, 'The saved levels may be out of date.');
  assert.deepEqual(liveDistance(1000, null), { text: null, stale: false });
});

test('rule 72: button words and error sentences per status', () => {
  assert.deepEqual(LIVE_BUTTON, { idle: 'Check the live price', busy: 'Checking the live price\u2026', again: 'Check again' });
  assert.equal(liveErrorText(429), 'Too many checks. Please try again in a minute.');
  for (const s of [503, null, 500, 404, 401]) assert.equal(liveErrorText(s), 'Live price is not available right now.');
});

test('rule 72: the live-price answer is checked before it is shown', () => {
  assert.deepEqual(parseLivePrice({ symbol: 'RELIANCE', price: 1250.1, as_of: '2027-01-02T14:05:12+05:30', market_open: true, source: 'live:angel_one' }),
    { price: 1250.1, as_of: '2027-01-02T14:05:12+05:30', market_open: true });
  for (const bad of [null, {}, { price: '1250', as_of: 'x', market_open: true }, { price: 0, as_of: 'x', market_open: true },
    { price: Number.NaN, as_of: 'x', market_open: true }, { price: 10, as_of: 5, market_open: true }]) assert.equal(parseLivePrice(bad), null);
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
  assert.ok(!v.stats.some((s) => s.key.startsWith('move')));
  assert.equal(accuracyLine(58), 'Accuracy 58%');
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
