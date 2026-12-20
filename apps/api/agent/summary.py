"""Rolling conversation summary (spec/agent.md section 11; ask-ai-chatbot.md C20).

After a thread passes SUMMARY_AFTER_TURNS (12) user turns, a small model (Groq gpt-oss-20b) compresses the messages that
have left the writer's window (everything but the last 4) into `chat_threads.summary` and moves
`summary_through_message_id`; it repeats once SUMMARY_EVERY_MESSAGES (6) more messages have left the window.

The summary contains topics, stocks, stated preferences and open questions and NO numbers or dates: the model is told so
and the result is stripped by code regardless (`strip_numbers_and_dates`), so an old figure can never be reused (rule 11).
A sentence with buy/sell/avoid/invest wording is dropped. A failure (model down, timeout, empty result) keeps the old
summary and the turn goes on without one. The call runs after the answer, off the critical path.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol

from . import config, prompts
from .llm import LLMRequest, ModelChain, ModelError
from .text_rules import find_banned_any_form

logger = logging.getLogger(__name__)

MAX_SUMMARY_CHARS = 700
MAX_NEW_MESSAGES_PER_CALL = 24
MAX_MESSAGE_CHARS_IN_PROMPT = 600

_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_PATTERNS = [
    re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b"),
    re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b"),
    re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTHS}\b(?:,?\s+\d{{2,4}})?", re.IGNORECASE),
    re.compile(rf"\b{_MONTHS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+\d{{2,4}})?", re.IGNORECASE),
    re.compile(rf"\b{_MONTHS}\.?,?\s+\d{{4}}\b", re.IGNORECASE),
]
# a figure with its currency or unit ("Rs 1,234.50 crore", "12%", "3 months", "5x")
_FIGURE = re.compile(r"(?:(?:rs\.?|inr|₹)\s*)?\d[\d,]*(?:\.\d+)?(?:\s*(?:%|per\s?cent|crore|cr|lakh|lac|thousand|million|billion|days?|weeks?|months?|years?|x|k)(?![A-Za-z]))?", re.IGNORECASE)
_STRAY_DIGIT_TOKEN = re.compile(r"\S*\d\S*")


def strip_numbers_and_dates(text: str) -> str:
    """Remove every date and every number (with its unit) and tidy what is left. The result contains no digit."""
    out = text
    for rx in _DATE_PATTERNS:
        out = rx.sub(" ", out)
    out = _FIGURE.sub(" ", out)
    out = _STRAY_DIGIT_TOKEN.sub(" ", out)
    out = re.sub(r"\(\s*\)", " ", out)                       # a bracket emptied by the removal
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    out = re.sub(r"([,;:])\s*(?=[,.;:!?])", "", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip(" ,;:-")


def clean_summary(text: str) -> str:
    """Strip numbers and dates, drop any sentence with banned wording, cap the length. May return ''."""
    stripped = strip_numbers_and_dates(text or "")
    sentences = re.split(r"(?<=[.!?])\s+", stripped)
    kept = [s for s in sentences if s and not find_banned_any_form(s)]
    out = " ".join(kept).strip()
    if len(re.findall(r"[A-Za-z]{3,}", out)) < 3:          # nothing meaningful is left once the figures are gone
        return ""
    if len(out) > MAX_SUMMARY_CHARS:
        out = out[:MAX_SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:") + "."
    return out


@dataclass
class SummaryState:
    summary: str = ""
    turns: int = 0                                                     # user messages in the thread
    new_messages: List[Dict[str, Any]] = field(default_factory=list)   # [{id, role, text}] oldest first, outside the writer window, not yet summarised


class SummaryStore(Protocol):
    async def summary_state(self, user_id: str, thread_id: str) -> Optional[SummaryState]: ...
    async def save_summary(self, user_id: str, thread_id: str, summary: str, through_message_id: str) -> None: ...


class Summarizer:
    def __init__(self, chain: Optional[ModelChain], store: SummaryStore,
                 after_turns: int = config.SUMMARY_AFTER_TURNS, every_messages: int = config.SUMMARY_EVERY_MESSAGES):
        self._chain, self._store = chain, store
        self._after, self._every = after_turns, every_messages
        self._busy: set = set()                    # threads with a summary in flight in this process
        self.last_outcome: str = ""

    async def maybe_update(self, user_id: str, thread_id: str) -> str:
        """Returns what happened: not_due | updated | failed | empty | busy | off. Never raises."""
        key = f"{user_id}:{thread_id}"
        if self._chain is None:
            return self._done("off")
        if key in self._busy:
            return self._done("busy")
        self._busy.add(key)
        try:
            state = await self._store.summary_state(user_id, thread_id)
            if state is None or state.turns < self._after or len(state.new_messages) < self._every:
                return self._done("not_due")
            batch = state.new_messages[:MAX_NEW_MESSAGES_PER_CALL]
            transcript = "\n".join(f"{'User' if m['role'] == 'user' else 'Assistant'}: {str(m['text'])[:MAX_MESSAGE_CHARS_IN_PROMPT]}" for m in batch)
            content = (f"Earlier summary: {state.summary}\n\n" if state.summary else "") + f"New messages:\n{transcript}"
            req = LLMRequest(role="summary", system=prompts.SUMMARY_SYSTEM, messages=[{"role": "user", "content": content}],
                             max_tokens=config.SUMMARY_MAX_TOKENS, timeout_s=config.SUMMARY_MODEL_TIMEOUT_SECONDS, temperature=0.0,
                             reasoning_effort="low", meta={"purpose": "rolling_summary"})
            try:
                res = await self._chain.complete(req)
            except ModelError as e:
                logger.warning("rolling summary skipped (model): %s", type(e).__name__)
                return self._done("failed")
            summary = clean_summary(res.response.text)
            if not summary:
                return self._done("empty")
            await self._store.save_summary(user_id, thread_id, summary, str(batch[-1]["id"]))
            return self._done("updated")
        except Exception as e:   # noqa: BLE001  -- the turn goes on without a summary
            logger.warning("rolling summary failed: %s", type(e).__name__)
            return self._done("failed")
        finally:
            self._busy.discard(key)

    def _done(self, outcome: str) -> str:
        self.last_outcome = outcome
        return outcome
