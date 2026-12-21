"""Ask AI Stage 3a: the audit table `chat_actions` and the one place where a confirmed action is executed.

`ActionService.propose` writes a proposal (status `proposed`). `ActionService.decide` is the ONLY code path that executes
anything: it is called by `POST /chat/confirm` (a tap) and by the graph's `ask_user` node (a safeguarded typed "yes"); it is
never called from the model, from `/chat/stream` input directly, or from any tool. Checks, in order:
  1. the action is the caller's (and in the caller's thread, with the proposal's pending id)   -> 404
  2. the confirmation token matches (a tap only; constant-time compare of the stored hash)    -> 410
  3. a repeated tap of an executed action returns the STORED result and executes nothing       -> replay
  4. status is still `proposed` and the 15-minute window has not passed                        -> 410
  5. a typed "yes": it is the only live proposal of the thread                                  -> 410 otherwise
  6. execute through `services/portfolio_actions.py` (the REST routes' own code) inside a savepoint of the SAME transaction
     that records the result; a refused or failed write rolls back and records `failed`, never a partial change.
Sync SQLAlchemy (the project's driver); callers run it in a worker thread. The action row is locked (`FOR UPDATE`) so two
taps at once serialise and the second sees the first's result.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from . import actions as actions_mod
from . import chat_config, config

logger = logging.getLogger(__name__)

ANALYSE_HINT = " Ask me to analyse this trade whenever you like."      # appended after a TAPPED closed-trade save; a chips client gets a chip instead
_MESSAGE_NS = uuid.UUID("0b9a0a35-7a70-4c35-9f0b-0f8d3a7c1e55")


class ActionRequestError(Exception):
    """A request the endpoint answers with a status before any stream starts (404 not found, 410 pending_expired, 429)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


@dataclass
class Decision:
    action_id: str
    action_type: str
    status: str                       # executed | failed | cancelled
    text: str                         # one plain sentence for the user
    replay: bool = False              # a repeat tap: the stored result, nothing executed
    thread_id: Optional[str] = None
    run_id: Optional[str] = None
    result: Dict[str, Any] = field(default_factory=dict)


