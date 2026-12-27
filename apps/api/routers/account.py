"""DELETE /account (spec/api.md; spec/capabilities/account-deletion.md is the authority).

Not part of the /chat family: served whatever CHAT_V2_ENABLED says (rule 2). With the chat switch on, the user's chat
thread locks are held during the deletion, so a running turn makes it a 409 and no turn can start meanwhile (the same
rule as delete-all). With the switch off no turn can run, so no lock is needed.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict

import auth
from agent import chat_config
from services import account_deletion as ad

logger = logging.getLogger(__name__)

router = APIRouter(tags=["account"])


class DeleteAccountBody(BaseModel):
    """Exactly {"confirm": "DELETE"}; any other field (for example user_id) is a 422."""
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["DELETE"]


def _chat():
    from routers import chat as chat_router   # the same service and runtime seams the chat endpoints use
    return chat_router


def _error(e: ad.AccountDeletionError) -> JSONResponse:
    return JSONResponse(status_code=e.status, content={"code": e.code, "message": e.message})


@router.delete("/account", status_code=204)
async def delete_account(body: DeleteAccountBody, user_id: str = Depends(auth.get_current_user)):
    chat = _chat()
    svc = chat._svc()
    # Configuration first: with no service role key nothing is deleted at all (no partial deletion).
    settings = ad.admin_settings()
    if settings is None:
        logger.error("account deletion: reason=not_configured")
        return JSONResponse(status_code=503, content={"code": "not_configured", "message": ad.MSG_NOT_CONFIGURED})
    try:
        thread_ids = await asyncio.to_thread(ad.thread_ids_for, svc, user_id)
    except Exception as e:  # noqa: BLE001
        logger.error("account deletion: reason=thread_lookup_failed (%s)", type(e).__name__)
        return JSONResponse(status_code=500, content={"code": "internal", "message": ad.MSG_DB_FAILED})

    locks, gate = None, None
    if chat_config.chat_v2_enabled() and thread_ids:
        try:
            gate = chat._runtime_factory().gate
            locks = await gate.acquire_thread_locks(thread_ids)
        except Exception as e:  # noqa: BLE001
            logger.error("account deletion: reason=lock_failed (%s)", type(e).__name__)
            return JSONResponse(status_code=500, content={"code": "internal", "message": ad.MSG_DB_FAILED})
        if locks is None:
            return JSONResponse(status_code=409, content={"code": "thread_busy", "message": ad.MSG_BUSY})
    try:
        await asyncio.to_thread(ad.delete_account, user_id, svc, thread_ids, settings)
    except ad.AccountDeletionError as e:
        return _error(e)
    except Exception as e:  # noqa: BLE001
        logger.error("account deletion: reason=unexpected (%s)", type(e).__name__)
        return JSONResponse(status_code=500, content={"code": "internal", "message": ad.MSG_DB_FAILED})
    finally:
        if locks is not None and gate is not None:
            await gate.release(locks)
    return Response(status_code=204)
