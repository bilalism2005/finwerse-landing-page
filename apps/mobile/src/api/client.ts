import axios from 'axios';
import { fetch as expoFetch } from 'expo/fetch';
import { sessionQuick } from '@finwerse/shared';
import { makeFetchAdapter } from './fetchAdapter';

const isProd = process.env.APP_ENV === 'production';
export const API_BASE_URL = isProd
  ? 'https://finwerse-api.onrender.com'
  : 'https://finwerse-api-staging.onrender.com';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000, // 30 seconds for cold-start tolerance
  // Sent through Expo's native fetch (as Ask AI is), not React Native's XMLHttpRequest: on mobile data the XHR requests
  // stopped reaching the server while Ask AI's requests from the same phone did (owner report 2026-12-23).
  adapter: makeFetchAdapter(expoFetch as any),
});

// Attach the Supabase access token to every request so the backend can
// verify the authenticated user.
apiClient.interceptors.request.use(async (config) => {
  try {
    // Never waits more than a few seconds for the sign-in (a slow renewal used to hold every request back with no limit).
    const session = await sessionQuick();
    if (session?.access_token) {
      config.headers.Authorization = `Bearer ${session.access_token}`;
    }
  } catch {
    // Supabase not yet initialised — proceed without token
  }
  return config;
});

// "Has it changed?" (UI pass 2026-12-22): the server fingerprints read answers (ETag). The last answer per URL is kept
// IN MEMORY only (nothing more is saved on the phone); the fingerprint goes back with the next
// request, and an empty 304 ("unchanged") is answered from that copy. Cleared on Sign Out.
const etags = new Map<string, { etag: string; data: unknown }>();
// Keyed by address only: axios runs this before the login token is attached. One account at a time is signed in, and
// the map is wiped on Sign Out; the server's fingerprint is of that user's own answer, so it cannot match another's.
const etagKey = (config: any) => `${config.baseURL ?? ''}${config.url ?? ''}`;
export function clearEtags() { etags.clear(); }

apiClient.interceptors.request.use((config) => {
  if ((config.method ?? 'get').toLowerCase() === 'get') {
    const hit = etags.get(etagKey(config));
    if (hit) config.headers['If-None-Match'] = hit.etag;
  }
  return config;
});

apiClient.interceptors.response.use((response) => {
  const tag = response.headers?.etag;
  if (tag && (response.config.method ?? 'get').toLowerCase() === 'get') {
    etags.set(etagKey(response.config), { etag: tag, data: response.data });
  }
  return response;
});

// Auto-retry once on 502/503/504 or network timeout during cold start
apiClient.interceptors.response.use(
  (response) => response,
  async (error) => {
    const config = error.config;
    if (error.response?.status === 304 && config) {
      const hit = etags.get(etagKey(config));
      if (hit) return { ...error.response, status: 200, data: hit.data, config };
    }
    if (!config || config._retry) {
      return Promise.reject(error);
    }
    
    // If it's a timeout or server waking up (502/503/504)
    if (error.code === 'ECONNABORTED' || (error.response && [502, 503, 504].includes(error.response.status))) {
      config._retry = true;
      console.warn('API cold-start/timeout detected, retrying request once...');
      return apiClient(config);
    }
    return Promise.reject(error);
  }
);

// Non-blocking background health check to pre-warm the backend on app start
export function warmUpBackend() {
  apiClient.get('/').catch(() => {});
}

export default apiClient;

