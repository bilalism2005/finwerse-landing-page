"""UUID checks and canonical form for ids that arrive from a client (thread, message, pending question).

Every such id is normalised to the lower-case hyphenated form BEFORE it is used as a lock key, a checkpoint thread id
or a query parameter, so the upper-case spelling of an id cannot take a second lock or split a thread's checkpoint
state. `fullmatch` is used (not `$`), so a trailing newline is rejected.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Optional

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def is_uuid(value: Any) -> bool:
    return isinstance(value, str) and _UUID_RE.fullmatch(value) is not None


def normalise_uuid(value: Any) -> Optional[str]:
    """The canonical lower-case form, or None when the value is not a hyphenated UUID."""
    return str(uuid.UUID(value)) if is_uuid(value) else None
