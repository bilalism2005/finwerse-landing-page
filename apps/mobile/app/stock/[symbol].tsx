import { useEffect, useMemo, useState } from 'react';
import { cachedCompanyName, peekCompanyName } from '../../src/search/searchIndexService';
import { Pressable, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useAppStore, Timeframe } from '../../src/store';
import { getStockDetailAll } from '../../src/api/stockService';
import { useCached } from '../../src/cache/cache';
import { stockKey, STOCK_MAX_AGE } from '../../src/stock/warm';
import { SegmentedControl } from '../../components/ui/SegmentedControl';
import { AnimatedBar } from '../../components/ui/AnimatedBar';
import { ProbabilityCard } from '../../components/stock/ProbabilityCard';
import { IconSymbol } from '../../components/ui/IconSymbol';
import { useThemeTokens } from '../../src/store/themeStore';
import type { ThemeTokens } from '../../src/theme/tokens';
import { getBand, getBandColor, Band } from '../../src/theme/score-band';
import { PERIOD_RANGE } from '../../src/home/homeCopy';
import { stockQuestion } from '../../src/chat/prefill';

// Owner 2027-01-02 (probability-scores.md rule 73a, TEMPORARY until the technical score redesign): this screen shows no
// Overall, Technical or Safety score. Only the News mood row is kept, in its own small card under the scores card.
// The app-wide band words (Weak / Okayish / Strong).
const BAND_WORD: Record<Band, string> = {
  green: 'Strong',
  amber: 'Okayish',
  red: 'Weak',
};

// Owner 2026-12-24: the tabs say how long each period is instead of Short / Medium / Long (platform rule 3 buckets).
const HORIZON_SPAN: Record<Timeframe, string> = {
  short: '7–30 days',
  medium: '1–4 months',
  long: '4–12 months',
};

const NOT_AVAILABLE_NOTE = 'No recent news';

function isNotAvailable(value: number | string | null | undefined): boolean {
  return value === 'Not Available' || value === null || value === undefined || !Number.isFinite(Number(value));
}

function progressBarWidthPercent(score: number): number {
  return Math.max(0, Math.min(100, (score + 100) / 2));
}

