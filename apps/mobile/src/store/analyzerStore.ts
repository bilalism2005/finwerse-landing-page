import { create } from 'zustand';
import { currentUserId, loadWithCache } from '../cache/cache';
import apiClient from '../api/client';
import { readAnalyzerError, type AnalyzerError } from '../impulse/impulseCopy';

interface TradeSide {
  buy_date: string;
  buy_price: number;
  sell_date: string;
  sell_price: number;
  profit: number;
}

export interface ImpulseTrade {
  id: string;
  stock_symbol: string;
  quantity: number;
  /** Missing on older API code for the case where both dates matched the rule (impulse-analyzer.md I2). */
  actual?: TradeSide;
  counterfactual?: TradeSide;
  rupee_cost: number;
  /** 2026-12-27 additions (spec/api.md analyzer endpoints); optional because production may run older API code. */
  input_symbol?: string;
  bucket?: 'short' | 'medium' | 'long';
  zero_cost_reason?: 'matched_rule' | 'no_rule_date' | 'rule_dates_not_better' | null;
}

export interface CustomTradeInput {
  stock_symbol: string;
  buy_price: number;
  buy_date: string;
  sell_price: number;
  sell_date: string;
  quantity: number;
  intended_holding_period?: string;
}

interface AnalyzerState {
  impulseTrades: ImpulseTrade[];
  totalCost: number;
  isLoading: boolean;
  error: string | null;
  /** A custom-trade problem the server named (422 not_trading_day / sell_before_buy): shown under that field. */
  fieldError: Extract<AnalyzerError, { kind: 'field' }> | null;
  fetchAnalyzerData: () => Promise<void>;
  /** Resolves true when results arrived. */
  analyzeCustomTrades: (trades: CustomTradeInput[]) => Promise<boolean>;
}

export const useAnalyzerStore = create<AnalyzerState>((set) => ({
  impulseTrades: [],
  totalCost: 0,
  isLoading: false,
  error: null,
  fieldError: null,

  fetchAnalyzerData: async () => {
    // Saved copy for this user at once, fresh one behind it (UI pass 2026-12-22).
    const uid = await currentUserId();
    await loadWithCache(uid ? `impulse:${uid}` : null, async () => (await apiClient.get('/analyzer/impulse')).data,
      (d: any) => set({ impulseTrades: d.trades, totalCost: d.total_cost, isLoading: false }),
      (hasSaved) => set({ isLoading: !hasSaved, error: null, fieldError: null }),
      (err, hasSaved) => set(hasSaved ? { isLoading: false } : { error: err.message || 'Failed to fetch analyzer data', isLoading: false }));
  },

  analyzeCustomTrades: async (trades: CustomTradeInput[]) => {
    set({ isLoading: true, error: null, fieldError: null });
    try {
      const response = await apiClient.post('/analyzer/custom-impulse', { trades });
      set({
        impulseTrades: Array.isArray(response.data?.trades) ? response.data.trades : [],
        totalCost: typeof response.data?.total_cost === 'number' ? response.data.total_cost : 0,
        isLoading: false,
      });
      return true;
    } catch (err: unknown) {
      const e = readAnalyzerError(err);
      if (e.kind === 'field') set({ fieldError: e, error: null, isLoading: false });
      else set({ error: e.message, fieldError: null, isLoading: false });
      return false;
    }
  },
}));
