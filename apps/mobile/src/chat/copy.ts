// All user-facing wording for Ask AI v2 lives here, not in components, so the owner/legal can
// review and replace it in one place. Descriptive wording only: never buy/sell/hold/best-stock.

/**
 * DRAFT: placeholder notice text for owner and legal review (spec/capabilities/ask-ai-query-log.md
 * Q2). Not final wording. The notice VERSION always comes from the API (GET /chat/consent).
 */
export const NOTICE_IS_DRAFT = true;
export const NOTICE_DRAFT_BANNER = 'Draft wording, pending owner and legal review.';
export const NOTICE_TITLE = 'Before you use Ask AI';
export const NOTICE_PARAGRAPHS: string[] = [
  'Ask AI answers questions about Indian stocks using Finwerse data. It explains what the data shows. It is not a recommendation and not financial advice.',
  'What we keep: your questions and the answers, so you can reopen a chat later. You can delete your chats at any time.',
  'Who receives your question: to write an answer, your question is sent to our AI providers (Groq and Anthropic).',
  'How long we keep it: [retention period to be confirmed].',
];
export const NOTICE_ACCEPT_LABEL = 'Accept and continue';
export const IMPROVE_TOGGLE_LABEL = 'Help improve Ask AI';
export const IMPROVE_TOGGLE_HELP =
  'Optional. If you turn this on, we may review your questions, with personal details removed, to make Ask AI better. It is off unless you turn it on, and you can change it at any time.';

export const HEADER_TITLE = 'Ask AI';
export const HEADER_SUBTITLE = 'Explains your data in plain words';
export const FOOTER_DISCLAIMER = 'Not a recommendation. Ask AI explains data and can make mistakes.';
export const EMPTY_TITLE = 'What would you like to understand?';
export const EMPTY_HELP = 'Ask about a stock, its news, or what an indicator means.';

// Only questions the agent can answer at the current build phase belong here (spec/ui.md item 9). 2026-12-27
// (ask-ai-chatbot.md K1): questions that use the user's own data; "have this score", not "low", since the score may be high.
export const SUGGESTIONS: string[] = [
  'What is weak in my portfolio?',
  'Review my past trades',
  'Why does Reliance have this score?',
  'What does RSI mean?',
];

export const STATUS_WAITING = 'Thinking…';
export const COMPOSER_PLACEHOLDER = 'Ask about a stock…';
export const MAX_MESSAGE_CHARS = 2000;
export const COUNTER_THRESHOLD = 200;

export const DELETE_THIS_TITLE = 'Delete this chat?';
export const DELETE_THIS_BODY = "This deletes this chat and its saved notes. You cannot undo this.";
export const DELETE_ALL_TITLE = 'Delete all chats?';
export const DELETE_ALL_BODY = "This deletes all your chats and their saved notes. You cannot undo this.";
export const DELETE_FAILED = "Your chats couldn't be deleted. Please try again.";
export const DELETE_BUSY = 'Ask AI is still answering. Wait for it to finish, then try again.';

export const CARD_EXPIRED = 'This question has expired, ask again';
export const CONFIRM_EXPIRED = 'This request has expired, ask again';
export const CONFIRM_LABEL = 'Confirm';
export const CANCEL_LABEL = 'Cancel';
export const FEEDBACK_THANKS = 'Thanks for your feedback.';
export const FEEDBACK_FAILED = "Your feedback couldn't be sent. Please try again.";
export const STOPPED_NOTE = 'Stopped.';

export const FEEDBACK_REASONS: { code: string; label: string }[] = [
  { code: 'wrong_info', label: 'Something was wrong' },
  { code: 'unclear', label: 'It was unclear' },
  { code: 'missing_data', label: 'Data was missing' },
  { code: 'too_long', label: 'It was too long' },
  { code: 'other', label: 'Something else' },
];
