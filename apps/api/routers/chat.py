"""Ask AI chatbot endpoints (spec/api.md "Ask AI chatbot (rebuild)"). Behind CHAT_V2_ENABLED (default false): when
off, every route here answers 404 and nothing changes in production. Every route needs the strict login
(`auth.get_current_user`); the user id is the verified token's `sub`, never a request field. The old
`/chatbot/ask` endpoint is untouched and stays until the app step replaces it.

`POST /chat/confirm` (Stage 3a, actions) is below; its only writer is `agent.action_service.ActionService.decide`.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, ValidationError

import auth
from agent import chat_config
from agent.action_service import ActionRequestError, ANALYSE_HINT as HINT, result_message_id
from agent.chat_gate import Admission
from agent.ids import normalise_uuid
from agent.chat_runtime import ChatRuntime, TurnHandle, get_runtime, missing_configuration
from services.chat_service import ChatError, ChatService

logger = logging.getLogger(__name__)

def _require_enabled() -> None:
    """CHAT_V2_ENABLED=false: every route is a plain 404, decided BEFORE authentication so the routes look absent."""
    if not chat_config.chat_v2_enabled():
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(prefix="/chat", tags=["chat"], dependencies=[Depends(_require_enabled)])

# Test/extension seams: replaced in tests, never by request data.
_runtime_factory: Callable[[], ChatRuntime] = get_runtime
_service_factory: Callable[[], ChatService] = ChatService
_service: Optional[ChatService] = None


def set_factories(runtime_factory: Optional[Callable[[], ChatRuntime]] = None, service: Optional[ChatService] = None) -> None:
    global _runtime_factory, _service
    if runtime_factory is not None:
        _runtime_factory = runtime_factory
    if service is not None:
        _service = service


def _svc() -> ChatService:
    global _service
    if _service is None:
        _service = _service_factory()
    return _service


# ------------------------------------------------------------------------------------------ request shapes
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResumeBody(_Strict):
    pending_id: str
    option_id: Optional[str] = None
    text: Optional[str] = None


class ChipBody(_Strict):
    message_id: str
    chip_id: str


class StreamBody(_Strict):
    message: Optional[str] = None
    thread_id: Optional[str] = None
    client_message_id: Optional[str] = None
    resume: Optional[ResumeBody] = None
    blocks_v: Optional[int] = None          # answer experience v3: 1 = the client renders blocks and chips
    chip: Optional[ChipBody] = None         # a tap on an answer chip: ids only, never text


class ConfirmBody(_Strict):
    thread_id: str
    pending_id: str
    action_id: str
    confirmation_token: str
    decision: str
    blocks_v: Optional[int] = None          # answer experience v3: a client that renders chips gets the follow-up chip of a saved trade


class FeedbackBody(_Strict):
    message_id: str
    rating: str
    reason_code: Optional[str] = None
    reason_text: Optional[str] = None


class ConsentBody(_Strict):
    accept_notice_version: Optional[str] = None
    improvement_consent: Optional[bool] = None


def _json(status: int, body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=headers)


def _err(e: ChatError) -> JSONResponse:
    return _json(e.status, {"code": e.code, "message": e.message, **e.extra})


def _internal() -> JSONResponse:
    return _json(500, {"code": "internal", "message": "Something went wrong. Please try again."})


def _not_found_thread() -> JSONResponse:
    return _json(404, {"code": "thread_not_found", "message": "That conversation was not found."})


async def _call(fn: Callable[..., Any], *args: Any) -> Any:
    """Run a sync ChatService call in a worker thread. A ChatError becomes its JSON; any other failure is logged by
    type only and answered as {code: 'internal'} (never a bare 500, never a message that names internals)."""
    try:
        return await asyncio.to_thread(fn, *args)
    except ChatError as e:
        return _err(e)
    except Exception as e:   # noqa: BLE001
        logger.error("chat service call failed: %s", type(e).__name__)
        return _internal()


async def _write_gate(user_id: str) -> Optional[JSONResponse]:
    """30 write calls per minute per user (DELETE, PATCH, PUT, feedback)."""
    try:
        blocked = await _runtime_factory().gate.check_write(user_id)
    except Exception as e:   # noqa: BLE001  -- a limiter fault must not take writes down
        logger.error("write limiter failed: %s", type(e).__name__)
        return None
    return _json(blocked.status, blocked.body, blocked.headers) if blocked else None


def _invalid(msg: str = "The request is not valid.") -> JSONResponse:
    return _json(422, {"code": "invalid_request", "message": msg})


def client_ip(request: Request) -> str:
    """Rightmost-N entry of X-Forwarded-For (N = CHAT_TRUSTED_PROXY_HOPS, default 1: the platform proxy appends the
    address it saw; anything the client prepended is ignored), else the socket peer. Used only as a hashed counter key."""
    hops = chat_config.trusted_proxy_hops()
    xff = request.headers.get("x-forwarded-for")
    if xff and hops:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return request.client.host if request.client else "unknown"


async def _read_json(request: Request) -> Any:
    """Body with a hard size cap (413) and strict JSON (422). Returns (status_response | None, data)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > chat_config.MAX_BODY_BYTES:
        return _json(413, {"code": "invalid_request", "message": "That request is too large."}), None
    raw = await request.body()
    if len(raw) > chat_config.MAX_BODY_BYTES:
        return _json(413, {"code": "invalid_request", "message": "That request is too large."}), None
    try:
        return None, json.loads(raw.decode("utf-8") or "null")
    except (ValueError, UnicodeDecodeError):
        return _invalid("The request body must be valid JSON."), None


