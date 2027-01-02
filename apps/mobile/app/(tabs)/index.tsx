import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AccessibilityInfo,
  ActivityIndicator,
  findNodeHandle,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { useRouter } from 'expo-router';
import { SafeAreaView } from 'react-native-safe-area-context';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { useAppStore, Timeframe } from '../../src/store';
import { getCachedTopRanked, getTopRanked } from '../../src/api/stockService';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { warmStockScreen } from '../../src/stock/warm';
import { SegmentedControl } from '../../components/ui/SegmentedControl';
import { PressableScale } from '../../components/ui/PressableScale';
import { useStockSearch } from '../../src/search/useStockSearch';
import { displayName } from '../../src/search/matcher';
import { buildRowLabel, scoreDisplay } from '../../src/search/rowLabel';
import { applyTopResponse, failureKind, hasRows, visibleTop, type TopMap } from '../../src/search/topStocksState';
import { getBandColor } from '../../src/theme/score-band';
import {
  HELP_BUTTON, SCORE_TIP, TOP_EMPTY, TOP_ERROR, TOP_HEADING, TOP_REFRESH_FAILED,
  periodSegments, topBottomLine, topDateLine, topTile,
  type TopRanked, type TopRankedItem,
} from '../../src/home/homeCopy';
import { HowThisListWorksSheet } from '../../components/home/HowThisListWorksSheet';
import { SPACE } from '../../src/theme/layout';
import { warmUpBackend } from '../../src/api/client';
import { IconSymbol } from '../../components/ui/IconSymbol';
import { useThemeTokens } from '../../src/store/themeStore';
import type { ThemeTokens } from '../../src/theme/tokens';

const SKELETON_ROWS = [0, 1, 2, 3, 4, 5];

/** Legacy "Searching…" row, shown only after a short delay so fast responses never flash a spinner. */
function DelayedSearching({ styles, color }: { styles: ReturnType<typeof createStyles>; color: string }) {
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setVisible(true), 150);
    return () => clearTimeout(t);
  }, []);
  if (!visible) return null;
  return (
    <View style={styles.searchLoadingRow} accessibilityLiveRegion="polite">
      <ActivityIndicator size="small" color={color} />
      <Text style={styles.hintText} maxFontSizeMultiplier={1.6}>Searching…</Text>
    </View>
  );
}

/** Shared score column for search rows and ranked rows: banded number + Weak / Okayish / Strong, or a reserved-width empty state. */
function ScoreBlock({ score, tokens, styles }: { score: number | null | undefined; tokens: ThemeTokens; styles: ReturnType<typeof createStyles> }) {
  const d = scoreDisplay(score);
  if (!d) {
    return (
      <View style={styles.scoreColumn}>
        <Text style={[styles.score, { color: tokens.textTertiary }]} maxFontSizeMultiplier={1.6}>—</Text>
        <Text style={[styles.statusLabel, { color: tokens.textTertiary }]} maxFontSizeMultiplier={1.6} numberOfLines={1}>
          No score yet
        </Text>
      </View>
    );
  }
  return (
    <View style={styles.scoreColumn}>
      <Text style={[styles.score, { color: getBandColor(tokens, d.band) }]} maxFontSizeMultiplier={1.6}>
        {d.rounded}
      </Text>
      <Text
        style={[styles.statusLabel, { color: getBandColor(tokens, d.band) }]}
        maxFontSizeMultiplier={1.6}
      >
        {d.word}
      </Text>
    </View>
  );
}

