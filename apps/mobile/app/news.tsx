import { useEffect, useMemo, useState } from 'react';
import { PressableScale } from '../components/ui/PressableScale';
import {
  View,
  Text,
  StyleSheet,
  FlatList,
  TextInput,
  RefreshControl,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';
import { useSentimentStore, Article } from '../src/store/sentimentStore';
import { IconSymbol } from '../components/ui/IconSymbol';
import { useResolvedMode, useThemeTokens } from '../src/store/themeStore';
import type { ThemeTokens } from '../src/theme/tokens';
import { withAlphaFraction as withAlpha } from '../src/theme/color';
import { extractDomain } from '../src/utils/url';
import {
  SEARCH_PLACEHOLDER, SENTIMENT_WHO, extraSymbols, feedRows, freshnessLines, newestDate, sentimentBadge, type FeedRow,
} from '../src/news/newsCopy';

const SKELETON_ROWS = [0, 1, 2, 3, 4, 5];

export default function SentimentFeedScreen() {
  const tokens = useThemeTokens();
  const mode = useResolvedMode();
  const styles = useMemo(() => createStyles(tokens), [tokens]);
  const router = useRouter();
  const {
    articles, isLoading, error, fetchMarketNews, fetchPortfolioSentiment, searchSentiment,
    newestArticleDate, freshnessFailed, fetchFreshness,
  } = useSentimentStore();
  const [searchQuery, setSearchQuery] = useState('');
  const [activeTab, setActiveTab] = useState<'all' | 'portfolio'>('all');
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    loadNews();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab]);

  useEffect(() => { void fetchFreshness(); }, [fetchFreshness]);

  // N19. If the server has no freshness endpoint yet (older API), fall back to the newest date in the market list.
  const [marketNewest, setMarketNewest] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    if (activeTab === 'all' && !searchQuery.trim() && articles.length) setMarketNewest(newestDate(articles));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [articles]);
  const fresh = freshnessLines(freshnessFailed && newestArticleDate === undefined ? marketNewest : newestArticleDate, new Date());
  const rows = useMemo(() => feedRows(articles), [articles]);

  // Type-ahead search, matching Home's pattern (spec/ui.md design-audit finding: News
  // previously only searched on Enter/submit while Home searched on every keystroke --
  // same visual affordance, different behavior). onSubmitEditing below still fires
  // immediately on Enter as a snappier path; this debounce covers everything else,
  // including backspacing back to empty (reloads the default feed, same as clearSearch).
  useEffect(() => {
    const trimmed = searchQuery.trim();

    let cancelled = false;
    const timer = setTimeout(() => {
      if (cancelled) return;
      if (trimmed.length === 0) {
        loadNews();
      } else if (trimmed.length >= 2) {
        searchSentiment(trimmed);
      }
    }, 300);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchQuery]);

  const loadNews = async () => {
    if (activeTab === 'all') {
      await fetchMarketNews();
    } else {
      await fetchPortfolioSentiment();
    }
  };

  const reload = async () => {
    if (searchQuery.trim()) {
      await searchSentiment(searchQuery);
    } else {
      await loadNews();
    }
  };

  const onRefresh = async () => {
    setRefreshing(true);
    await reload();
    setRefreshing(false);
  };

  const handleSearch = () => {
    if (searchQuery.trim()) {
      searchSentiment(searchQuery);
    } else {
      loadNews();
    }
  };

  const clearSearch = () => {
    setSearchQuery('');
    loadNews();
  };

  const toneColor = { positive: tokens.positive, warning: tokens.warning, negative: tokens.negative } as const;

  const renderRow = ({ item: row }: { item: FeedRow<Article> }) => {
    if (row.kind === 'header') {
      return <Text maxFontSizeMultiplier={1.6} style={styles.sectionHeader} accessibilityRole="header">{row.title}</Text>;
    }
    return renderArticle(row.item);
  };

  const renderArticle = (item: Article) => {
    // N15: a label only when the row was re-scored; nothing (and no reserved space) otherwise.
    const label = sentimentBadge(item.sentiment_label);
    const badge = label ? { label: label.word, color: toneColor[label.tone] } : null;
    const extras = extraSymbols(item.stock_symbol, item.other_symbols);
    const domain = extractDomain(item.source_url);
    const dateStr = item.article_date
      ? new Date(item.article_date).toLocaleDateString('en-IN', {
          day: 'numeric',
          month: 'short',
          year: 'numeric',
        })
      : 'Recent';

    return (
      <PressableScale pressedStyle={{ opacity: 0.85 }}
        style={styles.articleRow}
        onPress={() => router.push(`/article/${item.id}`)}
        accessibilityRole="button"
        accessibilityLabel={[item.stock_symbol, ...extras, badge ? `${badge.label} news` : null, item.headline, dateStr].filter(Boolean).join(', ')}
        accessibilityHint="Opens the article"
      >
        <View style={styles.cardHeader}>
          <View style={styles.symbolRow}>
            <View style={styles.symbolBadge}>
              <Text style={styles.symbolText}>{item.stock_symbol}</Text>
            </View>
            {extras.map((sym) => (
              <View key={sym} style={styles.symbolBadge}>
                <Text style={styles.symbolText}>{sym}</Text>
              </View>
            ))}
          </View>
          {badge ? (
          <View
            style={[
              styles.sentimentBadge,
              {
                // Negative (tokens.negative) in dark mode: 0.15 alpha over canvas computes to
                // 4.30:1 against the badge's own bright-coral text (verified via WCAG math),
                // just under the 4.5:1 this 11px/600-weight text needs. A lower alpha pulls
                // the tint closer to the (darker) canvas instead of the bright text, which
                // raises contrast here -- but would LOWER it for the light-theme badges (a
                // lighter canvas there), so this is scoped to dark-mode Negative specifically.
                // Light theme: solid elevatedSurface (negative 6.35 / positive 6.41 / warning 6.38) with the
                // semantic tint carried by the border; tints over the tan canvas were only ~3.7-3.85:1.
                backgroundColor:
                  mode === 'light'
                    ? tokens.elevatedSurface
                    : withAlpha(badge.color, badge.label === 'Negative' ? 0.118 : 0.15),
                borderColor: withAlpha(badge.color, mode === 'light' ? 0.3 : 0.35),
              },
            ]}
          >
            <View style={[styles.badgeDot, { backgroundColor: badge.color }]} />
            <Text style={[styles.badgeText, { color: badge.color }]}>{badge.label}</Text>
          </View>
          ) : null}
        </View>

        <Text style={styles.headline} numberOfLines={3}>
          {item.headline}
        </Text>

        <View style={styles.cardFooter}>
          <Text style={styles.sourceText} numberOfLines={1}>
            {domain}
          </Text>
          <Text style={styles.dateText}>{dateStr}</Text>
        </View>
      </PressableScale>
    );
  };

  const showSkeleton = isLoading && !refreshing;
  const showError = !showSkeleton && !!error && articles.length === 0;

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      {/* Header row */}
      <View style={styles.header}>
        <Text style={styles.headerTitle}>Market News</Text>
        {/* N19: the newest story's date (the old live-feed subtitle is gone); a note when nothing new has come for over 2 days */}
        <Text maxFontSizeMultiplier={1.6} style={styles.headerSubtitle} accessibilityLiveRegion="polite">{fresh.subtitle}</Text>
        {fresh.pausedNote ? (
          <View style={styles.pausedRow} accessible accessibilityLabel={fresh.pausedNote}>
            <IconSymbol name="info.circle" size={16} color={tokens.warning} />
            <Text maxFontSizeMultiplier={1.6} style={styles.pausedText}>{fresh.pausedNote}</Text>
          </View>
        ) : null}
      </View>

      {/* Mode switcher */}
      <View style={styles.segmentedControl}>
        <PressableScale pressedStyle={{ opacity: 0.85 }}
          style={[styles.segment, activeTab === 'all' && styles.segmentSelected]}
          onPress={() => {
            setActiveTab('all');
            setSearchQuery('');
          }}
        >
          <Text style={[styles.segmentText, activeTab === 'all' && styles.segmentTextSelected]}>
            All Market News
          </Text>
        </PressableScale>
        <PressableScale pressedStyle={{ opacity: 0.85 }}
          style={[styles.segment, activeTab === 'portfolio' && styles.segmentSelected]}
          onPress={() => {
            setActiveTab('portfolio');
            setSearchQuery('');
          }}
        >
          <Text style={[styles.segmentText, activeTab === 'portfolio' && styles.segmentTextSelected]}>
            My Portfolio News
          </Text>
        </PressableScale>
      </View>

      {/* N16: who sets the label */}
      <Text maxFontSizeMultiplier={1.6} style={styles.whoText}>{SENTIMENT_WHO}</Text>

      {/* Search field */}
      <View style={styles.searchField}>
        <IconSymbol name="magnifyingglass" size={18} color={tokens.textTertiary} />
        <TextInput
          style={styles.searchInput}
          placeholder={SEARCH_PLACEHOLDER}
          numberOfLines={1}
          accessibilityLabel={SEARCH_PLACEHOLDER}
          placeholderTextColor={tokens.textTertiary}
          value={searchQuery}
          onChangeText={setSearchQuery}
          onSubmitEditing={handleSearch}
          returnKeyType="search"
          autoCapitalize="characters"
          autoCorrect={false}
        />
        {searchQuery.length > 0 && (
          <PressableScale pressedStyle={{ opacity: 0.85 }}
            onPress={clearSearch}
            style={styles.clearBtn}
            hitSlop={6}
            accessibilityRole="button"
            accessibilityLabel="Clear search"
          >
            <IconSymbol name="xmark.circle.fill" size={18} color={tokens.textTertiary} />
          </PressableScale>
        )}
      </View>

      {showSkeleton ? (
        <View style={styles.listContent}>
          {SKELETON_ROWS.map((i) => (
            <View key={i} style={styles.articleRow}>
              <View style={styles.cardHeader}>
                <View style={styles.skeletonSymbolBadge} />
                <View style={styles.skeletonSentimentBadge} />
              </View>
              <View style={styles.skeletonHeadlineLineFull} />
              <View style={styles.skeletonHeadlineLineShort} />
              <View style={styles.cardFooter}>
                <View style={styles.skeletonFooterLine} />
                <View style={styles.skeletonFooterLineShort} />
              </View>
            </View>
          ))}
        </View>
      ) : showError ? (
        <View style={styles.listContent}>
          <PressableScale pressedStyle={{ opacity: 0.85 }} style={styles.errorBox} onPress={reload}>
            <Text style={styles.errorText}>Couldn't load the news feed. Please try again.</Text>
            <Text style={styles.retryText}>Tap to Retry</Text>
          </PressableScale>
        </View>
      ) : (
        <FlatList
          data={rows}
          keyExtractor={(row, i) => (row.kind === 'header' ? `header-${i}` : `${row.item.id}-${row.item.relevance ?? ''}`)}
          renderItem={renderRow}
          contentContainerStyle={styles.listContent}
          refreshControl={
            <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={tokens.accent} />
          }
          ListEmptyComponent={
            <View style={styles.emptyState}>
              <IconSymbol name="newspaper.fill" size={40} color={tokens.textTertiary} />
              <Text style={styles.emptyTitle}>No Articles Found</Text>
              <Text style={styles.emptyText}>
                {searchQuery
                  ? `No news recorded matching "${searchQuery}".`
                  : 'Pull down to refresh latest market news.'}
              </Text>
            </View>
          }
        />
      )}
    </SafeAreaView>
  );
}