export default function StockDetailScreen() {
  const tokens = useThemeTokens();
  const styles = useMemo(() => createStyles(tokens), [tokens]);
  const { symbol } = useLocalSearchParams<{ symbol: string }>();
  const router = useRouter();
  const { selectedTimeframe } = useAppStore();
  const [timeframe, setTimeframe] = useState<Timeframe>(selectedTimeframe || 'short');
  // One cached request holds all three timeframes (UI pass 2026-12-22): the saved copy shows at once, a fresh one
  // loads quietly behind it, and switching Short / Medium / Long never re-downloads or blanks the screen.
  const upper = symbol ? String(symbol).toUpperCase() : null;
  // The name on the first frame when it is already in memory (Home loads it when a finger touches the stock), so the
  // header does not change size after the screen opens (owner 2026-12-24).
  const [companyName, setCompanyName] = useState<string | null>(() => peekCompanyName(String(symbol ?? '')));
  useEffect(() => { let alive = true; void cachedCompanyName(String(symbol ?? '')).then((n) => { if (alive && n) setCompanyName(n); }); return () => { alive = false; }; }, [symbol]);
  const scores = useCached(upper ? stockKey(upper) : null, () => getStockDetailAll(upper as string), STOCK_MAX_AGE);
  const data = scores.data?.[timeframe] ?? null;
  const loading = scores.loading;
  const error = !scores.data && scores.error
    ? ((scores.error as any)?.response?.status === 404
        ? `We don't have data for ${upper}.`
        : `Couldn't load ${upper}'s news mood. Please try again.`)
    : null;
  const mood = data?.sentiment ?? null;
  const moodNa = isNotAvailable(mood);
  const moodValue = moodNa ? 0 : Number(mood);
  const moodBand = moodNa ? null : getBand(moodValue);
  const fade = FadeIn.duration(150).reduceMotion(ReduceMotion.System);

  return (
    <SafeAreaView style={styles.safeArea} edges={['top']}>
    <ScrollView
      style={styles.container}
      contentContainerStyle={styles.content}
      refreshControl={<RefreshControl refreshing={scores.refreshing && !!scores.data} onRefresh={() => void scores.refresh()} tintColor={tokens.accent} />}
    >
      {/* Header row — back button + star toggle */}
      <View style={styles.headerTopRow}>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Go back"
          onPress={() => router.back()}
          hitSlop={6}
          style={({ pressed }) => [styles.headerIconButton, pressed && styles.headerIconButtonPressed]}
        >
          <IconSymbol name="chevron.left" size={20} color={tokens.textPrimary} />
        </Pressable>

        {/* Owner 2026-12-24: the name sits in the top row, beside the back button; the ticker under it */}
        <View style={styles.headerTitleBlock}>
          <Text style={styles.ticker} numberOfLines={2} accessibilityRole="header">{companyName ?? symbol?.toUpperCase()}</Text>
          <Text style={styles.descriptor}>{companyName ? `${symbol?.toUpperCase()} \u00b7 NSE` : 'NSE'}</Text>
        </View>
        {/* Watchlist star hidden until it is saved somewhere (UI audit 2026-12-22 #1): a control that forgets is worse than none. */}
      </View>

      {/* Owner 2026-12-24: the probability scores card comes first, with its own Short / Medium / Long tabs */}
      {upper ? <ProbabilityCard symbol={upper} initialTimeframe={selectedTimeframe || 'short'} tokens={tokens} /> : null}

      {/* News mood (rule 73a): the one score row kept on this screen, with its own period tabs */}
      <View style={styles.moodCard}>
      <Text style={styles.cardTitle} accessibilityRole="header">News mood</Text>
      <SegmentedControl
        options={(Object.keys(HORIZON_SPAN) as Timeframe[]).map((v) => ({ value: v, label: HORIZON_SPAN[v] }))}
        value={timeframe}
        onChange={setTimeframe}
        tokens={tokens}
        style={{ marginBottom: 6, backgroundColor: tokens.secondarySurface }}
      />

      {loading && !data ? (
        <View style={styles.pillarRow} accessible accessibilityRole="progressbar" accessibilityLabel="Loading news mood">
          <View style={styles.pillarRowTop}>
            <View style={styles.skeletonPillarLabel} />
            <View style={styles.skeletonPillarValue} />
          </View>
          <View style={styles.pillarBarTrack}>
            <View style={styles.skeletonPillarBarFill} />
          </View>
        </View>
      ) : error ? (
        <Pressable
          style={styles.errorBox}
          onPress={() => void scores.refresh()}
          accessibilityRole="button"
          accessibilityLabel={`${error} Tap to retry`}
        >
          <Text style={styles.errorText}>{error}</Text>
          <Text style={styles.retryText}>Tap to retry</Text>
        </Pressable>
      ) : (
        <Animated.View key={timeframe} entering={fade}>
          <View style={styles.pillarRow}>
            <View style={styles.pillarRowTop}>
              <Text style={styles.pillarLabel}>News mood</Text>
              <Text style={[styles.pillarValue, { color: moodNa ? tokens.textSecondary : getBandColor(tokens, moodBand as Band) }]}>
                {moodNa ? NOT_AVAILABLE_NOTE : `${BAND_WORD[moodBand as Band]} ${Math.round(moodValue)}`}
              </Text>
            </View>
            {!moodNa && (
              <View style={styles.pillarBarTrack}>
                <AnimatedBar percent={progressBarWidthPercent(moodValue)} fillStyle={styles.pillarBarFill} />
              </View>
            )}
          </View>
        </Animated.View>
      )}
      {/* "Ask AI about this" (spec/ui.md Stock Detail, 2026-12-27): fills the question in Ask AI, never sends it.
          Shown also when the news mood failed to load; hidden during the first load. */}
      {!loading && upper ? (
        <Pressable
          onPress={() => router.navigate({ pathname: '/(tabs)/chat', params: { ask: stockQuestion(upper, PERIOD_RANGE[timeframe]) } })}
          style={({ pressed }) => [styles.askButton, pressed && { opacity: 0.7 }]}
          accessibilityRole="button"
          accessibilityLabel="Ask AI about this"
          accessibilityHint="Opens Ask AI with a question about this stock"
        >
          <IconSymbol name="bubble.left.and.bubble.right.fill" size={18} color={tokens.textPrimary} />
          <Text style={styles.askButtonText} maxFontSizeMultiplier={1.6}>Ask AI about this</Text>
        </Pressable>
      ) : null}
      </View>
    </ScrollView>
    </SafeAreaView>
  );
}

