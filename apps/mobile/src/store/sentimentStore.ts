import { create } from 'zustand';
import { currentUserId, loadWithCache } from '../cache/cache';
import apiClient from '../api/client';

export interface Article {
  id: number;
  stock_symbol: string;
  article_date: string;
  polarity: number;
  source_url: string;
  headline: string;
  /** 2026-12-27 additions (spec/api.md sentiment-feed); optional because production may run older API code. */
  sentiment_label?: 'positive' | 'neutral' | 'negative' | null;
  relevance?: 'subject' | 'mentioned' | 'not_relevant' | null;
  other_symbols?: string[];
}

interface SentimentState {
  articles: Article[];
  isLoading: boolean;
  error: string | null;
  /** Newest story date from GET /sentiment-feed/freshness: undefined while unknown, null when there are none. */
  newestArticleDate: string | null | undefined;
  /** True when the freshness call failed (older API without the endpoint, or offline). */
  freshnessFailed: boolean;
  fetchFreshness: () => Promise<void>;
  fetchMarketNews: () => Promise<void>;
  fetchPortfolioSentiment: () => Promise<void>;
  searchSentiment: (query: string) => Promise<void>;
}

export const useSentimentStore = create<SentimentState>((set) => ({
  articles: [],
  isLoading: false,
  error: null,
  newestArticleDate: undefined,
  freshnessFailed: false,

  fetchFreshness: async () => {
    try {
      const { data } = await apiClient.get('/sentiment-feed/freshness');
      const d = data?.newest_article_date;
      set({ newestArticleDate: typeof d === 'string' ? d : null, freshnessFailed: false });
    } catch {
      set({ freshnessFailed: true });
    }
  },

  fetchMarketNews: async () => {
    // Saved copy at once, fresh one behind it (UI pass 2026-12-22). Market news is the same for everyone.
    await loadWithCache('news:market', async () => (await apiClient.get('/sentiment-feed/market')).data,
      (articles) => set({ articles, isLoading: false }),
      (hasSaved) => set({ isLoading: !hasSaved, error: null }),
      (err, hasSaved) => set(hasSaved ? { isLoading: false } : { error: err.message || 'Failed to fetch market news', isLoading: false }));
  },

  fetchPortfolioSentiment: async () => {
    const uid = await currentUserId();
    await loadWithCache(uid ? `news:portfolio:${uid}` : null, async () => (await apiClient.get('/sentiment-feed/portfolio')).data,
      (articles) => set({ articles, isLoading: false }),
      (hasSaved) => set({ isLoading: !hasSaved, error: null }),
      (err, hasSaved) => set(hasSaved ? { isLoading: false } : { error: err.message || 'Failed to fetch portfolio sentiment', isLoading: false }));
  },

  searchSentiment: async (query: string) => {
    if (!query.trim()) return;
    set({ isLoading: true, error: null });
    try {
      const response = await apiClient.get(`/sentiment-feed/search?q=${encodeURIComponent(query)}`);
      set({ articles: response.data, isLoading: false });
    } catch (err: any) {
      set({ error: err.message || 'Failed to search sentiment', isLoading: false });
    }
  },
}));
