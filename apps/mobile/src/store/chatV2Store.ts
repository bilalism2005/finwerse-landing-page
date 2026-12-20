// Ask AI v2 store bound to the real API and the streaming fetch. Logic: src/chat/store.ts.
import { createChatV2Store } from '../chat/store';
import { defaultStreamDeps } from '../chat/defaultFetch';
import * as api from '../chat/api';

export type { UiMessage, ChatError } from '../chat/store';
export const useChatV2Store = createChatV2Store({ api, stream: defaultStreamDeps });
