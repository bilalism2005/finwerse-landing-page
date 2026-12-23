// Sends the app's API requests through a given fetch (in the app: Expo's native `expo/fetch`, the same transport Ask AI
// uses) instead of React Native's XMLHttpRequest. Owner report 2026-12-23: on mobile data the app's XHR requests to the API
// stopped reaching the server (no log line on Render) while Ask AI's expo/fetch requests from the same phone, at the same
// minute, did. Every request has a hard time limit (axios `timeout`) enforced by aborting the fetch.
// Kept free of React Native imports so it runs under `node --test`.
import { AxiosError, AxiosHeaders } from 'axios';
import type { AxiosAdapter, AxiosResponse, InternalAxiosRequestConfig } from 'axios';

type FetchLike = (url: string, init: { method: string; headers: Record<string, string>; body?: any; signal: AbortSignal }) => Promise<{
  status: number; statusText?: string; headers: { forEach: (cb: (value: string, key: string) => void) => void }; text: () => Promise<string>;
}>;

/** The default time limit when a request sets none (ms). */
export const DEFAULT_REQUEST_TIMEOUT_MS = 30_000;

function fullUrl(config: InternalAxiosRequestConfig): string {
  const base = (config.baseURL ?? '').replace(/\/+$/, '');
  const path = config.url ?? '';
  let url = /^https?:\/\//i.test(path) ? path : `${base}/${path.replace(/^\/+/, '')}`;
  const params = config.params as Record<string, unknown> | undefined;
  if (params) {
    const q = Object.entries(params)
      .filter(([, v]) => v !== undefined && v !== null)
      .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
      .join('&');
    if (q) url += (url.includes('?') ? '&' : '?') + q;
  }
  return url;
}

export function makeFetchAdapter(fetchImpl: FetchLike): AxiosAdapter {
  return async (config: InternalAxiosRequestConfig): Promise<AxiosResponse> => {
    const method = (config.method ?? 'get').toUpperCase();
    const headers: Record<string, string> = {};
    const flat = AxiosHeaders.from(config.headers as any).toJSON() as Record<string, unknown>;
    for (const [k, v] of Object.entries(flat)) {
      if (v !== undefined && v !== null && v !== false) headers[k] = String(v);
    }
    const ctrl = new AbortController();
    const outer = config.signal as AbortSignal | undefined;
    if (outer) {
      if (outer.aborted) ctrl.abort();
      else outer.addEventListener?.('abort', () => ctrl.abort());
    }
    const limit = config.timeout && config.timeout > 0 ? config.timeout : DEFAULT_REQUEST_TIMEOUT_MS;
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; ctrl.abort(); }, limit);
    try {
      const body = method === 'GET' || method === 'HEAD' || config.data === undefined ? undefined : config.data;
      const res = await fetchImpl(fullUrl(config), { method, headers, body, signal: ctrl.signal });
      const text = await res.text();
      const resHeaders: Record<string, string> = {};
      res.headers.forEach((value, key) => { resHeaders[key.toLowerCase()] = value; });
      const response: AxiosResponse = {
        data: text,                                   // axios' transformResponse parses JSON after the adapter
        status: res.status,
        statusText: res.statusText ?? '',
        headers: new AxiosHeaders(resHeaders) as any,
        config,
        request: null,
      };
      const ok = config.validateStatus ? config.validateStatus(res.status) : res.status >= 200 && res.status < 300;
      if (ok) return response;
      throw new AxiosError(`Request failed with status code ${res.status}`,
        res.status >= 500 ? AxiosError.ERR_BAD_RESPONSE : AxiosError.ERR_BAD_REQUEST, config, null, response);
    } catch (e: any) {
      if (e instanceof AxiosError) throw e;
      if (timedOut) throw new AxiosError(`timeout of ${limit}ms exceeded`, AxiosError.ECONNABORTED, config, null);
      if (ctrl.signal.aborted) throw new AxiosError('canceled', AxiosError.ERR_CANCELED, config, null);
      throw new AxiosError(e?.message ?? 'Network Error', AxiosError.ERR_NETWORK, config, null);
    } finally {
      clearTimeout(timer);
    }
  };
}