export default function HomeScreen() {
  const router = useRouter();
  const { selectedTimeframe, setTimeframe } = useAppStore();
  const tokens = useThemeTokens();
  const styles = useMemo(() => createStyles(tokens), [tokens]);

  const [searchQuery, setSearchQuery] = useState('');
  const searchInputRef = useRef<TextInput>(null);
  const search = useStockSearch(searchQuery, selectedTimeframe);

  // Rows are stored PER timeframe: a response only ever fills its own slot, so a late response for an old
  // timeframe can never replace or blank the visible list (skeleton only when the selected slot is empty).
  // The ref is the synchronous source of truth for "are rows showing?" decisions inside async code.
  // Home top 10 by rank (rule 73): the items in the server's order, plus per period the date, mv_conf and rank_total
  // the heading, the line under the list and the help sheet use. Both are written together, per period.
  const [topMap, setTopMap] = useState<TopMap<TopRankedItem>>({});
  const topRef = useRef<TopMap<TopRankedItem>>({});
  const [topMeta, setTopMeta] = useState<Partial<Record<Timeframe, Omit<TopRanked, 'items'>>>>({});
  const commitTop = useCallback((tf: Timeframe, res: TopRanked) => {
    const { items, ...meta } = res;
    topRef.current = applyTopResponse(topRef.current, tf, items);
    setTopMap(topRef.current);
    setTopMeta((m) => ({ ...m, [tf]: meta }));
  }, []);
  const topStocks = visibleTop(topMap, selectedTimeframe);
  const meta = topMeta[selectedTimeframe];

  // "How this list works" sheet (rule 73h): focus goes back to the "?" when it closes.
  const [helpOpen, setHelpOpen] = useState(false);
  const helpRef = useRef<View>(null);
  const closeHelp = useCallback(() => {
    setHelpOpen(false);
    setTimeout(() => {
      const node = helpRef.current ? findNodeHandle(helpRef.current) : null;
      if (node) AccessibilityInfo.setAccessibilityFocus(node);
    }, 350);
  }, []);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const requestId = useRef(0);
  // Which timeframes have finished loading at least once (UI pass 2026-12-22): until then the list shows placeholders,
  // never "No ranked signals yet" (that message used to flash for a moment on every timeframe switch).
  const [settled, setSettled] = useState<Partial<Record<Timeframe, boolean>>>({});
  const markSettled = useCallback((tf: Timeframe) => setSettled((m) => (m[tf] ? m : { ...m, [tf]: true })), []);
  const listFade = FadeIn.duration(150).reduceMotion(ReduceMotion.System);

  // First-run guidance (spec/ui.md): the -100..100 score system and Red/Amber/Green
  // bands are a Finwerse-specific mental model, not self-explanatory from the UI alone.
  // Shown once, dismissed permanently via AsyncStorage.
  const [showScoreTip, setShowScoreTip] = useState(false);
  useEffect(() => {
    AsyncStorage.getItem('hasSeenScoreTip').then((seen) => {
      if (!seen) setShowScoreTip(true);
    });
  }, []);
  const dismissScoreTip = () => {
    setShowScoreTip(false);
    AsyncStorage.setItem('hasSeenScoreTip', 'true');
  };

  // Pre-warm backend on startup for background ML/AI readiness
  useEffect(() => {
    warmUpBackend();
  }, []);

  const loadStocks = useCallback(
    async (isRefresh = false) => {
      const tf = selectedTimeframe;
      const id = ++requestId.current;
      const current = () => id === requestId.current; // a newer request (e.g. timeframe switch) owns the UI state
      if (isRefresh) setRefreshing(true);
      else if (!hasRows(topRef.current, tf)) setLoading(true);
      setError(null);
      setRefreshFailed(false);

      try {
        // Step 1: Immediately render from local cache if present (0ms!)
        if (!isRefresh && !hasRows(topRef.current, tf)) {
          const cached = await getCachedTopRanked(tf);
          // Re-check after the await: a fresher response for this timeframe may
          // have landed while the cache was being read; never overwrite it.
          if (cached && cached.items.length > 0 && !hasRows(topRef.current, tf)) {
            commitTop(tf, cached);
            markSettled(tf);
            if (current()) setLoading(false);
          }
        }

        // Step 2: Fetch fresh data
        commitTop(tf, await getTopRanked(tf));
        markSettled(tf);
      } catch (e) {
        markSettled(tf);
        console.error('Failed to load top stocks:', e);
        if (current()) {
          if (failureKind(topRef.current, tf) === 'error') {
            setError(TOP_ERROR);
          } else {
            setRefreshFailed(true); // rows (cached or earlier) stay; tell the user they are not fresh
          }
        }
      } finally {
        if (current()) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [selectedTimeframe, commitTop, markSettled]
  );

  // Load the other two timeframes quietly once the first list is in, so switching is instant.
  const warmedOthers = useRef(false);
  useEffect(() => {
    if (warmedOthers.current || !hasRows(topMap, selectedTimeframe)) return;
    warmedOthers.current = true;
    (['short', 'medium', 'long'] as Timeframe[]).filter((t) => t !== selectedTimeframe).forEach(async (t) => {
      try {
        if (!hasRows(topRef.current, t)) {
          const cached = await getCachedTopRanked(t);
          if (cached && cached.items.length > 0 && !hasRows(topRef.current, t)) { commitTop(t, cached); markSettled(t); }
        }
        commitTop(t, await getTopRanked(t));
        markSettled(t);
      } catch {
        // the visible timeframe is unaffected; this one loads again when it is selected
      }
    });
  }, [topMap, selectedTimeframe, commitTop, markSettled]);

  // A finger on a stock starts loading everything its screen shows (scores, scores card, name), owner 2026-12-24.
  const warmStock = (sym: string) => warmStockScreen(sym);

  useEffect(() => {
    loadStocks();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedTimeframe]);

  const trimmedQuery = search.query;
  const isSearchActive = search.isActive;

  // While the query is stale and nothing has been shown yet, keep the Strongest-signals list on screen
  // instead of collapsing the list area for a frame; if the last settled result was empty, hold that copy.
  const holdTopList =
    isSearchActive && search.isStale && search.rows.length === 0 && !search.lastSettledEmpty && search.indexState !== 'loading';
  const showSearchSection = isSearchActive && !holdTopList;

  // Result-count announcement: settled state only (never while stale/pending/failed), debounced, only on change.
  const settledMessage =
    showSearchSection && search.indexState !== 'loading' && !search.isStale && !search.legacyPending && !search.legacyFailed
      ? search.rows.length === 0
        ? 'No results'
        : `${search.rows.length} results`
      : '';
  const lastAnnounced = useRef('');
  useEffect(() => {
    if (!settledMessage) {
      if (!isSearchActive) lastAnnounced.current = '';
      return;
    }
    if (settledMessage === lastAnnounced.current) return;
    const t = setTimeout(() => {
      lastAnnounced.current = settledMessage;
      // iOS has no live regions; Android uses the live-region node below instead (avoids a double announcement).
      if (Platform.OS === 'ios') AccessibilityInfo.announceForAccessibility(settledMessage);
    }, 500);
    return () => clearTimeout(t);
  }, [settledMessage, isSearchActive]);

  return (
    <SafeAreaView style={styles.safeArea} edges={['top']}>
    <ScrollView
      style={styles.container}
      contentContainerStyle={styles.content}
      keyboardShouldPersistTaps="handled"
      keyboardDismissMode="on-drag"
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={() => { loadStocks(true); search.refreshScoresNow(); }} tintColor={tokens.accent} />
      }
    >
      {/* Header row */}
      <View style={styles.headerRow}>
        <Text style={styles.wordmark}>Finwerse</Text>
        {/* Not a Pressable: no notifications feature exists yet to navigate to (design
            audit, 2026-08-27) -- it previously dimmed on press like a real button while
            doing nothing, visually promising functionality that isn't built. */}
        <View style={styles.headerIconButton} accessibilityElementsHidden importantForAccessibility="no">
          <IconSymbol name="bell.fill" size={18} color={tokens.textPrimary} />
        </View>
      </View>

      {/* Search field: the wrapper focuses the input so tapping the padding works */}
      <Pressable style={styles.searchField} onPress={() => searchInputRef.current?.focus()} accessible={false}>
        <IconSymbol name="magnifyingglass" size={18} color={tokens.textTertiary} />
        <TextInput
          ref={searchInputRef}
          style={styles.searchInput}
          placeholder="Search stocks, e.g. Reliance"
          numberOfLines={1}
          multiline={false}
          placeholderTextColor={tokens.textTertiary}
          value={searchQuery}
          onChangeText={setSearchQuery}
          accessibilityLabel="Search stocks by name or ticker"
          accessibilityRole="search"
          returnKeyType="search"
          autoComplete="off"
          spellCheck={false}
          autoCapitalize="none"
          autoCorrect={false}
        />
        {searchQuery.length > 0 && (
          <Pressable
            onPress={() => {
              setSearchQuery('');
              searchInputRef.current?.focus();
            }}
            accessibilityRole="button"
            accessibilityLabel="Clear search"
            hitSlop={12}
          >
            <IconSymbol name="xmark.circle.fill" size={20} color={tokens.textTertiary} />
          </Pressable>
        )}
      </Pressable>

      {/* Time horizon control */}
      <SegmentedControl
        options={periodSegments()}
        value={selectedTimeframe}
        onChange={setTimeframe}
        tokens={tokens}
        style={{ marginBottom: SPACE.md }}
      />

      {showSearchSection ? (
        <View style={styles.listSection}>
          <View style={styles.sectionHeaderRow}>
            <Text style={styles.sectionTitle} accessibilityRole="header">Search results</Text>
          </View>

          {search.indexState === 'loading' ? (
            <View
              style={styles.searchLoadingRow}
              accessibilityRole="progressbar"
              accessibilityLabel="Getting the stock list…"
              accessibilityLiveRegion="polite"
            >
              <ActivityIndicator size="small" color={tokens.accent} />
              <Text style={styles.hintText} accessible={false} maxFontSizeMultiplier={1.6}>Getting the stock list…</Text>
            </View>
          ) : (
            <>
              {search.indexState === 'unavailable' && (
                <Text style={styles.hintText}>
                  Couldn't load the full stock list. Name search will be back when you're connected.
                </Text>
              )}
              {/* Android live region (iOS announces via AccessibilityInfo above). Not a visible/iOS focus stop. */}
              {Platform.OS === 'android' && (
                <Text
                  style={styles.srOnly}
                  accessibilityLiveRegion="polite"
                  importantForAccessibility={settledMessage ? 'yes' : 'no'}
                  accessibilityElementsHidden={!settledMessage}
                >
                  {settledMessage}
                </Text>
              )}
              {search.rows.length === 0 ? (
                search.legacyFailed ? (
                  <Text style={styles.hintText}>
                    Can't reach the market data service. Check your connection and try again.
                  </Text>
                ) : search.legacyPending ? (
                  <DelayedSearching styles={styles} color={tokens.accent} />
                ) : search.isStale && !search.lastSettledEmpty ? null : search.indexState === 'ready' || trimmedQuery.length >= 2 ? (
                  <Text style={styles.hintText} maxFontSizeMultiplier={1.6}>
                    No stocks match '{search.matchedQuery}'. Try a ticker or a company name, like 'Reliance' or 'HDFC'.
                  </Text>
                ) : null
              ) : (
                search.rows.map((stock) => {
                  const company = stock.name ? displayName(stock.name) : null;
                  return (
                    <PressableScale
                      key={stock.symbol}
                      onPressIn={() => warmStock(stock.symbol)}
                      onPress={() => router.push(`/stock/${stock.symbol}`)}
                      accessibilityRole="button"
                      accessibilityLabel={buildRowLabel({ symbol: stock.symbol, companyName: company, alias: stock.alias, score: stock.score })}
                      accessibilityHint="Opens stock detail"
                      style={styles.row}
                      pressedStyle={styles.rowPressed}
                    >
                      <View style={styles.resultMiddle}>
                        <Text style={styles.ticker} maxFontSizeMultiplier={1.6}>{stock.symbol}</Text>
                        {company ? (
                          <Text style={styles.resultName} numberOfLines={2} maxFontSizeMultiplier={1.6}>
                            {company}
                          </Text>
                        ) : null}
                        {stock.alias ? (
                          <Text style={styles.resultName} numberOfLines={1} maxFontSizeMultiplier={1.6}>
                            Also known as {stock.alias}
                          </Text>
                        ) : null}
                      </View>
                      <ScoreBlock score={stock.score} tokens={tokens} styles={styles} />
                    </PressableScale>
                  );
                })
              )}
            </>
          )}
        </View>
      ) : (
        <View style={styles.listSection}>
          {showScoreTip && (
            <View style={styles.scoreTip}>
              <Text style={styles.scoreTipText}>
                {SCORE_TIP}
              </Text>
              <Pressable
                onPress={dismissScoreTip}
                accessibilityRole="button"
                accessibilityLabel="Dismiss tip"
                hitSlop={14}
              >
                <IconSymbol name="xmark.circle.fill" size={18} color={tokens.textTertiary} />
              </Pressable>
            </View>
          )}
          {topStocks.length === 0 && (loading || !settled[selectedTimeframe]) && !error ? (
            <View accessible accessibilityRole="progressbar" accessibilityLabel="Loading the top 10 stocks" accessibilityLiveRegion="polite">
            {SKELETON_ROWS.map((i) => (
              <View key={i} style={styles.row} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
                <View style={styles.tileLeft}>
                  <View style={styles.skeletonBlockTicker} />
                  <View style={styles.skeletonBlockDescriptor} />
                </View>
                <View style={styles.tileRight}>
                  <View style={styles.skeletonBlockPrice} />
                  <View style={styles.skeletonBlockRise} />
                </View>
              </View>
            ))}
            </View>
          ) : error && topStocks.length === 0 ? (
            <View style={styles.errorBox}>
              {/* Retry and the connection link are two separate targets so a screen reader can reach both. */}
              <Pressable onPress={() => loadStocks()} accessibilityRole="button" accessibilityLabel={`${error} Tap to retry`} style={styles.errorRetry}>
                <Text style={styles.errorText}>{error}</Text>
                <Text style={styles.retryText}>Tap to retry</Text>
              </Pressable>
              <Pressable
                onPress={() => router.push('/connection')}
                accessibilityRole="link"
                accessibilityLabel="Check connection"
                accessibilityHint="Opens a screen that tests if the phone can reach our server"
                hitSlop={12}
                style={styles.connectionLink}
              >
                <Text style={styles.connectionLinkText} maxFontSizeMultiplier={1.6}>Check connection</Text>
              </Pressable>
            </View>
          ) : topStocks.length === 0 ? (
            <Text style={styles.hintText}>{TOP_EMPTY}</Text>
          ) : (
            <>
            {/* Heading row (rule 73h): the "?" sits right after the heading text, never on the date line */}
            <View style={styles.headingRow}>
              <Text style={styles.heading} accessibilityRole="header" maxFontSizeMultiplier={1.6}>{TOP_HEADING}</Text>
              <Pressable
                ref={helpRef}
                onPress={() => setHelpOpen(true)}
                accessibilityRole="button"
                accessibilityLabel={HELP_BUTTON.label}
                accessibilityHint={HELP_BUTTON.hint}
                style={styles.helpButton}
              >
                {({ pressed }) => (
                  <View style={pressed ? styles.helpIconPressed : null}>
                    <IconSymbol name="questionmark.circle" size={18} color={tokens.textSecondary} />
                  </View>
                )}
              </Pressable>
            </View>
            {topDateLine(meta?.score_date) ? (
              <Text style={styles.dateLine} maxFontSizeMultiplier={1.6}>{topDateLine(meta?.score_date)}</Text>
            ) : null}
            {refreshFailed && (
              <Text style={styles.refreshNote} accessibilityLiveRegion="polite" maxFontSizeMultiplier={1.6}>
                {TOP_REFRESH_FAILED}
              </Text>
            )}
            <Animated.View key={selectedTimeframe} entering={listFade}>
            {/* Shown in the order received (rule 73c); never re-sorted here */}
            {topStocks.map((item) => {
              const tile = topTile(item, meta?.score_date);
              return (
                <PressableScale
                  key={item.symbol}
                  onPressIn={() => warmStock(item.symbol)}
                  onPress={() => router.push(`/stock/${item.symbol}`)}
                  accessibilityRole="button"
                  accessibilityLabel={tile.a11y}
                  accessibilityHint="Opens stock detail"
                  style={styles.row}
                  pressedStyle={styles.rowPressed}
                >
                  <View style={styles.tileLeft}>
                    <Text style={styles.ticker} numberOfLines={1} maxFontSizeMultiplier={1.6}>{tile.title}</Text>
                    {tile.subtitle ? (
                      <Text style={styles.descriptor} numberOfLines={1} maxFontSizeMultiplier={1.6}>{tile.subtitle}</Text>
                    ) : null}
                  </View>
                  <View style={styles.tileRight}>
                    {tile.price ? <Text style={styles.price} maxFontSizeMultiplier={1.6}>{tile.price}</Text> : null}
                    {tile.rise ? <Text style={styles.rise} maxFontSizeMultiplier={1.6}>{tile.rise}</Text> : null}
                  </View>
                </PressableScale>
              );
            })}
            </Animated.View>
            <Text style={styles.bottomLine} maxFontSizeMultiplier={1.6}>{topBottomLine(meta?.mv_conf)}</Text>
            </>
          )}
        </View>
      )}
    </ScrollView>
    <HowThisListWorksSheet visible={helpOpen} rankTotal={meta?.rank_total} tokens={tokens} onClose={closeHelp} />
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
    headerRow: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      marginBottom: 20,
    },
    wordmark: {
      fontSize: 30,
      fontWeight: '700',
      color: tokens.textPrimary,
    },
    headerIconButton: {
      width: 38,
      height: 38,
      borderRadius: 999,
      backgroundColor: tokens.elevatedSurface,
      alignItems: 'center',
      justifyContent: 'center',
    },
    searchField: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 8,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 12,
      paddingHorizontal: 16,
      marginBottom: 16,
    },
    searchInput: {
      flex: 1,
      color: tokens.textPrimary,
      paddingVertical: 16,
      fontSize: 15,
    },
    srOnly: {
      position: 'absolute',
      width: 1,
      height: 1,
      opacity: 0,
    },
    segmentedControl: {
      flexDirection: 'row',
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 12,
      padding: 4,
      marginBottom: 8,
    },
    segment: {
      flex: 1,
      minHeight: 44,
      paddingVertical: 14,
      alignItems: 'center',
      justifyContent: 'center',
      borderRadius: 10,
      backgroundColor: 'transparent',
    },
    segmentSelected: {
      backgroundColor: tokens.accent,
    },
    segmentPressed: {
      opacity: 0.7,
    },
    segmentText: {
      color: tokens.textSecondary,
      fontSize: 13,
      fontWeight: '600',
    },
    segmentTextSelected: {
      color: tokens.onAccent,
    },
    listSection: {
      gap: 0,
    },
    scoreTip: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      gap: 12,
      backgroundColor: tokens.secondarySurface,
      borderRadius: 10,
      paddingVertical: 12,
      paddingHorizontal: 12,
      marginBottom: 12,
    },
    scoreTipText: {
      flex: 1,
      fontSize: 13,
      color: tokens.textSecondary,
      lineHeight: 17,
    },
    sectionHeaderRow: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'space-between',
      marginBottom: 8,
    },
    sectionTitle: {
      fontSize: 19,
      fontWeight: '700',
      color: tokens.textPrimary,
    },
    row: {
      flexDirection: 'row',
      alignItems: 'center',
      paddingVertical: 16,
      borderBottomWidth: 1,
      borderBottomColor: tokens.dividerSubtle,
      gap: 12,
    },
    rowPressed: {
      opacity: 0.6,
    },
    refreshNote: {
      fontSize: 13,
      color: tokens.textSecondary,
      paddingBottom: 8,
    },
    resultMiddle: {
      flex: 1,
      gap: 4,
    },
    resultName: {
      fontSize: 13,
      color: tokens.textTertiary,
    },
    ticker: {
      fontSize: 16,
      fontWeight: '600',
      color: tokens.textPrimary,
    },
    descriptor: {
      fontSize: 13,
      color: tokens.textTertiary,
    },
    scoreColumn: {
      minWidth: 56,
      flexShrink: 0,
      alignItems: 'flex-end',
    },
    score: {
      fontSize: 22,
      fontWeight: '700',
      color: tokens.textPrimary,
      fontVariant: ['tabular-nums'],
    },
    statusLabel: {
      fontSize: 11,
      fontWeight: '600',
      marginTop: 4,
    },
    hintText: {
      fontSize: 15,
      color: tokens.textSecondary,
      paddingVertical: 24,
      textAlign: 'center',
    },
    searchLoadingRow: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 12,
      paddingVertical: 24,
      justifyContent: 'center',
    },
    errorBox: {
      padding: 20,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      alignItems: 'center',
      marginVertical: 12,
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
    errorRetry: {
      alignItems: 'center',
      alignSelf: 'stretch',
      minHeight: 44,
    },
    connectionLink: {
      marginTop: 8,
      minHeight: 44,
      justifyContent: 'center',
    },
    connectionLinkText: {
      color: tokens.accent,
      fontSize: 15,
      textDecorationLine: 'underline',
    },
    skeletonBlockTicker: {
      width: 80,
      height: 14,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
    },
    skeletonBlockDescriptor: {
      width: 120,
      height: 10,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
    },
    // Home top 10 tile (rule 73d): name and ticker left; price and rise level right, neutral colours only.
    tileLeft: {
      flex: 1,
      gap: 4,
    },
    // maxWidth (design/layout review 2027-01-02): at the largest text size on a 360 px phone a long rise line would
    // otherwise leave the name almost no room; it wraps onto a second line instead.
    tileRight: {
      flexShrink: 0,
      maxWidth: '62%',
      alignItems: 'flex-end',
      gap: 4,
    },
    price: {
      fontSize: 16,
      fontWeight: '600',
      color: tokens.textPrimary,
      fontVariant: ['tabular-nums'],
      textAlign: 'right',
    },
    rise: {
      fontSize: 13,
      color: tokens.textSecondary,
      fontVariant: ['tabular-nums'],
      textAlign: 'right',
    },
    // Heading row (rule 73h): the "?" follows the heading text; its 44 x 44 area centres the 18 pt icon.
    headingRow: {
      flexDirection: 'row',
      alignItems: 'center',
      minHeight: 44,
    },
    heading: {
      flexShrink: 1,
      fontSize: 15,
      fontWeight: '600',
      color: tokens.textPrimary,
    },
    helpButton: {
      flexShrink: 0,
      width: 44,
      height: 44,
      alignItems: 'center',
      justifyContent: 'center',
    },
    helpIconPressed: {
      opacity: 0.5,
    },
    dateLine: {
      fontSize: 13,
      color: tokens.textSecondary,
      marginTop: 2,
      marginBottom: SPACE.sm,
    },
    bottomLine: {
      fontSize: 13,
      lineHeight: 18,
      color: tokens.textTertiary,
      marginTop: SPACE.md,
    },
    skeletonBlockPrice: {
      width: 72,
      height: 16,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
    },
    skeletonBlockRise: {
      width: 96,
      height: 10,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
    },
  });
}
