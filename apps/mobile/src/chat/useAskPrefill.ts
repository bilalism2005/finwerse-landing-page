// Reads the Ask AI tab's one-time `ask` parameter, fills the message box (never sends), then clears the parameter so
// coming back to the tab does not fill it again (spec/capabilities/ask-ai-chatbot.md K2).
import { useEffect, useRef } from 'react';
import { useLocalSearchParams, useRouter } from 'expo-router';
import { prefillText } from './prefill';

export function useAskPrefill(current: string, setText: (t: string) => void) {
  const { ask } = useLocalSearchParams<{ ask?: string }>();
  const router = useRouter();
  const currentRef = useRef(current);
  currentRef.current = current;

  useEffect(() => {
    if (ask === undefined || ask === '') return;
    const next = prefillText(currentRef.current, ask);
    if (next !== null) setText(next);
    router.setParams({ ask: undefined });
  }, [ask, router, setText]);
}
