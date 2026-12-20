// The only place that imports `expo/fetch` (a streaming fetch for Expo SDK 57).
import { fetch as expoFetch } from 'expo/fetch';
import { getSupabase } from '@finwerse/shared';
import { API_BASE_URL } from '../api/client';
import type { StreamDeps } from './streamClient';

export const defaultStreamDeps: StreamDeps = {
  fetchImpl: (url, init) => expoFetch(url, init) as Promise<any>,
  baseUrl: API_BASE_URL,
  getToken: async () => {
    try {
      const { data: { session } } = await getSupabase().auth.getSession();
      return session?.access_token ?? null;
    } catch {
      return null;
    }
  },
};