async def _read_gate(user_id: str) -> Optional[JSONResponse]:
    """60 reads per minute per user (api.md). Uses the same limiter as the stream gate."""
    try:
        blocked = await _runtime_factory().gate.check_read(user_id)
    except Exception as e:   # noqa: BLE001  -- a limiter fault must not take reads down
        logger.error("read limiter failed: %s", type(e).__name__)
        return None
    return _json(blocked.status, blocked.body, blocked.headers) if blocked else None


# ------------------------------------------------------------------------------------------ POST /chat/stream
@router.post("/stream")
async def stream(request: Request, user_id: str = Depends(auth.get_current_user)):
    missing = missing_configuration()
    if missing:
        logger.error("Ask AI is not configured; missing: %s", ", ".join(missing))      # the names stay in the server log
        return _json(503, {"code": "not_configured", "message": "Ask AI is not available right now."})
    bad, data = await _read_json(request)
    if bad is not None:
        return bad
    try:
        body = StreamBody.model_validate(data)
    except ValidationError:
        return _invalid()
    resume = body.resume.model_dump(exclude_none=True) if body.resume else None
    if body.blocks_v is not None and body.blocks_v != 1:
        return _invalid("blocks_v must be 1.")
    blocks_v = int(body.blocks_v or 0)
    chip = body.chip.model_dump() if body.chip else None
    if chip is not None and (body.message is not None or resume is not None):
        return _invalid("Send either a message, an answer to an open question or a chip, not more than one.")
    # canonical lower-case ids before any lock, checkpoint or query uses them (the gate re-checks the shape)
    thread_id = normalise_uuid(body.thread_id) if body.thread_id is not None else None
    client_message_id = normalise_uuid(body.client_message_id)
    if (body.thread_id is not None and thread_id is None) or client_message_id is None:
        return _invalid("The thread id or message id is not valid.")
    if resume is not None:
        resume["pending_id"] = normalise_uuid(resume.get("pending_id"))
        if resume["pending_id"] is None:
            return _invalid("The question id is not valid.")

    rt = _runtime_factory()
    try:
        adm: Admission = await rt.gate.admit(user_id, client_ip(request), body.message, thread_id, client_message_id, resume, chip)
    except Exception as e:   # noqa: BLE001
        logger.error("gate failed: %s", type(e).__name__)
        return _json(500, {"code": "internal", "message": "Something went wrong. Please try again."})
    if not adm.ok:
        return _json(adm.status, adm.body, adm.headers)

    try:
        replay = adm.replay
        if replay is not None and replay.get("kind") == "confirm" and (replay.get("payload") or {}).get("action_id") and getattr(rt, "actions", None) is not None:
            replay = {**replay, "token": await asyncio.to_thread(rt.actions.reissue_token, user_id, replay["payload"]["action_id"])}
        handle: TurnHandle = rt.replay(replay, blocks_v) if replay is not None else \
            await rt.start(adm, user_id, adm.clean_message if resume is None else None, client_message_id, resume, thread_id is not None, blocks_v)
    except Exception as e:   # noqa: BLE001
        logger.error("could not start the turn: %s", type(e).__name__)
        await rt.gate.release(adm)
        return _json(500, {"code": "internal", "message": "Something went wrong. Please try again."})
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Thread-Id": handle.thread_id, "X-Run-Id": handle.run_id}
    return StreamingResponse(handle.frames(), media_type="text/event-stream", headers=headers)


