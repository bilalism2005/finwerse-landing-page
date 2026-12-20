// Event and payload shapes for the Ask AI v2 contract (spec/api.md -> "Ask AI chatbot (rebuild)").

export interface ToolStatusEvent { type: 'tool_status'; seq: number; step?: string; label: string; state: 'started' | 'done' | 'failed' }
export interface TokenEvent { type: 'token'; seq: number; text: string }
export interface ChoiceOption { id: string; label: string; sublabel?: string | null }
export interface ChoicesPayload {
  pending_id: string;
  kind?: string;
  prompt: string;
  options: ChoiceOption[];
  allow_free_text?: boolean;
  expires_at?: string | null;
}
export interface ChoicesEvent extends ChoicesPayload { type: 'choices'; seq: number }
export interface ConfirmPayload {
  pending_id: string;
  action_id: string;
  confirmation_token: string;
  summary: string;
  action_type?: string | null;
  fields?: { label: string; value: string }[];
  expires_at?: string | null;
}
export interface ConfirmEvent extends ConfirmPayload { type: 'confirm'; seq: number }
export interface DoneEvent {
  type: 'done'; seq: number; run_id?: string; thread_id?: string; message_id?: string;
  outcome?: string; data_as_of?: string | null; data_gaps?: string[] | null;
}
export interface ErrorEvent { type: 'error'; seq: number; code: string; message: string; retryable?: boolean }

export type ChatEvent = ToolStatusEvent | TokenEvent | ChoicesEvent | ConfirmEvent | DoneEvent | ErrorEvent;

export interface ThreadSummary { id: string; title: string | null; last_active_at: string; has_pending?: boolean }

export interface ConsentState {
  current_notice_version: string;
  notice_version_accepted: string | null;
  improvement_consent: boolean;
  improvement_consent_version?: string | null;
}

export interface ServerMessage {
  id: string;
  role: 'user' | 'assistant';
  kind: 'text' | 'choices' | 'confirm';
  content: string;
  payload?: any;
  created_at?: string;
  feedback?: 'up' | 'down' | null;
}
export interface ThreadDetail {
  id: string;
  title: string | null;
  messages: ServerMessage[];
  pending: { pending_id: string; kind?: string; expires_at?: string } | null;
  next_before: string | null;
}
