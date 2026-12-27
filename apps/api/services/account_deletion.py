"""Account deletion (spec/capabilities/account-deletion.md; spec/api.md -> DELETE /account).

Order (rule 5): the user's rows are deleted and redacted in ONE database transaction, which commits first; only then is
the Supabase login deleted through the admin API. A database failure rolls everything back and makes no admin call;
an admin failure after the commit is a 502 and a repeat call finishes it (a 404 from the admin API counts as done).

The chat part reuses ChatService._erase, the exact function behind delete-all (DELETE /chat/threads), plus what an
account that no longer exists also loses: its chat_feedback rows and its user_profiles row. A chat table that does not
exist in this environment is skipped (rule 2). SUPABASE_SERVICE_ROLE_KEY is read from the environment only and is
never logged or returned. The only log line is ACCOUNT_DELETED with counts per table and the outcome (rule 7).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from sqlalchemy import delete, func, select

logger = logging.getLogger(__name__)

MSG_DB_FAILED = "We could not delete your account. Nothing was changed. Please try again."
MSG_LOGIN_FAILED = "Your data is deleted, but we could not close your login. Please try again."
MSG_NOT_CONFIGURED = "Account deletion is not available right now. Nothing was changed. Please try again later."
MSG_BUSY = "Ask AI is still answering. Wait for it to finish, then try again."
ADMIN_TIMEOUT_SECONDS = 10.0
UNDEFINED_TABLE = "42P01"


class AccountDeletionError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def admin_settings(env=None) -> Optional[Tuple[str, str]]:
    """(SUPABASE_URL without a trailing slash, SUPABASE_SERVICE_ROLE_KEY), or None when either is missing."""
    env = os.environ if env is None else env
    url = (env.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = (env.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if not url or not key:
        return None
    return url, key


def _is_missing_table(e: BaseException) -> bool:
    orig = getattr(e, "orig", e)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return code == UNDEFINED_TABLE or type(orig).__name__ == "UndefinedTable"


def _count(db, column, where) -> int:
    return int(db.execute(select(func.count()).select_from(column.table).where(where)).scalar() or 0)


def _optional_step(db, name: str, fn: Callable[[], Dict[str, int]], counts: Dict[str, int]) -> None:
    """Run one chat step inside a savepoint; a missing table skips it (rule 2), anything else is re-raised."""
    try:
        with db.begin_nested():
            counts.update(fn())
    except Exception as e:  # noqa: BLE001
        if not _is_missing_table(e):
            raise
        logger.warning("account deletion: table for step %s does not exist; skipped", name)


def delete_user_rows(db, user_id: str, chat_service: Any, thread_ids: List[str]) -> Dict[str, int]:
    """Inside the caller's transaction. Returns counts per table (numbers only)."""
    import models
    counts: Dict[str, int] = {}

    def chat_feedback():
        F = models.ChatFeedback
        n = db.execute(delete(F).where(F.user_id == user_id)).rowcount or 0
        return {"chat_feedback": n}

    def chat_erase():
        T, R, A = models.ChatThread, models.ChatRun, models.ChatAction
        c = {"chat_threads": _count(db, T.id, T.user_id == user_id),
             "chat_runs_redacted": _count(db, R.id, R.user_id == user_id),
             "chat_actions_redacted": _count(db, A.id, A.user_id == user_id)}
        chat_service._erase(db, user_id, thread_ids, everything=True)   # the delete-all function itself
        return c

    def user_profile():
        P = models.UserProfile
        return {"user_profiles": db.execute(delete(P).where(P.user_id == user_id)).rowcount or 0}

    # Feedback first: delete-all's _erase nulls chat_feedback.user_id, after which the rows could not be found.
    _optional_step(db, "chat_feedback", chat_feedback, counts)
    _optional_step(db, "chat", chat_erase, counts)
    _optional_step(db, "user_profiles", user_profile, counts)

    H, AL, D = models.PortfolioHolding, models.Alert, models.UserDevice
    counts["portfolio_holdings"] = db.execute(delete(H).where(H.user_id == user_id)).rowcount or 0
    counts["alerts"] = db.execute(delete(AL).where(AL.user_id == user_id)).rowcount or 0
    counts["user_devices"] = db.execute(delete(D).where(D.user_id == user_id)).rowcount or 0
    return counts


def thread_ids_for(chat_service: Any, user_id: str) -> List[str]:
    """The user's chat thread ids (delete-all's own lookup); [] when the chat tables do not exist here."""
    try:
        return chat_service.all_thread_ids(user_id)
    except Exception as e:  # noqa: BLE001
        if _is_missing_table(e):
            return []
        raise


def delete_login(user_id: str, settings: Tuple[str, str], http_delete: Optional[Callable[..., Any]] = None) -> bool:
    """Supabase admin API delete. True when the login is gone (2xx, or 404 = already gone). Logs status codes only."""
    url, key = settings
    if http_delete is None:
        import httpx
        http_delete = httpx.delete
    try:
        resp = http_delete(f"{url}/auth/v1/admin/users/{quote(str(user_id), safe='')}",
                           headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=ADMIN_TIMEOUT_SECONDS)
    except Exception as e:  # noqa: BLE001
        logger.error("account deletion: admin API call failed: %s", type(e).__name__)
        return False
    status = getattr(resp, "status_code", 0)
    if 200 <= status < 300 or status == 404:
        return True
    logger.error("account deletion: admin API answered %s", status)
    return False


def _log(outcome: str, counts: Dict[str, int]) -> None:
    logger.info("ACCOUNT_DELETED outcome=%s %s", outcome, " ".join(f"{k}={int(v)}" for k, v in sorted(counts.items())))


def delete_account(user_id: str, chat_service: Any, thread_ids: List[str], settings: Optional[Tuple[str, str]] = None,
                   http_delete: Optional[Callable[..., Any]] = None, env=None) -> Dict[str, int]:
    """The whole deletion after the busy check. Raises AccountDeletionError (503 / 500 / 502); returns the counts."""
    settings = settings or admin_settings(env)
    if settings is None:
        logger.error("account deletion: reason=not_configured")
        raise AccountDeletionError(503, "not_configured", MSG_NOT_CONFIGURED)
    if thread_ids:
        try:
            chat_service._remove_checkpoints(thread_ids)    # before the database step, as delete-all does
        except Exception as e:  # noqa: BLE001
            logger.error("account deletion: reason=checkpoints_failed (%s)", type(e).__name__)
            raise AccountDeletionError(500, "internal", MSG_DB_FAILED)
    db = chat_service._session()
    try:
        with db.begin():
            counts = delete_user_rows(db, user_id, chat_service, thread_ids)
    except AccountDeletionError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.error("account deletion: reason=database_failed (%s)", type(e).__name__)
        raise AccountDeletionError(500, "internal", MSG_DB_FAILED)
    finally:
        db.close()
    if not delete_login(user_id, settings, http_delete):
        _log("login_not_deleted", counts)
        raise AccountDeletionError(502, "login_not_deleted", MSG_LOGIN_FAILED)
    _log("ok", counts)
    return counts
