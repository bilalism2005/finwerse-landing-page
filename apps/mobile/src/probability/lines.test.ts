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