# ------------------------------------------------------------------------------------------ POST /chat/confirm
@router.post("/confirm")
async def confirm(request: Request, user_id: str = Depends(auth.get_current_user)):
    """Answer a confirmation card by a tap (spec/api.md). The ONLY way a write happens from the chat besides a safeguarded typed
    "yes" in the stream. Records confirmed_via='tapped'. 404 not the caller's; 410 expired, used or wrong token; 422 bad shape."""
    bad, data = await _read_json(request)
    if bad is not None:
        return bad
    try:
        body = ConfirmBody.model_validate(data)          # unknown fields (including `via` and `user_id`) are 422
    except ValidationError:
        return _invalid()
    thread_id, pending_id, action_id = normalise_uuid(body.thread_id), normalise_uuid(body.pending_id), normalise_uuid(body.action_id)
    if thread_id is None or pending_id is None or action_id is None or body.decision not in ("confirm", "cancel") or not (1 <= len(body.confirmation_token) <= 200):
        return _invalid("The request is not valid.")
    rt = _runtime_factory()
    if rt.actions is None:
        return _json(503, {"code": "not_configured", "message": "Ask AI is not available right now."})
    try:
        adm: Admission = await rt.gate.admit_confirm(user_id, thread_id)
    except Exception as e:   # noqa: BLE001
        logger.error("confirm gate failed: %s", type(e).__name__)
        return _internal()
    if not adm.ok:
        return _json(adm.status, adm.body, adm.headers)
    try:
        dec = await asyncio.to_thread(rt.actions.decide, user_id, thread_id, pending_id, action_id, body.confirmation_token, body.decision, "tapped")
        if not dec.replay:
            payload = None
            if body.blocks_v == 1 and dec.status == "executed" and (dec.result or {}).get("closed_trade") and (dec.result or {}).get("sold_holding_ids"):
                payload = {"v": 3, "prose": {"summary": dec.text.replace(HINT, "").strip(), "advice": "", "meaning": "", "limits": ""}, "blocks": [],
                           "chips": [{"id": "analyse_trade", "label": "Analyse this trade", "kind": "next"}],
                           "chip_intents": {"analyse_trade": {"workflow": "trade_review", "intents": ["trade_review"], "symbols": [], "periods": None, "depth": "default",
                                                              "trade_ids": list(dec.result["sold_holding_ids"])}},
                           "workflow": "portfolio_action", "depth": "default", "data_as_of": None}
            await asyncio.to_thread(rt.actions.post_result_message, user_id, thread_id, action_id, dec.text.replace(HINT, "").strip() if payload else dec.text, payload)
    except ActionRequestError as e:
        return _json(e.status, {"code": e.code, "message": e.message})
    except Exception as e:   # noqa: BLE001
        logger.error("confirm failed: %s", type(e).__name__)
        return _internal()
    finally:
        await rt.gate.release(adm)
    outcome = {"executed": "answered", "cancelled": "cancelled"}.get(dec.status, "partial")
    chips, text = None, dec.text
    if body.blocks_v == 1 and dec.status == "executed" and (dec.result or {}).get("closed_trade") and (dec.result or {}).get("sold_holding_ids"):
        # The known gap of rule 21f: after a TAPPED confirm of an add-this-trade save, the review is offered as a chip, not as a plain sentence.
        text = dec.text.replace(HINT, "").strip()
        chips = [{"id": "analyse_trade", "label": "Analyse this trade", "kind": "next"}]
    handle = rt.decision_stream(thread_id, dec.run_id or action_id, text, outcome, result_message_id(action_id), chips)
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Thread-Id": thread_id, "X-Run-Id": handle.run_id}
    return StreamingResponse(handle.frames(), media_type="text/event-stream", headers=headers)