function createStyles(tokens: ThemeTokens) {
  return StyleSheet.create({
    safeArea: {
      flex: 1,
      backgroundColor: tokens.canvas,
    },
    container: {
      flex: 1,
      backgroundColor: tokens.canvas,
    },
    content: {
      padding: 20,
      paddingBottom: 40,
    },
    askButton: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'center',
      gap: 8,
      minHeight: 44,
      borderRadius: 12,
      backgroundColor: tokens.secondarySurface,
      paddingHorizontal: 16,
      paddingVertical: 10,
      marginTop: 12,
    },
    askButtonText: {
      color: tokens.textPrimary,
      fontSize: 15,
      fontWeight: '600',
    },
    headerTopRow: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 12,
      marginBottom: 20,
    },
    headerIconButton: {
      width: 38,
      height: 38,
      borderRadius: 999,
      backgroundColor: tokens.elevatedSurface,
      alignItems: 'center',
      justifyContent: 'center',
    },
    headerIconButtonPressed: {
      opacity: 0.7,
    },
    headerTitleBlock: {
      flex: 1,
    },
    ticker: {
      fontSize: 20,
      lineHeight: 25,
      fontWeight: '700',
      color: tokens.textPrimary,
    },
    descriptor: {
      fontSize: 13,
      color: tokens.textSecondary,
      marginTop: 2,
    },
    skeletonPillarLabel: {
      width: 80,
      height: 15,
      borderRadius: 4,
      backgroundColor: tokens.secondarySurface,
    },
    skeletonPillarValue: {
      width: 32,
      height: 17,
      borderRadius: 4,
      backgroundColor: tokens.secondarySurface,
    },
    skeletonPillarBarFill: {
      width: '100%',
      height: '100%',
      borderRadius: 2,
      backgroundColor: tokens.secondarySurface,
    },
    errorBox: {
      padding: 20,
      backgroundColor: tokens.secondarySurface,
      borderRadius: 16,
      alignItems: 'center',
      marginTop: 12,
    },
    errorText: {
      color: tokens.negative,
      fontSize: 15,
      marginBottom: 8,
      textAlign: 'center',
    },
    retryText: {
      color: tokens.accent,
      fontSize: 15,
      fontWeight: '600',
    },
    moodCard: {
      padding: 16,
      borderRadius: 16,
      backgroundColor: tokens.elevatedSurface,
    },
    cardTitle: {
      fontSize: 17,
      fontWeight: '700',
      color: tokens.textPrimary,
      marginBottom: 16,
    },
    pillarRow: {
      paddingVertical: 16,
    },
    pillarRowTop: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
    },
    pillarLabel: {
      fontSize: 15,
      fontWeight: '600',
      color: tokens.textPrimary,
    },
    pillarValue: {
      fontSize: 17,
      fontWeight: '700',
      fontVariant: ['tabular-nums'],
    },
    pillarBarTrack: {
      height: 3,
      borderRadius: 2,
      backgroundColor: tokens.canvas,            // track visible on the elevated card
      overflow: 'hidden',
      marginTop: 12,
    },
    pillarBarFill: {
      height: 3,
      borderRadius: 2,
      backgroundColor: tokens.accent,
    },
  });
}
