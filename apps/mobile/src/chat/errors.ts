// Friendly, simple-English failures for the Ask AI v2 endpoints. Pure functions, no React.

export interface ChatFailure {
  code: string;
  message: string;
  retryable: boolean;
  retryAfterSeconds?: number;
  noticeVersion?: string;
}

export function formatWait(seconds: number): string {
  const s = Math.max(1, Math.round(seconds));
  if (s < 60) return `${s} second${s === 1 ? '' : 's'}`;
  const m = Math.ceil(s / 60);
  if (m < 60) return `${m} minute${m === 1 ? '' : 's'}`;
  const h = Math.ceil(m / 60);
  return `${h} hour${h === 1 ? '' : 's'}`;
}

export const NETWORK_FAILURE: ChatFailure = {
  code: 'network',
  message: "I couldn't reach Finwerse. Check your connection and try again.",
  retryable: true,
};

export const UNAVAILABLE_FAILURE: ChatFailure = {
  code: 'not_configured',
  message: "Ask AI isn't available right now. Please try again later.",
  retryable: true,
};

function unwrap(body: any): any {
  if (body && typeof body === 'object' && body.detail && typeof body.detail === 'object') return body.detail;
  return body && typeof body === 'object' ? body : {};
}

export function failureFromHttp(
  status: number,
  body: unknown,
  retryAfterHeader: string | null | undefined,
  ctx: { hasThread?: boolean } = {},
): ChatFailure {
  const b = unwrap(body);
  switch (status) {
    case 401:
      return { code: 'unauthenticated', message: 'Your session has ended. Please sign in again.', retryable: false };
    case 403:
      if (b.code === 'notice_required') {
        return {
          code: 'notice_required',
          message: 'Please read and accept the Ask AI notice to continue.',
          retryable: false,
          noticeVersion: typeof b.current_notice_version === 'string' ? b.current_notice_version : undefined,
        };
      }
      return { code: 'forbidden', message: "You don't have access to Ask AI right now.", retryable: false };
    case 404:
      if (ctx.hasThread) {
        return { code: 'thread_not_found', message: "I couldn't find that chat. Start a new chat to continue.", retryable: false };
      }
      return { ...UNAVAILABLE_FAILURE, code: 'unavailable' };
    case 409:
      return { code: 'thread_busy', message: "I'm still working on your last message. Please wait a moment and try again.", retryable: true };
    case 410:
      return { code: 'pending_expired', message: 'This question has expired. Please ask again.', retryable: false };
    case 413:
    case 422:
      return { code: 'invalid_request', message: "That message couldn't be sent. Try a shorter or simpler message.", retryable: false };
    case 429: {
      const fromBody = typeof b.retry_after_seconds === 'number' ? b.retry_after_seconds : undefined;
      const header = retryAfterHeader != null ? Number(retryAfterHeader) : NaN;
      const secs = fromBody ?? (Number.isFinite(header) ? header : undefined);
      const wait = secs != null ? ` Please try again in about ${formatWait(secs)}.` : ' Please try again in a little while.';
      return { code: 'rate_limited', message: `You've reached the limit for now.${wait}`, retryable: true, retryAfterSeconds: secs };
    }
    case 503:
      return UNAVAILABLE_FAILURE;
    default:
      if (status >= 500) {
        return { code: 'internal', message: 'Something went wrong on our side. Please try again.', retryable: true };
      }
      return { code: 'unknown', message: "Something didn't work. Please try again.", retryable: true };
  }
}

/** The `error` SSE event already carries a plain-language message; trust it, fall back if empty. */
export function failureFromErrorEvent(e: { code?: string; message?: string; retryable?: boolean }): ChatFailure {
  return {
    code: e.code || 'internal',
    message: e.message && e.message.trim() ? e.message : 'Something went wrong. Please try again.',
    retryable: e.retryable !== false,
  };
}

/** Map an axios error (or a missing response, meaning no network) to a ChatFailure. */
export function failureFromAxios(err: any, ctx: { hasThread?: boolean } = {}): ChatFailure {
  const r = err?.response;
  if (!r) return NETWORK_FAILURE;
  const ra = r.headers?.['retry-after'] ?? r.headers?.['Retry-After'] ?? null;
  return failureFromHttp(r.status, r.data, ra, ctx);
}
