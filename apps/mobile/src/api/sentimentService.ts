import { apiClient } from './client';

export interface ArticleDetail {
  id: number;
  stock_symbol: string;
  article_date: string;
  polarity: number;
  source_url: string;
  headline: string;
  full_text: string | null;
  summary: string | null;
  /** 2026-12-27 additions (spec/api.md); optional because production may run older API code. */
  sentiment_label?: 'positive' | 'neutral' | 'negative' | null;
  relevance?: 'subject' | 'mentioned' | null;
  also_mentioned?: string[];
  other_symbols?: string[];
}

/**
 * Fetch-on-tap full detail for a single Sentiment Feed article.
 * spec/api.md `GET /sentiment-feed/article/{id}` — no auth, 404 if not found.
 */
export async function getArticleDetail(id: number | string): Promise<ArticleDetail> {
  const res = await apiClient.get(`/sentiment-feed/article/${id}`);
  return res.data;
}