function createStyles(tokens: ThemeTokens) {
  return StyleSheet.create({
    container: { flex: 1, backgroundColor: tokens.canvas },
    header: { paddingHorizontal: 20, paddingTop: 12, paddingBottom: 10 },
    headerTitle: { fontSize: 30, fontWeight: '700', color: tokens.textPrimary },
    headerSubtitle: { fontSize: 13, color: tokens.textSecondary, marginTop: 3 },
    segmentedControl: {
      flexDirection: 'row',
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 12,
      padding: 4,
      marginHorizontal: 20,
      marginBottom: 12,
    },
    segment: {
      flex: 1,
      paddingVertical: 12,
      alignItems: 'center',
      borderRadius: 10,
      backgroundColor: 'transparent',
    },
    segmentSelected: { backgroundColor: tokens.accent },
    segmentText: { fontSize: 13, fontWeight: '600', color: tokens.textSecondary },
    segmentTextSelected: { color: tokens.onAccent },
    searchField: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 8,
      backgroundColor: tokens.elevatedSurface,
      marginHorizontal: 20,
      marginBottom: 12,
      paddingHorizontal: 16,
      borderRadius: 12,
    },
    searchInput: { flex: 1, color: tokens.textPrimary, paddingVertical: 16, fontSize: 15 },
    clearBtn: { padding: 4 },
    listContent: { paddingHorizontal: 20, paddingBottom: 40 },
    articleRow: {
      paddingVertical: 16,
      borderBottomWidth: 1,
      borderBottomColor: tokens.dividerSubtle,
    },
    cardHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, gap: 8 },
    symbolRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, flexShrink: 1 },
    pausedRow: { flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 6 },
    pausedText: { fontSize: 13, color: tokens.warning, flexShrink: 1 },
    whoText: { fontSize: 12, lineHeight: 16, color: tokens.textTertiary, marginHorizontal: 20, marginTop: -4, marginBottom: 12 },
    sectionHeader: {
      fontSize: 12,
      fontWeight: '600',
      color: tokens.textTertiary,
      textTransform: 'uppercase',
      letterSpacing: 0.4,
      marginTop: 24,
      marginBottom: 4,
    },
    symbolBadge: {
      backgroundColor: tokens.elevatedSurface,
      paddingHorizontal: 12,
      paddingVertical: 4,
      borderRadius: 8,
    },
    symbolText: { fontSize: 13, fontWeight: '700', color: tokens.textPrimary, letterSpacing: 0.5 },
    sentimentBadge: {
      flexDirection: 'row',
      alignItems: 'center',
      paddingHorizontal: 8,
      paddingVertical: 4,
      borderRadius: 8,
      borderWidth: 1,
      gap: 4,
    },
    badgeDot: { width: 6, height: 6, borderRadius: 3 },
    badgeText: { fontSize: 11, fontWeight: '600' },
    headline: { fontSize: 15, fontWeight: '600', color: tokens.textPrimary, lineHeight: 21, marginBottom: 12 },
    cardFooter: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 12 },
    sourceText: { fontSize: 13, color: tokens.textTertiary, fontWeight: '500', flexShrink: 1 },
    dateText: { fontSize: 13, color: tokens.textTertiary },
    errorBox: {
      padding: 20,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      alignItems: 'center',
      marginTop: 12,
    },
    errorText: { color: tokens.negative, fontSize: 15, marginBottom: 8, textAlign: 'center' },
    retryText: { color: tokens.accent, fontSize: 15, fontWeight: '600' },
    emptyState: { padding: 40, alignItems: 'center', marginTop: 32 },
    emptyTitle: { color: tokens.textPrimary, fontSize: 16, fontWeight: '700', marginTop: 12 },
    emptyText: { color: tokens.textSecondary, fontSize: 13, textAlign: 'center', marginTop: 8, lineHeight: 18 },
    // Skeleton loading state (item 5, spec/ui.md → Screen: Market News) — matches populated row shape.
    skeletonSymbolBadge: { width: 56, height: 22, borderRadius: 8, backgroundColor: tokens.elevatedSurface },
    skeletonSentimentBadge: { width: 72, height: 22, borderRadius: 8, backgroundColor: tokens.elevatedSurface },
    skeletonHeadlineLineFull: {
      width: '100%',
      height: 14,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
      marginBottom: 8,
    },
    skeletonHeadlineLineShort: {
      width: '60%',
      height: 14,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
      marginBottom: 12,
    },
    skeletonFooterLine: { width: 90, height: 10, borderRadius: 4, backgroundColor: tokens.elevatedSurface },
    skeletonFooterLineShort: { width: 60, height: 10, borderRadius: 4, backgroundColor: tokens.elevatedSurface },
  });
}
