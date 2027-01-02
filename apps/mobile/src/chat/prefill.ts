// The one-time `ask` route parameter of the Ask AI tab (spec/capabilities/ask-ai-chatbot.md K2, 2026-12-27).
// Pure, so `npm run test:chat` covers it.

export const MAX_ASK_CHARS = 300;

/**
 * The text to put into the message box for an `ask` parameter, or null to leave the box alone.
 * The prefill is used only when the box is empty (text the user typed is never replaced); it is trimmed and capped at
 * 300 characters. Never sends anything.
 */
export function prefillText(current: string, ask: unknown): string | null {
  const raw = Array.isArray(ask) ? ask[0] : ask;
  if (typeof raw !== 'string') return null;
  const q = raw.trim().slice(0, MAX_ASK_CHARS).trim();
  if (!q) return null;
  if (current.trim().length > 0) return null;
  return q;
}

/**
 * Stock Detail's question (K3, 2027-01-02): the page no longer shows the Finwerse score, so the question does not say
 * "this score". `range` is the News mood card's selected tab, e.g. "1-4 months".
 */
export function stockQuestion(symbol: string, range: string): string {
  return `Tell me about ${symbol.toUpperCase()} for ${range}.`;
}

/** Health's "Ask AI about this" question (portfolio-health.md H4); `period` like "Medium (1-4 months)". */
export function healthQuestion(period: string): string {
  return `What is weak in my portfolio for ${period}, and why?`;
}
