// Ask AI v2 store bound to the real API and the streaming fetch. Logic: src/chat/store.ts.
import { createChatV2Store } from '../chat/store';
import type { ChatSnapshot } from '../chat/store';
import { defaultStreamDeps } from '../chat/defaultFetch';
import * as api from '../chat/api';
import { currentUserId, readCache, writeCache } from '../cache/cache';

// The last chat is saved per signed-in user so Ask AI opens instantly; wiped on Sign Out with the rest of the cache.
let uid: string | null = null;
const snapshot = {
  load: async (): Promise<ChatSnapshot | null> => {
    uid = await currentUserId();
    return uid ? ((await readCache<ChatSnapshot>(`chat:${uid}`))?.data ?? null) : null;
  },
  save: (s: ChatSnapshot) => { if (uid) writeCache(`chat:${uid}`, s); },
};

export type { UiMessage, ChatError } from '../chat/store';
export const useChatV2Store = createChatV2Store({ api, stream: defaultStreamDeps, snapshot });
