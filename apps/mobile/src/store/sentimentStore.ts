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
}

interface SentimentState {
  articles: Article[];
  isLoading: boolean;
  error: string | null;
  fetchMarketNews: () => Promise<void>;
  fetchPortfolioSentiment: () => Promise<void>;
  searchSentiment: (query: string) => Promise<void>;
}

export const useSentimentStore = create<SentimentState>((set) => ({
  articles: [],
  isLoading: false,
  error: null,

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
