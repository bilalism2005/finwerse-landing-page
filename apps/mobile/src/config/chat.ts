// Ask AI v2 switch. OFF by default: when it is not exactly "true" (or "1") the app keeps the
// current chat screen and store (POST /chatbot/ask) unchanged. Expo inlines
// EXPO_PUBLIC_* values at build time, so the access below must stay a plain
// `process.env.EXPO_PUBLIC_CHAT_V2` read.

export function parseFlag(value: string | undefined | null): boolean {
  if (value == null) return false;
  const v = String(value).trim().toLowerCase();
  return v === 'true' || v === '1';
}

export const CHAT_V2_ENABLED: boolean = parseFlag(process.env.EXPO_PUBLIC_CHAT_V2);

/** Choose between the old and new implementation. The v2 factory is only called when the flag is on. */
export function pickByFlag<T>(flag: boolean, legacy: T, v2: () => T): T {
  return flag ? v2() : legacy;
}
