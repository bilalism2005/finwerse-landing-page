import { test } from 'node:test';
import assert from 'node:assert/strict';
import { getBand } from '../theme/score-band.ts';
import { BAND_CUTOFFS, HORIZON_CONTEXT, SCORE_TIP, centreBar, periodSegments, periodWithRange } from './homeCopy.ts';

test('a score of 0 shows an empty bar', () => {
  assert.deepEqual(centreBar(0), { left: 50, width: 0, band: 'red' });
});

test('+50 fills a quarter of the track right of centre, Okayish', () => {
  assert.deepEqual(centreBar(50), { left: 50, width: 25, band: 'amber' });
});

test('-50 fills a quarter of the track left of centre, Weak', () => {
  assert.deepEqual(centreBar(-50), { left: 25, width: 25, band: 'red' });
});

test('bar is clamped to the track and banded on the rounded score', () => {
  assert.deepEqual(centreBar(140), { left: 50, width: 50, band: 'green' });
  assert.deepEqual(centreBar(-140), { left: 0, width: 50, band: 'red' });
  assert.equal(centreBar(65.6)?.band, 'green');
  assert.equal(centreBar(39.4)?.band, 'red');
  assert.equal(centreBar(null), null);
  assert.equal(centreBar(NaN), null);
});

test('tip text matches getBand cut-offs exactly', () => {
  assert.equal(
    SCORE_TIP,
    'Scores go from -100 to 100. Strong (green) is 66 or more. Okayish (amber) is 40 to 65. Weak (red) is under 40.',
  );
  assert.equal(getBand(BAND_CUTOFFS.strongFrom), 'green');
  assert.equal(getBand(BAND_CUTOFFS.strongFrom - 1), 'amber');
  assert.equal(getBand(BAND_CUTOFFS.okayishFrom), 'amber');
  assert.equal(getBand(BAND_CUTOFFS.okayishFrom - 1), 'red');
});

test('context lines make no claim about the day', () => {
  for (const line of Object.values(HORIZON_CONTEXT)) {
    assert.doesNotMatch(line, /this week|today|strongest/i);
  }
});

test('segments carry the ranges and spoken labels', () => {
  assert.deepEqual(periodSegments().map((s) => s.sublabel), ['7-30 days', '1-4 months', '4-12 months']);
  assert.equal(periodSegments()[0].accessibilityLabel, 'Short, 7 to 30 days');
  assert.equal(periodWithRange('medium'), 'Medium (1-4 months)');
});
