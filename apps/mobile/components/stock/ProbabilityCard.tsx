// The new probability scores on the stock screen (spec/capabilities/probability-scores.md rules 62 and 65), shown under
// the existing scores during the live trial (owner 2026-12-22: keep every current score, add this as an extra card).
// Visual layout (owner 2026-12-22: "too much text; understood in 3-5 seconds"): a big rank with a where-it-sits bar,
// three short stats each with one big number, a bar and the average stock's mark, two small chips and a one-line
// footer. Every element keeps its full plain-language sentence as its accessibility label (platform rule 4).
// Data and words come from src/probability/lines.ts (tested). Cached like the rest of the screen: instant on reopen.
import { StyleSheet, Text, View } from 'react-native';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { getStockProbability } from '../../src/api/stockService';
import { useCached } from '../../src/cache/cache';
import { visualFor } from '../../src/probability/lines';
import type { VisualStat } from '../../src/probability/lines';
import { formatAsOf } from '../../src/chat/format';
import { formatCount } from '../../src/format/money';
import type { ThemeTokens } from '../../src/theme/tokens';
import { AnimatedBar } from '../ui/AnimatedBar';

export function ProbabilityCard({ symbol, timeframe, tokens }: { symbol: string; timeframe: 'short' | 'medium' | 'long'; tokens: ThemeTokens }) {
  // Shown at once from the saved copy, and checked with the server on every open (a cheap 304 when unchanged), so a new
  // day's numbers appear as soon as they exist. The key carries the row layout version: an app update never shows a copy
  // saved in an older layout (owner 2026-12-23: the card kept showing yesterday's rows after an update).
  const q = useCached(`prob:v4:${symbol.toUpperCase()}`, () => getStockProbability(symbol), 0);
  const row = q.data?.timeframes.find((t) => t.timeframe === timeframe);
  if (!row) return null;                       // no rows yet for this stock, or still loading: the card is simply not shown
  const v = visualFor(row, q.data?.score_date ? formatAsOf(q.data.score_date) : null);
  const s = styles(tokens);
  return (
    <Animated.View key={timeframe} entering={FadeIn.duration(150).reduceMotion(ReduceMotion.System)} style={s.card}>
      <View style={s.headRow}>
        <Text style={s.badge}>NEW · LIVE TRIAL</Text>
        <Text style={s.period} accessibilityRole="header">{v.period}</Text>
      </View>

      {v.rank ? (
        <View accessible accessibilityLabel={v.rank.a11y} style={s.rankBlock}>
          <View style={s.rankRow}>
            <Text style={s.rankNum}>#{formatCount(v.rank.rank)}</Text>
            <Text style={s.rankOf}>of {formatCount(v.rank.total)}</Text>
            <View style={s.groupPill}><Text style={s.groupText}>{v.rank.group}</Text></View>
          </View>
          <View style={s.rankTrack}>
            <View style={[s.rankDot, { left: `${Math.round(v.rank.position * 1000) / 10}%` }]} />
          </View>
          <View style={s.rankEnds}>
            <Text style={s.endText}>Lowest</Text>
            <Text style={s.endText}>Highest</Text>
          </View>
        </View>
      ) : null}

      <Text style={s.caption}>Out of 100 similar past cases</Text>
      {v.stats.map((st) => <StatRow key={st.key} st={st} s={s} t={tokens} />)}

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

      <Text style={s.foot}>{v.foot}</Text>
    </Animated.View>
  );
}

