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
import { useResolvedMode, useThemeTokens } from '../../src/store/themeStore';
import type { ThemeTokens } from '../../src/theme/tokens';
import { getBand, getBandColor, getBadgeBackground, getBadgeBorder, badgeInset, Band } from '../../src/theme/score-band';
import { PERIOD_RANGE } from '../../src/home/homeCopy';
import { stockQuestion } from '../../src/chat/prefill';

type PillarKey = 'technical' | 'safety' | 'sentiment';

// spec/ui.md Score hero: 3-way status pill mapping
// Owner 2026-12-24: the app-wide band words (Weak / Okayish / Strong), no "momentum".
const BAND_STATUS_WORD: Record<Band, string> = {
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

// Owner 2026-12-24: plain names a total beginner understands; the band word replaces the longer note.
const PILLAR_ROWS: { key: PillarKey; label: string }[] = [
  { key: 'technical', label: 'Price trend' },
  { key: 'safety', label: 'Company finances' },
  { key: 'sentiment', label: 'News mood' },
];

function isNotAvailable(value: number | string | null | undefined): boolean {
  return value === 'Not Available' || value === null || value === undefined;
}

function progressBarWidthPercent(score: number): number {
  return Math.max(0, Math.min(100, (score + 100) / 2));
}

export default function StockDetailScreen() {
  const tokens = useThemeTokens();
  const mode = useResolvedMode();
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
        : `Couldn't load ${upper}'s score. Please try again.`)
    : null;
  const hasOverall = !!data && data.overall !== null && Number.isFinite(Number(data.overall));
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

      {/* The overall score and its parts, wrapped in one card that carries its own timeframe tabs */}
      <View style={styles.scoresCard}>
      <Text style={styles.cardTitle} accessibilityRole="header">Finwerse score</Text>
      <SegmentedControl
        options={(Object.keys(HORIZON_SPAN) as Timeframe[]).map((v) => ({ value: v, label: HORIZON_SPAN[v] }))}
        value={timeframe}
        onChange={setTimeframe}
        tokens={tokens}
        style={{ marginBottom: 6, backgroundColor: tokens.secondarySurface }}
      />

      {/* Score hero + "Why this score?" — loading skeleton / error / populated */}
      {loading ? (
        <>
          {/* Score hero skeleton — matches heroSection's left score + right status pill shape */}
          <View style={styles.heroSection}>
            <View style={styles.skeletonHeroScore} />
            <View style={styles.skeletonStatusPill} />
          </View>

          {/* "Why this score?" skeleton — matches the 3 pillar rows' shape */}
          <View style={styles.skeletonSectionTitle} />
          <View style={styles.pillarSection}>
            {PILLAR_ROWS.map((pillar, index) => {
              const isLast = index === PILLAR_ROWS.length - 1;
              return (
                <View key={pillar.key} style={[styles.pillarRow, !isLast && styles.pillarRowDivider]}>
                  <View style={styles.pillarRowTop}>
                    <View style={styles.skeletonPillarLabel} />
                    <View style={styles.skeletonPillarValue} />
                  </View>
                  <View style={styles.pillarBarTrack}>
                    <View style={styles.skeletonPillarBarFill} />
                  </View>
                </View>
              );
            })}
          </View>
        </>
      ) : error || !hasOverall ? (
        <Pressable style={styles.errorBox} onPress={() => void scores.refresh()}>
          <Text style={styles.errorText}>{error || 'The score for this stock is not available yet.'}</Text>
          <Text style={styles.retryText}>Tap to Retry</Text>
        </Pressable>
      ) : (
        <Animated.View key={timeframe} entering={fade}>
          {/* Score hero: fades to the new timeframe's numbers (150 ms, opacity only) */}
          <View style={styles.heroSection}>
            {/* Alignment pass 2026-12-24: the score sits on the card's left edge like every other line; the band pill on the right */}
            <View>
              <Text style={[styles.heroScore, { color: getBandColor(tokens, getBand(Number(data!.overall))) }]}>
                {Math.round(Number(data!.overall))}
              </Text>
              <Text style={styles.heroScale}>scale −100 to 100</Text>
            </View>
            {(() => {
              const band = getBand(Number(data!.overall));
              const color = getBandColor(tokens, band);
              return (
                <View style={[styles.statusPill, { backgroundColor: getBadgeBackground(tokens, band, mode), ...getBadgeBorder(tokens, band, mode), ...badgeInset(getBadgeBorder(tokens, band, mode), 12, 8) }]}>
                  <View style={[styles.statusDot, { backgroundColor: color }]} />
                  <Text style={[styles.statusPillText, { color }]}>{BAND_STATUS_WORD[band]}</Text>
                </View>
              );
            })()}
          </View>

          {/* Why this score? */}
          <Text style={styles.sectionTitle}>Why this score?</Text>
          <View style={styles.pillarSection}>
            {PILLAR_ROWS.map((pillar, index) => {
              const rawValue = data![pillar.key];
              const na = isNotAvailable(rawValue);
              const numericValue = na ? 0 : Number(rawValue);
              const band = na ? null : getBand(numericValue);
              const word = na ? NOT_AVAILABLE_NOTE : BAND_STATUS_WORD[band as Band];
              const isLast = index === PILLAR_ROWS.length - 1;
              return (
                <View key={pillar.key} style={[styles.pillarRow, !isLast && styles.pillarRowDivider]}>
                  <View style={styles.pillarRowTop}>
                    <Text style={styles.pillarLabel}>{pillar.label}</Text>
                    <Text
                      style={[
                        styles.pillarValue,
                        { color: na ? tokens.textSecondary : getBandColor(tokens, band as Band) },
                      ]}
                    >
                      {na ? word : `${word} ${Math.round(numericValue)}`}
                    </Text>
                  </View>
                  {!na && (
                    <View style={styles.pillarBarTrack}>
                      <AnimatedBar percent={progressBarWidthPercent(numericValue)} fillStyle={styles.pillarBarFill} />
                    </View>
                  )}
                </View>
              );
            })}
          </View>
        </Animated.View>
      )}
      {/* "Ask AI about this" (spec/ui.md Stock Detail, 2026-12-27): fills the question in Ask AI, never sends it.
          Shown also when the score failed to load; hidden during the first load. */}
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
    segmentedControl: {
      flexDirection: 'row',
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 12,
      padding: 4,
      marginBottom: 24,
    },
    segment: {
      flex: 1,
      paddingVertical: 12,
      alignItems: 'center',
      borderRadius: 10,
      backgroundColor: 'transparent',
    },
    segmentSelected: {
      backgroundColor: tokens.accent,
    },
    segmentText: {
      color: tokens.textSecondary,
      fontSize: 13,
      fontWeight: '600',
    },
    segmentTextSelected: {
      color: tokens.onAccent,
    },
    // Loading skeleton (item 4, spec/ui.md → Screen: Stock Detail) — matches the score-hero +
    // "Why this score?" pillar-row shape, same block-based pattern as Home/Portfolio/Health.
    skeletonHeroScore: {
      width: 120,
      height: 50,
      borderRadius: 8,
      backgroundColor: tokens.secondarySurface,
    },
    skeletonStatusPill: {
      width: 130,
      height: 28,
      borderRadius: 999,
      backgroundColor: tokens.secondarySurface,
    },
    skeletonSectionTitle: {
      width: 140,
      height: 19,
      borderRadius: 4,
      backgroundColor: tokens.secondarySurface,
      marginBottom: 12,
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
      marginBottom: 24,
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
    scoresCard: {
      padding: 16,
      paddingBottom: 4,
      borderRadius: 16,
      backgroundColor: tokens.elevatedSurface,
    },
    cardTitle: {
      fontSize: 17,
      fontWeight: '700',
      color: tokens.textPrimary,
      marginBottom: 16,
    },
    heroSection: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      marginBottom: 12,
    },
    heroScoreRow: {
      flexDirection: 'row',
      alignItems: 'flex-end',
    },
    heroScore: {
      fontSize: 48,
      lineHeight: 54,
      fontWeight: '700',
      fontVariant: ['tabular-nums'],
    },
    periodLine: {
      fontSize: 13,
      fontWeight: '600',
      color: tokens.textSecondary,
      marginBottom: 20,
    },
    heroScale: {
      fontSize: 13,
      color: tokens.textSecondary,
      marginTop: 2,
    },
    heroScoreSuffix: {
      fontSize: 16,
      color: tokens.textTertiary,
      marginBottom: 8,
    },
    statusPill: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 8,
      paddingHorizontal: 12,
      paddingVertical: 8,
      borderRadius: 999,
    },
    statusDot: {
      width: 6,
      height: 6,
      borderRadius: 3,
    },
    statusPillText: {
      fontSize: 13,
      fontWeight: '600',
    },
    sectionTitle: {
      fontSize: 19,
      fontWeight: '700',
      color: tokens.textPrimary,
      marginBottom: 12,
    },
    pillarSection: {
      marginBottom: 8,
    },
    pillarRow: {
      paddingVertical: 16,
    },
    pillarRowDivider: {
      borderBottomWidth: 1,
      borderBottomColor: tokens.dividerStrong,   // inside the elevated card the subtle divider was 1.08:1 (design review 2026-12-24)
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
