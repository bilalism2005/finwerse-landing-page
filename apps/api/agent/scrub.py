"""Scrubbing and pseudonymisation for the query log (ask-ai-query-log.md Q4, Q5, rule 4).

Rule-based: phone numbers, PAN, Aadhaar-style numbers, bank/demat/account numbers and email addresses are
replaced with typed placeholders BEFORE text reaches chat_runs, chat_feedback.reason_text or any export. Names
cannot be caught (residual risk, stated in the notice). A scrubber failure yields None, never raw text.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import unicodedata
from typing import Any, Optional

from . import chat_config
from .ids import is_uuid

logger = logging.getLogger(__name__)

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PAN = re.compile(r"\b[A-Za-z]{5}[0-9]{4}[A-Za-z]\b")
_AADHAAR = re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")
_PHONE = re.compile(r"(?<![\d.])(?:\+?91[\s\-]?)?0?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")
# A run of 9-18 digits (separators allowed), the length of bank, demat and account numbers. DP/client ids such
# as "IN30051312345678" carry letters then 8 digits: the labelled form below catches them.
_LABELLED_ACCOUNT = re.compile(r"\b(?:a/?c|account|acct|demat|dp|client)\s*(?:no\.?|number|id|#)?\s*[:\-]?\s*[A-Za-z]{0,2}\d[\d \-]{5,20}\d\b", re.I)
_LONG_DIGITS = re.compile(r"(?<![\d.])\d(?:[ \-]?\d){8,17}(?![\d.])")


def _ascii_digits(text: str) -> str:
    """Devanagari, Arabic-Indic, Bengali, full-width and other script digits become 0-9, so a number written in
    another script cannot slip past the digit patterns."""
    if text.isascii():
        return text
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() and not c.isascii() else c for c in text)


def _apply(text: str) -> str:
    out = _ascii_digits(text)
    out = _EMAIL.sub("[email]", out)
    out = _PAN.sub("[pan]", out)
    out = _LABELLED_ACCOUNT.sub("[account number]", out)
    out = _AADHAAR.sub("[id number]", out)
    out = _PHONE.sub("[phone]", out)
    out = _LONG_DIGITS.sub("[account number]", out)
    return out


def scrub(text: Optional[str]) -> Optional[str]:
    """Return the text with identifiers replaced, or None when the text is None or the scrubber failed."""
    if text is None:
        return None
    try:
        return _apply(text)
    except Exception as e:   # noqa: BLE001  -- never fall back to the raw text
        logger.error("scrubber failed (%s); storing NULL", type(e).__name__)
        return None


def _walk(value: Any) -> Any:
    if isinstance(value, str):
        return value if is_uuid(value) else _apply(value)       # an id (pending, run, message) is not user text
    if isinstance(value, dict):
        return {k: _walk(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_walk(v) for v in value]
    return value


def scrub_json(value: Any, default: Any = None) -> Any:
    """Scrub every string inside a JSON-like value (dict keys are structural and left as they are). Any failure
    returns `default` (NULL or an empty list), never the raw value."""
    if value is None:
        return None
    try:
        return _walk(value)
    except Exception as e:   # noqa: BLE001
        logger.error("scrubber failed (%s); storing the default", type(e).__name__)
        return default


def pseudo_id(user_id: str, secret: Optional[bytes] = None) -> Optional[str]:
    """HMAC-SHA256 of the user id under the server secret. None when no secret is configured (fail closed)."""
    key = secret if secret is not None else chat_config.pseudo_secret()
    if not key or not user_id:
        return None
    return hmac.new(key, user_id.encode("utf-8"), hashlib.sha256).hexdigest()
