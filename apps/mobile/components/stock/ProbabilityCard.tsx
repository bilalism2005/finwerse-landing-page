// The new probability scores on the stock screen (spec/capabilities/probability-scores.md rule 62), shown under the
// existing scores during the live trial (owner 2026-12-22: keep every current score, add this as an extra card).
// Wording comes from src/probability/lines.ts (tested). Cached like the rest of the screen: instant on reopen.
import { StyleSheet, Text, View } from 'react-native';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { getStockProbability } from '../../src/api/stockService';
import { useCached, MINUTE } from '../../src/cache/cache';
import { cardFor } from '../../src/probability/lines';
import { formatAsOf } from '../../src/chat/format';
import type { ThemeTokens } from '../../src/theme/tokens';

export function ProbabilityCard({ symbol, timeframe, tokens }: { symbol: string; timeframe: 'short' | 'medium' | 'long'; tokens: ThemeTokens }) {
  const q = useCached(`prob:${symbol.toUpperCase()}`, () => getStockProbability(symbol), 30 * MINUTE);
  const row = q.data?.timeframes.find((t) => t.timeframe === timeframe);
  if (!row) return null;                       // no rows yet for this stock, or still loading: the card is simply not shown
  const card = cardFor(row);
  const asOf = q.data?.score_date ? formatAsOf(q.data.score_date) : null;
  const s = styles(tokens);
  return (
    <Animated.View key={timeframe} entering={FadeIn.duration(150).reduceMotion(ReduceMotion.System)} style={s.card}>
      <Text style={s.badge}>NEW · LIVE TRIAL</Text>
      <Text style={s.heading} accessibilityRole="header">{card.heading}</Text>
      <Text style={s.place}>{card.place}</Text>
      {card.lines.map((l) => (
        <View key={l.title} style={s.line}>
          <Text style={s.title}>{l.title}</Text>
          {l.detail ? <Text style={s.detail}>{l.detail}</Text> : null}
        </View>
      ))}
      <Text style={s.note}>{card.note}{asOf ? ` As of ${asOf}.` : ''}</Text>
    </Animated.View>
  );
}

function styles(t: ThemeTokens) {
  return StyleSheet.create({
    card: { marginTop: 24, padding: 16, borderRadius: 16, backgroundColor: t.elevatedSurface, gap: 4 },
    badge: { fontSize: 11, fontWeight: '700', letterSpacing: 0.6, color: t.accent },
    heading: { fontSize: 16, fontWeight: '700', color: t.textPrimary, marginTop: 2 },
    place: { fontSize: 13, color: t.textSecondary, marginBottom: 6 },
    line: { paddingVertical: 10, borderTopWidth: 1, borderTopColor: t.dividerSubtle },
    title: { fontSize: 15, fontWeight: '600', color: t.textPrimary },
    detail: { fontSize: 13, lineHeight: 18, color: t.textSecondary, marginTop: 3 },
    note: { fontSize: 12, lineHeight: 17, color: t.textTertiary, marginTop: 8 },
  });
}