# ------------------------------------------------------------------------------------------ threads
@router.get("/threads")
async def list_threads(limit: int = 20, cursor: Optional[str] = None, user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _read_gate(user_id)) is not None:
        return blocked
    return await _call(_svc().list_threads, user_id, limit, cursor)


@router.get("/threads/{thread_id}")
async def get_thread(thread_id: str, limit: int = 50, before: Optional[str] = None, user_id: str = Depends(auth.get_current_user)):
    tid = normalise_uuid(thread_id)
    if tid is None:
        return _not_found_thread()
    if (blocked := await _read_gate(user_id)) is not None:
        return blocked
    return await _call(_svc().get_thread, user_id, tid, limit, before)


async def _delete_locked(user_id: str, thread_ids, fn: Callable[..., Any], *args: Any) -> Response:
    """Delete while holding the run lock of every affected thread: a turn that is still running makes the delete a 409
    thread_busy, and a turn cannot start (or persist into a deleted thread) while the delete runs."""
    rt = _runtime_factory()
    try:
        locks = await rt.gate.acquire_thread_locks(thread_ids)
    except Exception as e:   # noqa: BLE001
        logger.error("delete lock failed: %s", type(e).__name__)
        return _internal()
    if locks is None:
        return _json(409, {"code": "thread_busy", "message": "This conversation has an answer in progress. Please wait a moment and try again."})
    try:
        out = await _call(fn, *args)
    finally:
        await rt.gate.release(locks)
    return out if isinstance(out, Response) else Response(status_code=204)


@router.delete("/threads/{thread_id}")
async def delete_thread(thread_id: str, user_id: str = Depends(auth.get_current_user)):
    tid = normalise_uuid(thread_id)
    if tid is None:
        return _not_found_thread()
    if (blocked := await _write_gate(user_id)) is not None:
        return blocked
    return await _delete_locked(user_id, [tid], _svc().delete_thread, user_id, tid)


@router.delete("/threads")
@router.delete("/data")        # alias asked for in the build task; same behaviour as delete-all
async def delete_all(user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _write_gate(user_id)) is not None:
        return blocked
    ids = await _call(_svc().all_thread_ids, user_id)
    if isinstance(ids, Response):
        return ids
    return await _delete_locked(user_id, ids, _svc().delete_all, user_id)


# ------------------------------------------------------------------------------------------ feedback, profile, consent
@router.post("/feedback")
async def feedback(request: Request, user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _write_gate(user_id)) is not None:
        return blocked
    bad, data = await _read_json(request)
    if bad is not None:
        return bad
    try:
        body = FeedbackBody.model_validate(data)
    except ValidationError:
        return _invalid()
    message_id = normalise_uuid(body.message_id)
    if message_id is None:
        return _invalid("The message id is not valid.")
    out = await _call(_svc().put_feedback, user_id, message_id, body.rating, body.reason_code, body.reason_text)
    return out if isinstance(out, Response) else {"ok": True}


@router.get("/profile")
async def get_profile(user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _read_gate(user_id)) is not None:
        return blocked
    return await _call(_svc().get_profile, user_id)


@router.patch("/profile")
async def patch_profile(request: Request, user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _write_gate(user_id)) is not None:
        return blocked
    bad, data = await _read_json(request)
    if bad is not None:
        return bad
    if not isinstance(data, dict):
        return _invalid()
    return await _call(_svc().patch_profile, user_id, data)


@router.get("/consent")
async def get_consent(user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _read_gate(user_id)) is not None:
        return blocked
    return await _call(_svc().get_consent, user_id)


@router.put("/consent")
async def put_consent(request: Request, user_id: str = Depends(auth.get_current_user)):
    if (blocked := await _write_gate(user_id)) is not None:
        return blocked
    bad, data = await _read_json(request)
    if bad is not None:
        return bad
    try:
        body = ConsentBody.model_validate(data)
    except ValidationError:
        return _invalid()
    return await _call(_svc().put_consent, user_id, body.accept_notice_version, body.improvement_consent)
