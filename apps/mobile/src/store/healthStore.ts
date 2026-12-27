import { create } from 'zustand';
import { currentUserId, readCache, writeCache } from '../cache/cache';
import { apiClient } from '../api/client';
import { HoldingPeriod } from './portfolioStore';

export interface StockHealthInfo {
  stock_symbol: string;
  quantity: number;
  avg_price: number;
  invested_value: number;
  weight: number;
  overall_score: number | null;
  technical_score: number | null;
  safety_score: number | null;
  sentiment_score: string | null;
  sector: string | null;
}

export interface SectorInfo {
  sector: string;
  invested_value: number;
  weight: number;
}

export interface PortfolioHealthData {
  overall_score: number;
  technical_score: number;
  safety_score: number;
  sentiment_score: number | null;
  green_score: number;
  red_score: number;
  diversification_score: number;
  sector_summary_sentence: string;
  sectors: SectorInfo[];
  /** Share (0-1) of money in holdings with no sector on record; left out of `sectors`. Older API: missing. */
  no_sector_weight?: number;
  holdings: StockHealthInfo[];
}

interface HealthState {
  healthData: PortfolioHealthData | null;
  loading: boolean;
  error: string | null;
  bottleneckReport: string | null;
  bottleneckLoading: boolean;
  bottleneckError: string | null;
  
  fetchHealth: (timeframe: HoldingPeriod) => Promise<void>;
  generateBottleneckReport: (timeframe: HoldingPeriod) => Promise<void>;
  clearBottleneckReport: () => void;
}

let reportRequest = 0;

export const useHealthStore = create<HealthState>((set) => ({
  healthData: null,
  loading: false,
  error: null,
  bottleneckReport: null,
  bottleneckLoading: false,
  bottleneckError: null,

  fetchHealth: async (timeframe: HoldingPeriod) => {
    // The last saved copy for this user and timeframe shows at once; a fresh one replaces it quietly
    // (UI pass 2026-12-22). The placeholder appears only when nothing is saved yet.
    const uid = await currentUserId();
    const key = uid ? `health:${uid}:${timeframe}` : null;
    const saved = key ? await readCache<PortfolioHealthData>(key) : null;
    set(saved ? { healthData: saved.data, loading: false, error: null } : { loading: true, error: null });
    try {
      const { data } = await apiClient.get<PortfolioHealthData>(`/portfolio/health?timeframe=${timeframe}`);
      if (key) writeCache(key, data);
      set({ healthData: data, loading: false });
    } catch (err: any) {
      if (saved) set({ loading: false });          // keep showing the saved copy
      else set({ error: err.message || "Failed to load health data", loading: false });
    }
  },

  generateBottleneckReport: async (timeframe: HoldingPeriod) => {
    // spec/ui.md "Health fixes" 2026-12-27: the right path is /portfolio/health/bottleneck-report (routers/health.py prefix
    // "/portfolio/health"); the old "/portfolio/bottleneck-report" was a dead path. A reply for an older request (the
    // timeframe changed, or the card was cleared) is dropped.
    const id = ++reportRequest;
    set({ bottleneckLoading: true, bottleneckError: null, bottleneckReport: null });
    try {
      const { data } = await apiClient.post<{ report: string }>('/portfolio/health/bottleneck-report', { timeframe }, { timeout: 60_000 });
      if (id !== reportRequest) return;
      const report = typeof data?.report === 'string' ? data.report.trim() : '';
      if (!report) set({ bottleneckError: "Couldn't make the report. Please try again.", bottleneckLoading: false });
      else set({ bottleneckReport: report, bottleneckLoading: false });
    } catch {
      if (id !== reportRequest) return;
      set({ bottleneckError: "Couldn't make the report. Please try again.", bottleneckLoading: false });
    }
  },
  
  clearBottleneckReport: () => { reportRequest++; set({ bottleneckReport: null, bottleneckError: null, bottleneckLoading: false }); }
}));