function StatRow({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  // The direct model's row has no average-stock mark: it is coloured by direction once the number is 60 or more.
  const diff = st.avg != null ? st.value - st.avg : st.accuracy ? (st.value >= 60 ? (st.higherIsBetter ? 2 : -2) : 0) : 0;
  const good = st.higherIsBetter ? diff >= 2 : diff <= -2;
  const bad = st.higherIsBetter ? diff <= -2 : diff >= 2;
  const color = good ? t.positive : bad ? t.negative : t.textPrimary;
  return (
    <View style={s.stat} accessible accessibilityLabel={st.a11y}>
      <View style={s.statTop}>
        <Text style={s.statLabel}>{st.label}</Text>
        <Text style={[s.statValue, { color: st.valueText ? t.textPrimary : color }]}>{st.valueText ?? st.value}</Text>
      </View>
      <View style={s.track}>
        <AnimatedBar percent={st.barPct ?? st.value} fillStyle={[s.fill, { backgroundColor: st.valueText ? (st.higherIsBetter ? t.positive : t.negative) : color === t.textPrimary ? t.accent : color }]} />
        {st.avg != null ? <View style={[s.avgTick, { left: `${st.avg}%` }]} /> : null}
        {st.accuracy && !st.valueText ? <View style={[s.avgTick, { left: `${st.accuracy.cameTrue}%` }]} /> : null}
      </View>
      {st.caption ? <Text style={s.statAvg}>{st.caption}</Text> : null}
      {st.accuracy ? (
        <Text style={s.statAvg}>
          Past accuracy: came true {st.accuracy.cameTrue} in 100
          {st.accuracy.lowestYear != null && st.accuracy.highestYear != null ? ` (years: ${st.accuracy.lowestYear}–${st.accuracy.highestYear})` : ''}
        </Text>
      ) : null}
      {st.avg != null ? (
        <Text style={s.statAvg}>
          {diff === 0 ? 'Same as average stock' : `${diff > 0 ? '+' : ''}${diff} vs average stock (${st.avg})`}
        </Text>
      ) : null}
    </View>
  );
}

function styles(t: ThemeTokens) {
  return StyleSheet.create({
    card: { marginTop: 24, padding: 16, borderRadius: 16, backgroundColor: t.elevatedSurface, gap: 12 },
    headRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
    badge: { fontSize: 11, fontWeight: '700', letterSpacing: 0.6, color: t.accent },
    period: { fontSize: 13, fontWeight: '600', color: t.textSecondary },
    rankBlock: { gap: 8 },
    rankRow: { flexDirection: 'row', alignItems: 'baseline', gap: 6 },
    rankNum: { fontSize: 34, fontWeight: '800', color: t.textPrimary, fontVariant: ['tabular-nums'] },
    rankOf: { fontSize: 15, color: t.textSecondary, flex: 1 },
    groupPill: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 999, backgroundColor: t.secondarySurface, alignSelf: 'center' },
    groupText: { fontSize: 13, fontWeight: '700', color: t.accent },
    rankTrack: { height: 6, borderRadius: 3, backgroundColor: t.secondarySurface, justifyContent: 'center' },
    rankDot: { position: 'absolute', width: 14, height: 14, marginLeft: -7, borderRadius: 7, backgroundColor: t.accent, borderWidth: 2, borderColor: t.elevatedSurface },
    rankEnds: { flexDirection: 'row', justifyContent: 'space-between' },
    endText: { fontSize: 11, color: t.textTertiary },
    caption: { fontSize: 12, fontWeight: '600', color: t.textTertiary, letterSpacing: 0.3, marginTop: 4 },
    stat: { gap: 6 },
    statTop: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'baseline' },
    statLabel: { fontSize: 15, fontWeight: '600', color: t.textPrimary },
    statValue: { fontSize: 22, fontWeight: '800', fontVariant: ['tabular-nums'] },
    track: { height: 8, borderRadius: 4, backgroundColor: t.secondarySurface, overflow: 'visible' },
    fill: { height: 8, borderRadius: 4 },
    avgTick: { position: 'absolute', top: -3, width: 2, height: 14, marginLeft: -1, borderRadius: 1, backgroundColor: t.textPrimary, opacity: 0.7 },
    statAvg: { fontSize: 12, color: t.textSecondary },
    chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
    chip: { flexGrow: 1, flexBasis: '45%', padding: 10, borderRadius: 12, backgroundColor: t.secondarySurface, gap: 2 },
    chipLabel: { fontSize: 12, color: t.textSecondary },
    chipValue: { fontSize: 17, fontWeight: '700', color: t.textPrimary },
    chipAvg: { fontSize: 12, fontWeight: '400', color: t.textTertiary },
    foot: { fontSize: 11, color: t.textTertiary },
  });
}