def result_message_id(action_id: str) -> str:
    return str(uuid.uuid5(_MESSAGE_NS, f"action-result:{action_id}"))


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class ActionService:
    def __init__(self, session_factory: Optional[Callable[[], Any]] = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._factory, self._clock = session_factory, clock

    def _session(self):
        if self._factory is None:
            from database import SessionLocal
            self._factory = SessionLocal
        return self._factory()

    # ============================================================================== proposals
    def propose(self, user_id: str, thread_id: str, run_id: str, action_type: str, params: Dict[str, Any], summary: str,
                pending_id: str, token_hash: str, expires_at: datetime) -> str:
        """Record a proposal and return its id. A new proposal drops the thread's earlier live ones (status `cancelled`,
        error_code `superseded`). At most `ACTION_PROPOSALS_PER_HOUR` proposals per user per hour (chat_config)."""
        import models
        if action_type not in actions_mod.ACTION_TYPES:
            raise ValueError("unknown action type")
        CA = models.ChatAction
        now = self._clock()
        db = self._session()
        try:
            existing = db.query(CA).filter(CA.user_id == user_id, CA.idempotency_key == pending_id).first()
            if existing is not None:                                   # a retry of the same proposal: same row
                return str(existing.id)
            recent = db.query(CA).filter(CA.user_id == user_id, CA.proposed_at >= now - timedelta(hours=1)).count()
            if recent >= chat_config.action_proposals_per_hour():
                raise ActionRequestError(429, "action_limit", "You have reached the limit of changes proposed in an hour. Please try again later.")
            for old in db.query(CA).filter(CA.user_id == user_id, CA.thread_id == thread_id, CA.status == "proposed").all():
                old.status, old.decided_at, old.error_code = "cancelled", now, "superseded"
            action_id = str(uuid.uuid4())
            db.add(CA(id=action_id, user_id=user_id, thread_id=thread_id, run_id=run_id, action_type=action_type, params=params, summary=summary,
                      status="proposed", idempotency_key=pending_id, confirmation_token_hash=token_hash, proposed_at=now, expires_at=expires_at))
            db.commit()
            return action_id
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def cancel_open(self, user_id: str, action_id: str, reason: str) -> bool:
        """The card was dropped (an unrelated message) or ran out: mark a still-`proposed` action `cancelled` or `expired`.
        Idempotent; an executed or already decided action is left alone. Returns True if a row changed."""
        import models
        CA = models.ChatAction
        now = self._clock()
        db = self._session()
        try:
            row = db.query(CA).filter(CA.id == action_id, CA.user_id == user_id).with_for_update().first()
            if row is None or row.status != "proposed":
                return False
            row.status, row.decided_at = ("expired" if reason == "expired" else "cancelled"), now
            row.error_code = reason if reason in ("dropped", "superseded", "expired") else None
            db.commit()
            return True
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def reissue_token(self, user_id: str, action_id: str) -> Optional[str]:
        """A new one-time token for a card that is being replayed to its owner (the stream that carried the first one was
        lost; only the hash is stored). None unless the action is still open; the earlier token stops working."""
        import models
        CA = models.ChatAction
        db = self._session()
        try:
            row = db.query(CA).filter(CA.id == action_id, CA.user_id == user_id).with_for_update().first()
            if row is None or row.status != "proposed" or self._clock() > _aware(row.expires_at):
                return None
            token = actions_mod.new_token()
            row.confirmation_token_hash = actions_mod.hash_token(token)
            db.commit()
            return token
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    # ============================================================================== the decision
    def decide(self, user_id: str, thread_id: str, pending_id: Optional[str], action_id: str, token: Optional[str], decision: str, via: str) -> Decision:
        import models
        if decision not in ("confirm", "cancel") or via not in ("tapped", "typed"):
            raise ActionRequestError(422, "invalid_request", "The request is not valid.")
        CA = models.ChatAction
        now = self._clock()
        db = self._session()
        try:
            act = db.query(CA).filter(CA.id == action_id, CA.user_id == user_id).with_for_update().first()
            # 1. ownership: another user's action, another thread's, or a wrong pending id is "not found", never "forbidden"
            if act is None or str(act.thread_id or "") != str(thread_id or "") or (pending_id is not None and act.idempotency_key != pending_id):
                raise ActionRequestError(404, "action_not_found", "That change was not found.")
            # 2. token (a tap): constant-time compare of hashes. A typed yes proves itself by being typed in the thread by the user.
            if via == "tapped" and not actions_mod.token_matches(act.confirmation_token_hash, token):
                raise ActionRequestError(410, "pending_expired", "That confirmation is no longer valid. Please ask again.")
            # 3. a repeat tap of an executed (or failed) action: the stored result, nothing runs twice
            if via == "tapped" and decision == "confirm" and act.status in ("executed", "failed"):
                stored = act.result if isinstance(act.result, dict) else {}
                text = stored.get("message") or (actions_mod.failure_sentence(act.error_code) if act.status == "failed" else "Done.")
                return Decision(str(act.id), act.action_type, act.status, text, replay=True, thread_id=str(act.thread_id), run_id=str(act.run_id) if act.run_id else None, result=stored)
            # 4. still open, and inside the 15-minute window
            if act.status != "proposed":
                raise ActionRequestError(410, "pending_expired", "That change was already handled or has expired. Please ask again.")
            if now > _aware(act.expires_at):
                act.status, act.decided_at, act.error_code = "expired", now, "expired"
                db.commit()
                raise ActionRequestError(410, "pending_expired", "That confirmation has expired. Please ask again.")
            if decision == "cancel":
                act.status, act.decided_at = "cancelled", now
                act.confirmed_via = via
                db.commit()
                return Decision(str(act.id), act.action_type, "cancelled", actions_mod.CANCELLED_SENTENCE, thread_id=str(act.thread_id), run_id=str(act.run_id) if act.run_id else None)
            # 5. only the newest live proposal of the thread can be confirmed, by a tap or a typed yes (a newer proposal normally
            #    cancels the older one at propose time; this is the second line of defence). A typed yes also needs to be the ONLY
            #    live proposal in the thread (rule 21a).
            live = [r for r in db.query(CA).filter(CA.user_id == user_id, CA.thread_id == thread_id, CA.status == "proposed").all() if now <= _aware(r.expires_at)]
            if any(_aware(r.proposed_at) > _aware(act.proposed_at) for r in live) or (via == "typed" and (len(live) != 1 or str(live[0].id) != str(act.id))):
                raise ActionRequestError(410, "pending_expired", "That change is no longer waiting for a confirmation.")
            # 6. execute inside one transaction: the business write in a savepoint, the audit row in the outer transaction
            act.status, act.confirmed_via, act.decided_at = "confirmed", via, now
            today = actions_mod.ist_today(now)
            params = dict(act.params or {})
            try:
                with db.begin_nested():
                    result = self._execute(db, user_id, act.action_type, params, today)
                    db.flush()
            except Exception as e:   # noqa: BLE001  -- the savepoint is rolled back: no partial change
                from services.portfolio_actions import ServiceError
                code = e.code if isinstance(e, ServiceError) else "internal"
                if not isinstance(e, ServiceError):
                    logger.error("action execution failed (%s)", type(e).__name__)
                act.status, act.error_code = "failed", str(code)[:60]
                text = actions_mod.failure_sentence(code if code in actions_mod.FAILURE_WORDS else None)
                act.result = {"message": text}
                db.commit()
                return Decision(str(act.id), act.action_type, "failed", text, thread_id=str(act.thread_id), run_id=str(act.run_id) if act.run_id else None, result={"message": text})
            text = actions_mod.result_sentence(act.action_type, params, result)
            if params.get("closed_trade") and via == "tapped":
                text += ANALYSE_HINT      # a tap runs no agent turn, so the review is offered, not run
            stored = {**result, "message": text}
            act.status, act.executed_at, act.result, act.error_code = "executed", now, stored, None
            db.commit()
            return Decision(str(act.id), act.action_type, "executed", text, thread_id=str(act.thread_id), run_id=str(act.run_id) if act.run_id else None, result=stored)
        except ActionRequestError:
            raise
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    # ============================================================================== execution (never called from anywhere else)
    @staticmethod
    def _execute(db, user_id: str, action_type: str, params: Dict[str, Any], today: date) -> Dict[str, Any]:
        from services import portfolio_actions as svc

        def d(v: Any) -> date:
            return v if isinstance(v, date) else date.fromisoformat(str(v))

        if action_type == "add_holding":
            if d(params["purchase_date"]) > today:
                raise svc.ServiceError(400, "Purchase date cannot be in the future", "date_future")
            row = svc.create_holding(db, user_id, params["stock_symbol"], int(params["quantity"]), float(params["avg_price"]), d(params["purchase_date"]),
                                     params["intended_holding_period"])
            return {"holding_id": str(row.id)}
        if action_type == "edit_holding":
            if svc.get_holding(db, user_id, params["holding_id"], held_only=True, lock=True) is None:
                raise svc.ServiceError(404, "Holding not found", "holding_not_found")
            changes = dict(params.get("changes") or {})
            if "purchase_date" in changes:
                changes["purchase_date"] = d(changes["purchase_date"])
                if changes["purchase_date"] > today:
                    raise svc.ServiceError(400, "Purchase date cannot be in the future", "date_future")
            if "quantity" in changes:
                changes["quantity"] = int(changes["quantity"])
            if "avg_price" in changes:
                changes["avg_price"] = float(changes["avg_price"])
            row = svc.update_holding(db, user_id, params["holding_id"], changes)
            return {"holding_id": str(row.id)}
        if action_type == "remove_holding":
            if svc.get_holding(db, user_id, params["holding_id"], held_only=True, lock=True) is None:
                raise svc.ServiceError(404, "Holding not found", "holding_not_found")
            svc.delete_holding(db, user_id, params["holding_id"])
            return {"holding_id": str(params["holding_id"])}
        if action_type == "record_sale" and params.get("closed_trade"):
            return ActionService._execute_closed_trade(db, user_id, params, today, d)
        if action_type == "record_sale":
            before = svc.get_holding(db, user_id, params["holding_id"], held_only=True)
            held_qty = before.quantity if before is not None else None
            rows = svc.sell_holding(db, user_id, params["holding_id"], int(params["sold_quantity"]), float(params["sold_price"]), d(params["sold_date"]), today=today)
            remaining = (held_qty - int(params["sold_quantity"])) if held_qty is not None else 0
            return {"sold_holding_ids": [str(r.id) for r in rows if r.status == "sold"], "remaining_quantity": max(0, remaining)}
        if action_type == "create_alert":
            row = svc.create_alert(db, user_id, params["alert_type"], params.get("stock_symbol"), params["score_type"], params["timeframe"],
                                   float(params["threshold_value"]), params["direction"], check_symbol=True)
            return {"alert_id": str(row.id)}
        if action_type == "edit_alert":
            row = svc.edit_alert(db, user_id, params["alert_id"], dict(params.get("changes") or {}))
            return {"alert_id": str(row.id)}
        if action_type == "delete_alert":
            svc.delete_alert(db, user_id, params["alert_id"])
            return {"alert_id": str(params["alert_id"])}
        raise ValueError("unknown action type")

    @staticmethod
    def _execute_closed_trade(db, user_id: str, params: Dict[str, Any], today: date, d: Callable[[Any], date]) -> Dict[str, Any]:
        """Add a closed trade (D9, rule 21f): the REST routes' own two write functions, chained inside the caller's savepoint, so one
        confirmation saves the holding AND its sale, or neither: any failure here propagates, and `decide` rolls the savepoint back
        (the purchase row disappears with it). A partial sale leaves the held remainder, exactly as the sell endpoint does."""
        from services import portfolio_actions as svc
        models = svc._models()
        symbol = str(params["stock_symbol"]).strip().upper()
        qty, sold_qty = int(params["quantity"]), int(params["sold_quantity"])
        avg, sold_price = float(params["avg_price"]), float(params["sold_price"])
        bought, sold_on = d(params["purchase_date"]), d(params["sold_date"])
        if bought > today:
            raise svc.ServiceError(400, "Purchase date cannot be in the future", "date_future")
        P = models.PortfolioHolding
        same = (db.query(P).filter(P.user_id == user_id, P.stock_symbol == symbol, P.status == "sold", P.sold_quantity == sold_qty,
                                   P.purchase_date == bought, P.sold_date == sold_on, P.avg_price == avg, P.sold_price == sold_price).first())
        if same is not None:                                         # the same trade was saved after the card was shown
            raise svc.ServiceError(409, "That trade is already saved", "duplicate_trade")
        row = svc.create_holding(db, user_id, symbol, qty, avg, bought, params["intended_holding_period"])
        rows = svc.sell_holding(db, user_id, row.id, sold_qty, sold_price, sold_on, today=today)
        return {"closed_trade": True, "sold_holding_ids": [str(r.id) for r in rows if r.status == "sold"],
                "remaining_quantity": max(0, qty - sold_qty)}

    # ============================================================================== the tapped result as a thread message
    def post_result_message(self, user_id: str, thread_id: str, action_id: str, text: str, payload: Optional[Dict[str, Any]] = None) -> None:
        """After a TAPPED decision the answer is also stored as the thread's next assistant message, so the thread shows
        the outcome on reopen and the old confirmation card is no longer its last message. Best effort."""
        import models
        now = self._clock()
        db = self._session()
        try:
            thread = db.query(models.ChatThread).filter(models.ChatThread.id == thread_id, models.ChatThread.user_id == user_id).first()
            if thread is None:
                return
            mid = result_message_id(action_id)
            if db.query(models.ChatMessage).filter(models.ChatMessage.id == mid).first() is not None:
                return
            db.add(models.ChatMessage(id=mid, thread_id=thread_id, user_id=user_id, role="assistant", kind="text", content=text, payload=payload, created_at=now))
            thread.message_count = (thread.message_count or 0) + 1
            thread.last_active_at = now
            db.commit()
        except Exception as e:   # noqa: BLE001
            db.rollback()
            logger.warning("could not store the action result message (%s)", type(e).__name__)
        finally:
            db.close()
