"""Event construction for the stream (spec/api.md "Event types (the closed set)").

Nodes write bare {event, data} dicts through LangGraph's stream writer; the runner stamps the
increasing `seq` and yields ChatEvent objects. The payload shapes below are the contract.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .schema import EVENT_TYPES, ChatEvent


def tool_status(step: int, label: str, state: str) -> Dict[str, Any]:
    assert state in ("started", "done", "failed")
    return {"event": "tool_status", "data": {"step": step, "label": label, "state": state}}


def token(text: str, part: Optional[str] = None) -> Dict[str, Any]:
    """`part` ("summary" or "meaning") is optional and harmless to every client (spec/api.md, Answer experience v3)."""
    return {"event": "token", "data": {"text": text, **({"part": part} if part else {})}}


def blocks(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"event": "blocks", "data": {"blocks": items}}


def chips(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"event": "chips", "data": {"chips": items}}


def choices(pending: Dict[str, Any]) -> Dict[str, Any]:
    return {"event": "choices", "data": {
        "pending_id": pending["pending_id"], "kind": pending["kind"], "prompt": pending["prompt"],
        "options": [{k: v for k, v in o.items() if v is not None} for o in pending.get("options", [])],
        "allow_free_text": bool(pending.get("allow_free_text")), "expires_at": pending["expires_at"]}}


def confirm(pending_id: str, action_id: str, confirmation_token: str, summary: str, fields: List[Dict[str, str]], expires_at: str) -> Dict[str, Any]:
    """The confirmation card (spec/api.md). `confirmation_token` is shown to the app once; only its hash is stored."""
    return {"event": "confirm", "data": {"pending_id": pending_id, "action_id": action_id, "confirmation_token": confirmation_token,
                                         "summary": summary, "fields": fields, "expires_at": expires_at}}


def done(run_id: str, thread_id: str, message_id: str, outcome: str, data_as_of: Optional[str]) -> Dict[str, Any]:
    return {"event": "done", "data": {"run_id": run_id, "thread_id": thread_id, "message_id": message_id, "outcome": outcome, "data_as_of": data_as_of}}


def error(code: str, message: str, retryable: bool) -> Dict[str, Any]:
    return {"event": "error", "data": {"code": code, "message": message, "retryable": retryable}}


def chunk_text(text: str, words_per_chunk: int = 6) -> List[str]:
    """Split a verified answer into token pieces that re-join to exactly the same text."""
    pieces = re.findall(r"\S+\s*|\s+", text)
    out: List[str] = []
    for i in range(0, len(pieces), words_per_chunk):
        out.append("".join(pieces[i:i + words_per_chunk]))
    return out


def stamp(raw: Dict[str, Any], seq: int) -> ChatEvent:
    assert raw["event"] in EVENT_TYPES, raw["event"]
    return ChatEvent(raw["event"], {"seq": seq, **raw["data"]})


def validate_order(events: Iterable[ChatEvent]) -> Optional[str]:
    """None when the sequence is a valid order (spec/api.md): tool_status* then token+ | choices | confirm,
    then exactly one terminal done or error; seq strictly increasing. Returns the first problem."""
    evs = list(events)
    if not evs:
        return "no events"
    last = 0
    for e in evs:
        if e.data["seq"] <= last:
            return "seq not increasing"
        last = e.data["seq"]
    if evs[-1].event not in ("done", "error"):
        return "no terminal event"
    if sum(1 for e in evs if e.event in ("done", "error")) != 1:
        return "not exactly one terminal event"
    body = [e.event for e in evs[:-1]]
    i = 0
    while i < len(body) and body[i] == "tool_status":
        i += 1
    rest = body[i:]
    if evs[-1].event == "error":
        return None if all(r in ("token", "choices", "confirm", "blocks", "chips") for r in rest) else "bad order before error"
    if rest and all(r == "token" for r in rest):
        return None
    # v3: token(part=summary)+ blocks? token(part=meaning)* chips?   (blocks and chips never follow done)
    if rest and rest[0] == "token":
        k = 0
        while k < len(rest) and rest[k] == "token":
            k += 1
        if k < len(rest) and rest[k] == "blocks":
            k += 1
        while k < len(rest) and rest[k] == "token":
            k += 1
        if k < len(rest) and rest[k] == "chips":
            k += 1
        if k == len(rest):
            return None
    if rest in (["choices"], ["confirm"]):
        return None
    return f"bad order: {rest}"
