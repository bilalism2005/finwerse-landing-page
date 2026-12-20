import { useEffect, useRef } from 'react';
import { AccessibilityInfo, findNodeHandle } from 'react-native';
import type { UiMessage } from '../../chat/store';
import { announcementFor } from '../../chat/blocks';

/** Move the screen reader to a card that just appeared (not for cards loaded from history). */
export function useFocusWhenFresh(ref: React.RefObject<any>, fresh: boolean | undefined, active: boolean) {
  useEffect(() => {
    if (!fresh || !active) return;
    const t = setTimeout(() => {
      const node = ref.current ? findNodeHandle(ref.current) : null;
      if (node) AccessibilityInfo.setAccessibilityFocus(node);
    }, 400);
    return () => clearTimeout(t);
  }, [ref, fresh, active]);
}


/** Announce each newly finished assistant answer once (not history), so a screen reader user hears it. */
export function useAnnounceReplies(messages: UiMessage[], streaming: boolean) {
  const announced = useRef<string | null>(null);
  useEffect(() => {
    if (streaming) return;
    const last = [...messages].reverse().find((m) => m.role === 'assistant' && m.kind === 'text' && m.fresh && m.serverId && m.content && !m.streaming);
    if (!last || announced.current === last.id) return;
    announced.current = last.id;
    AccessibilityInfo.announceForAccessibility(`Ask AI replied. ${announcementFor(last)}`);
  }, [messages, streaming]);
}
