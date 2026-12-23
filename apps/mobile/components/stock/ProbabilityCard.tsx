// The new probability scores on the stock screen (spec/capabilities/probability-scores.md rules 62 and 65).
// Owner 2026-12-24: this card sits at the TOP of the stock screen, carries its own Short / Medium / Long tabs and is drawn
// visual-first: a big rank with a filled where-it-sits bar, one tinted "move" tile with a ring for how often that reading
// came true, and two ring tiles for beating most stocks and the Nifty 50 (a tick marks the average stock). No "at least
// this much in 60 of 100 cases" line and no single-year range anywhere. Every element keeps its full plain-language
// sentence as its accessibility label (platform rule 4). Data and words come from src/probability/lines.ts (tested).
import { useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { getStockProbability } from '../../src/api/stockService';
import { useCached } from '../../src/cache/cache';
import { visualFor } from '../../src/probability/lines';
import type { VisualStat } from '../../src/probability/lines';
import { formatAsOf } from '../../src/chat/format';
import { formatCount } from '../../src/format/money';
import type { ThemeTokens } from '../../src/theme/tokens';
import type { Timeframe } from '../../src/store';
import { AnimatedBar } from '../ui/AnimatedBar';
import { Ring } from '../ui/Ring';
import { SegmentedControl } from '../ui/SegmentedControl';

const TABS: { value: Timeframe; label: string }[] = [
  { value: 'short', label: 'Short' }, { value: 'medium', label: 'Medium' }, { value: 'long', label: 'Long' },
];

/** Good / bad / neutral colour of a stat, against the average stock (or, for a move row, by its direction). */
function toneOf(st: VisualStat, t: ThemeTokens): string {
  if (st.valueText) return st.higherIsBetter ? t.positive : t.negative;
  const diff = st.avg != null ? st.value - st.avg : st.accuracy ? (st.value >= 60 ? (st.higherIsBetter ? 2 : -2) : 0) : 0;
  const good = st.higherIsBetter ? diff >= 2 : diff <= -2;
  const bad = st.higherIsBetter ? diff <= -2 : diff >= 2;
  return good ? t.positive : bad ? t.negative : t.accent;
}

/** A translucent version of a #rrggbb token for tinted tiles. */
const tint = (hex: string, alpha: string) => (/^#[0-9a-f]{6}$/i.test(hex) ? `${hex}${alpha}` : hex);

export function ProbabilityCard({ symbol, initialTimeframe, tokens }: { symbol: string; initialTimeframe: Timeframe; tokens: ThemeTokens }) {
  const [timeframe, setTimeframe] = useState<Timeframe>(initialTimeframe);
  // Shown at once from the saved copy, and checked with the server on every open (a cheap 304 when unchanged). The key
  // carries the row layout version: an app update never shows a copy saved in an older layout.
  const q = useCached(`prob:v4:${symbol.toUpperCase()}`, () => getStockProbability(symbol), 0);
  const row = q.data?.timeframes.find((t) => t.timeframe === timeframe);
  if (!q.data?.timeframes.length) return null;     // no rows yet for this stock, or still loading: the card is simply not shown
  const s = styles(tokens);
  const v = row ? visualFor(row, q.data?.score_date ? formatAsOf(q.data.score_date) : null) : null;
  const move = v?.stats.find((st) => st.key !== 'most' && st.key !== 'nifty');
  const pair = v?.stats.filter((st) => st.key === 'most' || st.key === 'nifty') ?? [];

  return (
    <View style={s.card}>
      <View style={s.headRow}>
        <Text style={s.title} accessibilityRole="header">Chances from past cases</Text>
        <View style={s.badge}><Text style={s.badgeText}>LIVE TRIAL</Text></View>
      </View>
      <SegmentedControl options={TABS} value={timeframe} onChange={setTimeframe} tokens={tokens} style={{ backgroundColor: tokens.secondarySurface }} />

      {!v ? <Text style={s.empty}>No numbers for this period yet.</Text> : (
        <Animated.View key={timeframe} entering={FadeIn.duration(150).reduceMotion(ReduceMotion.System)} style={s.body}>
          {v.rank ? (
            <View accessible accessibilityLabel={v.rank.a11y} style={s.rankBlock}>
              <View style={s.rankRow}>
                <Text style={s.rankNum}>#{formatCount(v.rank.rank)}</Text>
                <View style={{ flex: 1 }}>
                  <Text style={s.rankOf}>of {formatCount(v.rank.total)}</Text>
                  <Text style={s.rankSub}>stocks today · {v.period.toLowerCase()}</Text>
                </View>
                <View style={s.groupPill}><Text style={s.groupText}>{v.rank.group}</Text></View>
              </View>
              <View style={s.rankTrack}>
                <AnimatedBar percent={Math.max(3, v.rank.position * 100)} fillStyle={s.rankFill} />
              </View>
            </View>
          ) : null}

          {move ? <MoveTile st={move} s={s} t={tokens} /> : null}

          {pair.length ? (
            <View style={s.pairRow}>
              {pair.map((st) => <RingTile key={st.key} st={st} s={s} t={tokens} />)}
            </View>
          ) : null}

          {v.chips.length ? (
            <View style={s.chips}>
              {v.chips.map((c) => (
                <View key={c.key} style={s.chip} accessible accessibilityLabel={c.a11y}>
                  <Text style={s.chipLabel}>{c.dir === 'up' ? '▲ ' : c.dir === 'down' ? '▼ ' : ''}{c.label}</Text>
                  <Text style={s.chipValue}>{c.value}{c.avg ? <Text style={s.chipAvg}>  avg {c.avg}</Text> : null}</Text>
                </View>
              ))}
            </View>
          ) : null}

          <Text style={s.foot}>From similar past cases · {v.foot}</Text>
        </Animated.View>
      )}
    </View>
  );
}

function MoveTile({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  const color = toneOf(st, t);
  const up = st.higherIsBetter;
  return (
    <View style={[s.moveTile, { backgroundColor: tint(color, '1F'), borderColor: tint(color, '40') }]} accessible accessibilityLabel={st.a11y}>
      <View style={{ flex: 1, gap: 2 }}>
        <Text style={[s.moveLabel, { color: t.textPrimary }]}>{up ? '▲' : '▼'}  {st.label}</Text>
        <Text style={[s.moveValue, { color }]}>{st.valueText ?? `${st.value} in 100`}</Text>
        {st.accuracy ? <Text style={s.moveSub}>Came true {st.accuracy.cameTrue} in 100</Text> : null}
      </View>
      {st.accuracy ? (
        <Ring value={st.accuracy.cameTrue} size={76} stroke={8} color={color} track={t.secondarySurface}
          textColor={t.textPrimary} label="in 100" labelColor={t.textSecondary} />
      ) : null}
    </View>
  );
}

function RingTile({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  const color = toneOf(st, t);
  const diff = st.avg != null ? st.value - st.avg : null;
  return (
    <View style={s.ringTile} accessible accessibilityLabel={st.a11y}>
      <Ring value={st.value} size={64} stroke={7} color={color} track={t.canvas} textColor={t.textPrimary}
        tick={st.avg} tickColor={t.textSecondary} />
      <Text style={s.ringLabel} numberOfLines={2}>{st.label}</Text>
      {st.avg != null ? (
        <Text style={s.ringAvg}>
          avg {st.avg}{diff ? <Text style={{ color, fontWeight: '700' }}>{`  ${diff > 0 ? '+' : ''}${diff}`}</Text> : null}
        </Text>
      ) : null}
    </View>
  );
}

function styles(t: ThemeTokens) {
  return StyleSheet.create({
    card: { padding: 16, borderRadius: 20, backgroundColor: t.elevatedSurface, gap: 14, marginBottom: 16 },
    headRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
    title: { fontSize: 17, fontWeight: '700', color: t.textPrimary, flexShrink: 1 },
    badge: { paddingHorizontal: 8, paddingVertical: 3, borderRadius: 999, backgroundColor: t.secondarySurface },
    badgeText: { fontSize: 10, fontWeight: '700', letterSpacing: 0.6, color: t.accent },
    empty: { fontSize: 13, color: t.textSecondary },
    body: { gap: 14 },
    rankBlock: { gap: 10 },
    rankRow: { flexDirection: 'row', alignItems: 'center', gap: 10 },
    rankNum: { fontSize: 40, fontWeight: '800', color: t.textPrimary, fontVariant: ['tabular-nums'], letterSpacing: -1 },
    rankOf: { fontSize: 15, fontWeight: '600', color: t.textPrimary },
    rankSub: { fontSize: 12, color: t.textSecondary },
    groupPill: { paddingHorizontal: 12, paddingVertical: 6, borderRadius: 999, backgroundColor: tint(t.accent, '24') },
    groupText: { fontSize: 14, fontWeight: '800', color: t.accent },
    rankTrack: { height: 8, borderRadius: 4, backgroundColor: t.secondarySurface, overflow: 'hidden' },
    rankFill: { height: 8, borderRadius: 4, backgroundColor: t.accent },
    moveTile: { flexDirection: 'row', alignItems: 'center', gap: 12, padding: 14, borderRadius: 16, borderWidth: 1 },
    moveLabel: { fontSize: 13, fontWeight: '700' },
    moveValue: { fontSize: 34, fontWeight: '800', fontVariant: ['tabular-nums'], letterSpacing: -0.5 },
    moveSub: { fontSize: 12, color: t.textSecondary },
    pairRow: { flexDirection: 'row', gap: 10 },
    ringTile: { flex: 1, alignItems: 'center', gap: 6, paddingVertical: 14, paddingHorizontal: 8, borderRadius: 16, backgroundColor: t.secondarySurface },
    ringLabel: { fontSize: 13, fontWeight: '600', color: t.textPrimary, textAlign: 'center' },
    ringAvg: { fontSize: 12, color: t.textSecondary, fontVariant: ['tabular-nums'] },
    chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
    chip: { flexGrow: 1, flexBasis: '45%', padding: 10, borderRadius: 12, backgroundColor: t.secondarySurface, gap: 2 },
    chipLabel: { fontSize: 12, color: t.textSecondary },
    chipValue: { fontSize: 17, fontWeight: '700', color: t.textPrimary },
    chipAvg: { fontSize: 12, fontWeight: '400', color: t.textTertiary },
    foot: { fontSize: 11, color: t.textTertiary },
  });
}
