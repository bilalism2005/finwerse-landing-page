"""Node 1 `gate`. Stage 1 ships the interface and a stub that accepts a verified user id.

The real gate (login verification through get_current_user, notice acceptance, per-user and per-IP
limits, daily AI budget, duplicate client_message_id replay) is Stage 2; the verified user id arrives
from the endpoint, never from the message or from model output.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Protocol

from . import config

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class GateResult:
    ok: bool
    code: Optional[str] = None            # error code of spec/api.md: unauthenticated | invalid_request | ...
    message: Optional[str] = None         # plain-language reason shown to the user
    clean_message: str = ""
    replay_message_id: Optional[str] = None   # Stage 2: an already-answered client_message_id


class Gate(Protocol):
    async def check(self, user_id: Optional[str], message: str, client_message_id: Optional[str]) -> GateResult: ...


class StubGate:
    """Accepts any non-empty user id and a message of 1-2,000 characters after trimming."""

    async def check(self, user_id: Optional[str], message: str, client_message_id: Optional[str]) -> GateResult:
        if not user_id or not str(user_id).strip():
            return GateResult(False, "unauthenticated", "Please sign in to use Ask AI.")
        clean = _CONTROL_RE.sub("", message or "").strip()
        if not clean or len(clean) > config.MAX_MESSAGE_CHARS:
            return GateResult(False, "invalid_request", "Please send a message between 1 and 2,000 characters.")
        return GateResult(True, clean_message=clean)
