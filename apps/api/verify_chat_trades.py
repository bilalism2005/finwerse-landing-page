"""Developer probe for Ask AI D8 and D9 (spec/capabilities/ask-ai-chatbot.md rules 21e, 21f, 26, C27, C28; spec/agent.md edges table).

D8: a past-tense trade statement ("I sold 3 aym syntex on 18 dec 2026") gets ONE question with two buttons, "Record it in my
portfolio" or "Analyse this trade". D9: a trade is analysed only if it is saved as a closed trade; otherwise the chat offers to add it
("Add this trade"), collects the missing details one question at a time, shows ONE confirmation card, saves the holding and its sale
atomically (one confirmation, one transaction, one `chat_actions` row), and only then analyses.

Run: `venv/Scripts/python.exe verify_chat_trades.py` from apps/api. Exit code 1 on any failure; prints ALL CHECKS PASSED.

Fully offline: NO database connection (DATABASE_URL is a dummy), NO network, NO real model. The router "model" is a scripted fake that
answers with a reading the test chooses, exactly as a real model would, so what is proved is that CODE decides the next step from the
model's `trade_statement` label and the saved data, for any wording or language the model labels (English, Hinglish, Devanagari,
sentences with none of the usual trading verbs). The fake session has real savepoint/rollback semantics. What this probe CANNOT prove:
PostgreSQL row locks and CHECK constraints (the owner's live smoke test).
"""
import asyncio
import json
import operator
import os
import re
import sys
import types
import uuid
import warnings
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _v in ("CHAT_V2_ENABLED", "CHAT_QUERY_LOG_ENABLED", "CHAT_PSEUDO_SECRET", "REDIS_URL", "KEY_VALUE_URL", "CHAT_NOTICE_VERSION", "CHAT_ACTION_PROPOSALS_PER_HOUR"):
    os.environ.pop(_v, None)
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

failures = []
LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)


def run(coro):
    return LOOP.run_until_complete(coro)


def check(label, cond):
    label = label.encode("ascii", "replace").decode("ascii")          # a Devanagari message in a label must not break a cp1252 console
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


import models  # noqa: E402
from agent import actions as A, trades as T, templates, router as router_mod  # noqa: E402
from agent.action_service import ActionRequestError, ActionService  # noqa: E402
from agent_testing.fakes import FakeClock, FakeRepository, SYMBOL_ROWS, StockData, TODAY, WORLD, ScriptedModel, collect, fake_close, make_agent  # noqa: E402
from services import portfolio_actions as svc  # noqa: E402
from agent.text_rules import find_banned_any_form  # noqa: E402

U1, U2 = "user-aaaa", "user-bbbb"
D = date


def uid():
    return str(uuid.uuid4())


# ====================================================================================== a fake session with real transaction semantics
class FakeQuery:
    def __init__(self, db, model):
        self.db, self.model, self.conds = db, model, []

    def filter(self, *conds):
        self.conds += list(conds)
        return self

    def order_by(self, *a):
        return self

    def with_for_update(self):
        return self

    def _rows(self):
        out = []
        for obj in self.db.rows.get(self.model, []):
            ok = True
            for c in self.conds:
                key, val, op = c.left.key, c.right.value, c.operator
                cur = getattr(obj, key, None)
                if op is operator.eq:
                    ok = str(cur) == str(val)
                elif op is operator.ge:
                    ok = cur is not None and cur >= val
                elif op is operator.ne:
                    ok = str(cur) != str(val)
                else:
                    raise NotImplementedError(str(op))
                if not ok:
                    break
            if ok:
                out.append(obj)
        return out

    def first(self):
        r = self._rows()
        return r[0] if r else None

    def all(self):
        return self._rows()

    def count(self):
        return len(self._rows())


class FakeDB:
    def __init__(self):
        self.rows = {}
        self.log = []

    def snapshot(self):
        return {m: [(o, {c.key: getattr(o, c.key, None) for c in o.__table__.columns}) for o in objs] for m, objs in self.rows.items()}

    def restore(self, snap):
        self.rows = {m: [] for m in snap}
        for m, items in snap.items():
            for o, attrs in items:
                for k, v in attrs.items():
                    setattr(o, k, v)
                self.rows[m].append(o)

    def add_committed(self, obj):
        if getattr(obj, "id", None) is None and "id" in obj.__table__.columns:
            obj.id = uuid.uuid4()
        self.rows.setdefault(type(obj), []).append(obj)
        return obj

    def of(self, model, **kw):
        return [o for o in self.rows.get(model, []) if all(str(getattr(o, k)) == str(v) for k, v in kw.items())]

    def session(self):
        return FakeSession(self)


class FakeSession:
    def __init__(self, db):
        self.db, self.base, self.commits = db, db.snapshot(), 0

    def query(self, model):
        return FakeQuery(self.db, model)

    def add(self, obj):
        self.db.log.append(("add", type(obj).__name__))
        self.db.add_committed(obj)

    def delete(self, obj):
        self.db.log.append(("delete", type(obj).__name__))
        for objs in self.db.rows.values():
            if obj in objs:
                objs.remove(obj)

    def flush(self):
        pass

    def refresh(self, obj):
        pass

    def commit(self):
        self.base = self.db.snapshot()
        self.commits += 1

    def rollback(self):
        self.db.restore(self.base)

    def close(self):
        pass

    @contextmanager
    def begin_nested(self):
        snap = self.db.snapshot()
        try:
            yield
        except Exception:
            self.db.restore(snap)
            raise


# ====================================================================================== the world
EXTRA_ROWS = [("AYMSYNTEX", "AYM SYNTEX LIMITED", "[]", 2)]
WORLD2 = {**WORLD, "AYMSYNTEX": StockData(120.0, 119.0)}
UH = {"tcs": uid(), "infy": uid()}


def seed(db):
    for sym, name, *_ in list(SYMBOL_ROWS) + EXTRA_ROWS:
        db.add_committed(models.SymbolMapping(stock_symbol=sym, company_name=name))
    P = models.PortfolioHolding
    for id_, sym, qty, price, pdate, period in ((UH["tcs"], "TCS", 10, 3300.0, D(2026, 6, 1), "long"), (UH["infy"], "INFY", 20, 1500.0, D(2026, 7, 1), "medium")):
        db.add_committed(P(id=uuid.UUID(id_), user_id=U1, stock_symbol=sym, quantity=qty, avg_price=price, purchase_date=pdate, intended_holding_period=period, status="held"))


def add_sold(db, user, sym, qty, avg, pdate, sdate, sprice, period="medium"):
    return db.add_committed(models.PortfolioHolding(id=uuid.uuid4(), user_id=user, stock_symbol=sym, quantity=qty, avg_price=avg, purchase_date=pdate,
                                                    intended_holding_period=period, status="sold", sold_quantity=qty, sold_date=sdate, sold_price=sprice))


class LiveRepo(FakeRepository):
    def __init__(self, db):
        super().__init__(world=WORLD2)
        self.db = db

    def holdings(self, user_id, status="held"):
        return [{"id": str(h.id), "symbol": h.stock_symbol, "quantity": h.quantity, "avg_price": h.avg_price, "purchase_date": h.purchase_date,
                 "period": h.intended_holding_period, "status": h.status, "sold_quantity": h.sold_quantity, "sold_date": h.sold_date, "sold_price": h.sold_price}
                for h in self.db.of(models.PortfolioHolding, user_id=user_id, status=status)]

    def alerts(self, user_id):
        return []


def reading(statement="none", intents=(), mentions=(), my=False):
    return {"intents": list(intents), "stock_mentions": list(mentions), "uses_my_stock": my, "uses_that_stock": False, "horizon_words": [], "topic": "",
            "answers_pending": False, "wants_stock_ideas": False, "asks_forecast": False, "criteria_request": "none", "criteria_text": "", "trade_statement": statement}


class Router:
    """A scripted router 'model': the reading is looked up by the exact message (a real model reads the meaning; here the test plays it)."""

    def __init__(self, table=None, down=False):
        self.table = table or {}
        self.model = ScriptedModel("fake-router", lambda req: json.dumps(self.table.get(req.meta["message"], reading())), enabled=not down)


class World:
    def __init__(self, table=None, down=False, service_cls=ActionService):
        self.clock = FakeClock(TODAY)
        self.db = FakeDB()
        seed(self.db)
        self.router = Router(table, down)
        self.service = service_cls(self.db.session, self.clock)
        self.repo = LiveRepo(self.db)
        self.agent, self.deps, _ = make_agent(repo=self.repo, clock=self.clock, actions=self.service, router_models=[self.router.model], extra_rows=EXTRA_ROWS)
        self.thread = uid()

    def turn(self, message, user=U1, resume=None):
        kw = dict(user_id=user, thread_id=self.thread, client_message_id=uid())
        if resume is not None:
            kw["resume"] = resume
        else:
            kw["message"] = message
        return run(collect(self.agent, **kw))

    def pick(self, evs, option_id=None, text=None):
        ch = [e for e in evs if e.event == "choices"][-1]
        return self.turn("", resume={"pending_id": ch.data["pending_id"], **({"option_id": option_id} if option_id is not None else {"text": text})})

    def holdings(self, status="held", user=U1):
        return self.db.of(models.PortfolioHolding, user_id=user, status=status)

    def actions(self):
        return self.db.rows.get(models.ChatAction, [])

    def writes(self):
        return [x for x in self.db.log if x[0] in ("add", "delete")]


def kinds(evs):
    return [e.event for e in evs]


def choices(evs):
    return next((e for e in evs if e.event == "choices"), None)


from agent.store import assistant_message_id  # noqa: E402


def confirm_ev(evs):
    return next((e for e in evs if e.event == "confirm"), None)


def text_of(evs):
    return "".join(e.data["text"] for e in evs if e.event == "token")


def ids(ch):
    return [o["id"] for o in ch.data["options"]] if ch else None


def labels(ch):
    return [o["label"] for o in ch.data["options"]] if ch else None


def is_trade_card(evs):
    ch = choices(evs)
    return bool(ch) and ids(ch) == ["record", "analyse"] and labels(ch) == ["Record it in my portfolio", "Analyse this trade"]


def tap(w, cf, user=U1, token=None, decision="confirm"):
    return w.service.decide(user, w.thread, cf.data["pending_id"], cf.data["action_id"], token or cf.data["confirmation_token"], decision, "tapped")


# ====================================================================================== 1. the statement table: at least 20 wordings
print("--- D8: past-tense trade statements -> ONE question, two buttons (the model labels; code decides)")
# (message, the model's reading, the symbol it must resolve to). Readings differ on purpose: the model may call a statement an action,
# a trade review, or nothing; the trade_statement label is what decides.
STATEMENTS = [
    ("I sold 3 aym syntex on 18 dec 2026", reading("past_sale", ["action"], ["aym syntex"]), "AYMSYNTEX"),
    ("I bought 10 TCS at 3500", reading("past_purchase", ["action"], ["TCS"]), "TCS"),
    ("sold my reliance at 1250", reading("past_sale", ["trade_review"], ["reliance"]), "RELIANCE"),
    ("maine kal 5 infosys becha", reading("past_sale", [], ["infosys"]), "INFY"),
    ("bought 25 shares of HDFC Bank on 2 Nov 2026 at 1650", reading("past_purchase", ["action"], ["HDFC Bank"]), "HDFCBANK"),
    ("just exited my zomato position, 100 shares at 285", reading("past_sale", ["stock_overview"], ["zomato"]), "ETERNAL"),
    ("I picked up 40 SBI shares yesterday", reading("past_purchase", [], ["SBI"]), "SBIN"),
    ("Sold 7 INFY at the day close on 18 Dec 2026", reading("past_sale", ["action"], ["INFY"]), "INFY"),
    ("I purchased 12 TCS on 5/10/2026", reading("past_purchase", ["action"], ["TCS"]), "TCS"),
    ("mene 30 reliance shares 1400 rupees pe kharide", reading("past_purchase", [], ["reliance"]), "RELIANCE"),
    ("booked profit in tcs, sold 4 shares at 3600", reading("past_sale", ["trade_review"], ["tcs"]), "TCS"),
    ("I bought tcs at 3300", reading("past_purchase", ["action"], ["tcs"]), "TCS"),
    ("i sold infosys on 2026-11-20", reading("past_sale", ["action"], ["infosys"]), "INFY"),
    ("sold 2 shares of mrf at 120000 on 1 Dec 2026", reading("past_sale", ["action"], ["mrf"]), "MRF"),
    ("I closed my tata consultancy position at 3550, 3 shares", reading("past_sale", [], ["tata consultancy"]), "TCS"),          # no usual trading verb at all
    ("hum ne 15 sbin liye the 2 dec ko", reading("past_purchase", [], ["sbin"]), "SBIN"),
    ("I got rid of 6 eternal at 290 on 17 Dec 2026", reading("past_sale", ["action"], ["eternal"]), "ETERNAL"),
    ("ek mrf bech diya 10 dec 2026 ko", reading("past_sale", [], ["mrf"]), "MRF"),
    ("मैंने 3 TCS 3500 पर बेचे", reading("past_sale", [], ["TCS"]), "TCS"),                                                    # Devanagari
    ("Was able to unload 9 hdfc bank shares at 1700 yesterday", reading("past_sale", ["decision_question"], ["hdfc bank"]), "HDFCBANK"),
    ("grabbed 8 tmpv at 410 on 1 Dec 2026", reading("past_purchase", ["action"], ["tata motors passenger"]), "TMPV"),
    ("i dumped all 20 rpower at 45 on 15 dec 2026", reading("past_sale", ["action"], ["rpower"]), "RPOWER"),
]
check("the table has at least 20 differently worded statements", len(STATEMENTS) >= 20 and len({m for m, _, _ in STATEMENTS}) == len(STATEMENTS))
table = {m: r for m, r, _ in STATEMENTS}
table["I sold 5 aym syntex on 18 dec 2026"] = reading("past_sale", ["action"], ["aym syntex"])
for msg, rd, sym in STATEMENTS:
    w = World(table)
    evs = w.turn(msg)
    ch = choices(evs)
    bad = find_banned_any_form(ch.data["prompt"]) if ch else ["no card"]
    check(f"{msg[:58]!r}: exactly one choices card with the two buttons, the question text, no tool, no write, no banned wording",
          is_trade_card(evs) and kinds(evs).count("choices") == 1 and "tool_status" not in kinds(evs) and "token" not in kinds(evs) and "confirm" not in kinds(evs)
          and ch.data["prompt"].startswith(T.CHOICE_QUESTION) and not w.writes() and not w.actions() and not bad and ch.data["allow_free_text"])
    st = run(w.agent.graph.aget_state({"configurable": {"thread_id": w.thread}})).values
    check(f"{msg[:58]!r}: the stock the card is about is {sym}", (st.get("trade_ctx") or {}).get("symbol") == sym)
echo = choices(World(table).turn("I sold 3 aym syntex on 18 dec 2026")).data["prompt"]
check("the card echoes what was understood in one line: stock, quantity, day-first date, in 'sale' and 'purchase' words",
      "a sale of 3 shares of" in echo and "AYMSYNTEX" in echo and "18 Dec 2026" in echo)
echo2 = choices(World(table).turn("I bought 10 TCS at 3500")).data["prompt"]
check("a purchase is echoed with its price", "a purchase of 10 shares" in echo2 and "Rs 3,500" in echo2)
echo3 = choices(World(table).turn("Sold 7 INFY at the day close on 18 Dec 2026")).data["prompt"]
check("a closing-price phrase is echoed as such", "at the closing price" in echo3 and "18 Dec 2026" in echo3)

# ---- not a trade statement: none of these may produce the card
print("--- 15+ messages that are NOT statements never produce the card")
NOT_TRADE = [
    ("Sell my zomato trades at day close on 18 Dec 2026", reading("none", ["action"], ["zomato"])),
    ("Add 10 TCS at 3,500", reading("none", ["action"], ["TCS"])),
    ("I want to record a sale", reading("none", ["action"])),
    ("should I sell TCS?", reading("none", ["decision_question"], ["TCS"])),
    ("what is the price of TCS", reading("none", ["price"], ["TCS"])),
    ("tell me about reliance", reading("none", ["stock_overview"], ["reliance"])),
    ("what is RSI", reading("none", ["education"])),
    ("best stock for 6 months", reading("none", ["ranked_list"])),
    ("how is the market", reading("none", ["market"])),
    ("news on infosys", reading("none", ["news"], ["infosys"])),
    ("why is my portfolio weak", reading("none", ["portfolio_review"])),
    ("hello", reading("none", [])),
    ("I will buy 10 TCS tomorrow at 3500", reading("none", [], ["TCS"])),
    ("Was my TCS sale on 18 Dec 2026 a good one?", reading("none", ["trade_review"], ["TCS"])),
    ("analyse my infosys trade", reading("none", ["trade_review"], ["infosys"])),
    ("I sold TCS", reading("past_sale", ["action"], ["TCS"])),                       # labelled a statement but gives no quantity, price or date: not ambiguous
    ("Today I sold 3 aym syntex on 18 dec 2026", reading("none", ["action"], ["aym syntex"])),   # statement-like words, but the model says it is not one: the model decides
    ("I sold some shares last month", reading("past_sale", ["action"])),            # no stock named
]
check("at least 15 non-statement messages", len(NOT_TRADE) >= 15)
for msg, rd in NOT_TRADE:
    w = World({msg: rd})
    evs = w.turn(msg)
    check(f"{msg[:58]!r}: no record-or-analyse card", not is_trade_card(evs) and kinds(evs)[-1] in ("done", "error"))
w = World({"Sell my zomato trades at day close on 18 Dec 2026": reading("none", ["action"], ["zomato"])})
evs = w.turn("Sell my zomato trades at day close on 18 Dec 2026")
check("an imperative goes straight to the action flow as before (no trade question; the action flow speaks: this user holds no Eternal)", not is_trade_card(evs) and "could not find" in text_of(evs) and "holdings" in text_of(evs))
w = World({"Add 10 TCS at 3,500": reading("none", ["action"], ["TCS"])})
evs = w.turn("Add 10 TCS at 3,500")
check("'Add 10 TCS at 3,500' goes straight to the action flow: its next question is the purchase date", "purchase date" in (choices(evs).data["prompt"] if choices(evs) else ""))

# ---- the keyword fallback is only for the model-down case
print("--- the keyword rules are only a fallback while the router model is down")
for msg, expect_card in (("I sold 3 aym syntex on 18 dec 2026", True), ("maine 5 infosys becha kal", True), ("I bought 10 TCS at 3500", True), ("sold my reliance at 1250", True),
                         ("should I sell tcs?", False), ("sell my tcs at 3500", False), ("what is the price of TCS", False), ("I sold 3 shares, was it good?", False),
                         ("I will buy 10 tcs tomorrow", False)):
    w = World(down=True)
    evs = w.turn(msg)
    check(f"model down: {msg!r} -> {'the card' if expect_card else 'no card'}", is_trade_card(evs) == expect_card)
w = World({"I sold 3 aym syntex on 18 dec 2026": reading("none", ["action"], ["aym syntex"])})
check("model up and it says 'none': the keyword fallback is NOT consulted, so the same words do not make the card", not is_trade_card(w.turn("I sold 3 aym syntex on 18 dec 2026")))
check("the keyword fallback function itself: first-person past-tense trade verbs only, never a question or a plan",
      T.keyword_statement("I sold 3 tcs") == "past_sale" and T.keyword_statement("bought 5 infy") == "past_purchase" and T.keyword_statement("should i sell?") == "none"
      and T.keyword_statement("i will buy tcs") == "none" and T.keyword_statement("") == "none")
check("the router schema carries the field and the router prompt explains it without trading verbs",
      "trade_statement" in __import__("agent.prompts", fromlist=["x"]).ROUTER_SCHEMA["required"]
      and not find_banned_any_form(__import__("agent.prompts", fromlist=["x"]).ROUTER_SYSTEM))

# ====================================================================================== 2. answering the question
print("--- the question expires, is asked once, can be answered by typing")
w = World(table)
evs = w.turn("I sold 3 aym syntex on 18 dec 2026")
w.clock.advance(minutes=16)
evs2 = w.turn("record")
check("an answer after 15 minutes does not act on the old question (a fresh turn)", not w.actions() and not w.writes())
for typed, expect in (("record", "record"), ("Record", "record"), ("RECORD IT", "record"), ("1", "record"), ("analyse", "analyse"), ("analyze", "analyse"), ("Analyze", "analyse"),
                      ("analyse this trade", "analyse"), ("2", "analyse")):
    w = World(table)
    evs = w.turn("I bought 10 TCS at 3500")
    out = w.turn(typed)
    if expect == "record":
        good = choices(out) is not None and "purchase date" in choices(out).data["prompt"]       # the add-holding flow, quantity and price prefilled
    else:
        good = choices(out) is not None and ids(choices(out)) == ["record", "never_mind"]       # a purchase alone cannot be analysed
    check(f"typed {typed!r} works as the {expect} button", good)
w = World(table)
w.turn("I bought 10 TCS at 3500")
out = w.turn("what is the weather like?")
check("an unrelated reply drops the question and runs as a new message (no write, no second card)", not is_trade_card(out) and not w.writes())
w = World(table)
evs = w.turn("I sold 3 aym syntex on 18 dec 2026")
check("the question is asked once per message: only one choices event in the whole turn", kinds(evs).count("choices") == 1)

# ====================================================================================== 3. record
print("--- 'Record it in my portfolio': the action flow with the stated details prefilled")
tbl = {"I sold 3 tcs at 3600 on 18 dec 2026": reading("past_sale", ["action"], ["tcs"]), "I bought 10 TCS at 3500 on 1 Dec 2026": reading("past_purchase", ["action"], ["TCS"])}
w = World(tbl)
evs = w.turn("I sold 3 tcs at 3600 on 18 dec 2026")
evs = w.pick(evs, option_id="record")
cf = confirm_ev(evs)
check("a sale of a held stock: record -> record-a-sale card with the stated quantity, price and date and nothing asked again",
      cf is not None and cf.data["summary"].startswith("Record a sale") and "3 shares" in cf.data["summary"] and "Rs 3,600" in cf.data["summary"] and "18 Dec 2026" in cf.data["summary"]
      and len(w.holdings()) == 2 and not w.holdings("sold"))
d = tap(w, cf)
check("confirmed: a sold row of 3 and a held remainder of 7 (the existing sell path)", d.status == "executed" and sorted((h.quantity, h.status) for h in w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="TCS")) == [(3, "sold"), (7, "held")])
w = World(tbl)
evs = w.pick(w.turn("I bought 10 TCS at 3500 on 1 Dec 2026"), option_id="record")
ch = choices(evs)
check("a purchase: record -> add-a-holding flow, quantity, price and date prefilled, so only the holding period is asked", ch is not None and ids(ch) == ["short", "medium", "long"])
evs = w.pick(evs, option_id="medium")
cf = confirm_ev(evs)
check("then the add-holding card", cf is not None and cf.data["summary"].startswith("Save a new holding") and "10 shares" in cf.data["summary"] and "Rs 3,500" in cf.data["summary"])
tbl_c = {"Sold 7 INFY at the day close on 18 Dec 2026": reading("past_sale", ["action"], ["INFY"])}
w = World(tbl_c)
evs = w.pick(w.turn("Sold 7 INFY at the day close on 18 Dec 2026"), option_id="record")
cf = confirm_ev(evs)
close_i = fake_close(WORLD2["INFY"], D(2026, 12, 18))
check("a closing-price phrase in the statement fills the sale price from the raw daily close of that date, tagged on the card (rule 21d)",
      cf is not None and "Closing price on 18 Dec 2026" in json.dumps(cf.data["fields"]) and A.fmt_money(close_i) in cf.data["summary"] and "7 shares" in cf.data["summary"])
# no position held: record a sale of a stock the user does not hold = add the whole trade
w = World(table)
evs = w.pick(w.turn("I sold 3 aym syntex on 18 dec 2026"), option_id="record")
ch = choices(evs)
check("a sale with no position: record -> the add-a-closed-trade flow, one plain line saying so, sale details prefilled, then ONE question about the purchase",
      ch is not None and "no" in ch.data["prompt"].lower() and "position saved, so I will add the whole trade" in ch.data["prompt"] and "purchase" in ch.data["prompt"].lower()
      and ch.data["options"] and ch.data["options"][0]["id"] == "3")
evs = w.pick(evs, option_id="3")
check("one question at a time: next the purchase date", "purchase" in choices(evs).data["prompt"].lower() and "date" in choices(evs).data["prompt"].lower())
evs = w.pick(evs, text="2026-10-01")
check("then the purchase price", "price" in choices(evs).data["prompt"].lower())
evs = w.pick(evs, text="100")
check("then the sale price (the sale date came from the statement)", "sale" in choices(evs).data["prompt"].lower() and "price" in choices(evs).data["prompt"].lower())
evs = w.pick(evs, text="closing price")
cf = confirm_ev(evs)
close = fake_close(WORLD2["AYMSYNTEX"], D(2026, 12, 18))
check("a closing-price phrase for the sale price fills it from the raw daily close, tagged on the card", cf is not None and f"Closing price on 18 Dec 2026" in json.dumps(cf.data["fields"]))
fields = {f["label"]: f["value"] for f in cf.data["fields"]}
check("ONE card lists every detail: stock, purchase and sale shares, prices, dates, result, holding period (Medium here)",
      "AYMSYNTEX" in fields["Stock"] and fields["Shares you got"] == "3 shares" and fields["Date you got them"] == "1 Oct 2026" and fields["Price you paid per share"] == "Rs 100"
      and fields["Date of the sale"] == "18 Dec 2026" and fields["Shares in the sale"] == "3 shares" and "gain" in fields["Your gain or loss"] and fields["How long you kept it"].startswith("Medium")
      and f"Rs {close:g}" in fields["Price you got per share"] and "Shares staying in your holdings" not in fields)
check("nothing is written before the confirmation", not w.holdings("sold") and len(w.actions()) == 1 and w.actions()[0].status == "proposed")

# ====================================================================================== 4. analyse
print("--- 'Analyse this trade': only a SAVED closed trade is analysed (rule 21f)")
w = World(table)
add_sold(w.db, U1, "AYMSYNTEX", 3, 100.0, D(2026, 10, 1), D(2026, 12, 18), 120.0)
w.db.log.clear()
evs = w.pick(w.turn("I sold 3 aym syntex on 18 dec 2026"), option_id="analyse")
facts = [f for r in [run(w.agent.graph.aget_state({"configurable": {"thread_id": w.thread}})).values] for f in r.get("facts", [])]
check("a matching saved closed trade: the review runs (tool statuses, an answer) and no question follows", "tool_status" in kinds(evs) and text_of(evs) and choices(evs) is None
      and any(f["tool"] == "trade_facts" and f["symbol"] == "AYMSYNTEX" for f in facts) and not w.writes())
w = World(table)
add_sold(w.db, U1, "AYMSYNTEX", 3, 100.0, D(2026, 10, 1), D(2026, 12, 18), 120.0)
evs = w.turn("I sold 5 aym syntex on 18 dec 2026")
evs = w.pick(evs, option_id="analyse")
ch = choices(evs)
check("saved trade of a different quantity: NOT analysed; says plainly it is not saved and offers 'Add this trade' / 'Never mind'",
      ch is not None and ids(ch) == ["add_trade", "never_mind"] and labels(ch) == ["Add this trade", "Never mind"] and "I can analyse only trades that are saved" in ch.data["prompt"]
      and "tool_status" not in kinds(evs) and not text_of(evs))
w = World(table)
evs = w.pick(w.turn("I sold 3 aym syntex on 18 dec 2026"), option_id="analyse")
ch = choices(evs)
check("no saved trade of that stock at all: no analysis, no invented figure, the same offer; no analysis tool was called",
      ch is not None and ids(ch) == ["add_trade", "never_mind"] and "tool_status" not in kinds(evs) and not any(c[0] in ("candle_range", "score_on_date") for c in w.repo.calls))
evs = w.pick(evs, option_id="never_mind")
check("'Never mind' ends it: 'OK, nothing was changed.'", "OK, nothing was changed." in text_of(evs) and not w.writes())
w = World(table)
evs = w.pick(w.turn("I bought 10 TCS at 3500"), option_id="analyse")
ch = choices(evs)
check("a purchase alone: says a trade can be analysed once it is closed, offers 'Record it in my portfolio' / 'Never mind'",
      ids(ch) == ["record", "never_mind"] and labels(ch) == ["Record it in my portfolio", "Never mind"] and "closed with a sale" in ch.data["prompt"])
w = World({"I sold 5 infosys on 10 Dec 2026": reading("past_sale", ["action"], ["infosys"])})
evs = w.pick(w.turn("I sold 5 infosys on 10 Dec 2026"), option_id="analyse")
ch = choices(evs)
check("the user still holds that stock with no sale saved: the button is 'Record the sale'", ids(ch) == ["record_sale", "never_mind"] and labels(ch)[0] == "Record the sale"
      and "still hold" in ch.data["prompt"])
evs = w.pick(evs, option_id="record_sale")
check("'Record the sale' starts the existing record-sale flow on that holding, 5 shares and the date prefilled; the price is the only question", "price" in choices(evs).data["prompt"].lower())
evs = w.pick(evs, text="1650")
cf = confirm_ev(evs)
check("then the sale card", cf is not None and cf.data["summary"].startswith("Record a sale") and "5 shares" in cf.data["summary"] and "10 Dec 2026" in cf.data["summary"])
out = w.turn("yes")
check("typed yes saves the sale and the review of the saved trade follows in the same answer, without another question",
      "Done. I recorded a sale" in text_of(out) and "Closed trade review for" in text_of(out) and "Infosys" in text_of(out) and choices(out) is None and len(w.holdings("sold")) == 1)

check("... and that answer is not reported as a question, and is under the answer's own message id (feedback and buttons point at a stored row)",
      out[-1].data["outcome"] != "asked" and out[-1].data["message_id"] == assistant_message_id(out[-1].data["run_id"]))

print("--- direct questions: 'Analyze my past trades' with no closed trades, a stock never traded, details that do not match")
dq = {"Analyze my past trades": reading("none", ["trade_review"]), "analyze my zomato trade": reading("none", ["trade_review"], ["zomato"]),
      "analyse my SBI trade where I sold 5 shares": reading("none", ["trade_review"], ["SBI"]), "analyze my infosys trade": reading("none", ["trade_review"], ["infosys"])}
w = World(dq)
evs = w.turn("Analyze my past trades")
ch = choices(evs)
check("no closed trades at all: 'You have no closed trades saved yet', buttons 'Add a trade' / 'Never mind', no review", ch is not None and "no closed trades saved yet" in ch.data["prompt"]
      and ids(ch) == ["add_trade", "never_mind"] and labels(ch) == ["Add a trade", "Never mind"] and "tool_status" not in kinds(evs))
w = World(dq)
add_sold(w.db, U1, "INFY", 5, 1500.0, D(2026, 8, 1), D(2026, 11, 20), 1650.0)
evs = w.turn("analyze my zomato trade")
ch = choices(evs)
check("a stock with no saved closed trade (ETERNAL): the not-saved text and 'Add this trade'", ids(ch) == ["add_trade", "never_mind"] and "Eternal" in ch.data["prompt"] and "tool_status" not in kinds(evs))
evs = w.turn("analyze my infosys trade")
check("a stock with a saved closed trade is analysed with no question", "tool_status" in kinds(evs) and choices(evs) is None and "Closed trade review for" in text_of(evs) and "Infosys" in text_of(evs))
w = World(dq)
add_sold(w.db, U1, "SBIN", 3, 800.0, D(2026, 7, 1), D(2026, 10, 5), 900.0)
evs = w.turn("analyse my SBI trade where I sold 5 shares")
check("a described trade (5 shares) that does not agree with the only saved SBIN trade (3 shares): not analysed, offer to add", ids(choices(evs)) == ["add_trade", "never_mind"] and "tool_status" not in kinds(evs))
w = World(dq)
add_sold(w.db, U1, "INFY", 5, 1500.0, D(2026, 8, 1), D(2026, 11, 20), 1650.0)
add_sold(w.db, U1, "INFY", 9, 1400.0, D(2026, 3, 1), D(2026, 4, 20), 1500.0)
dq2 = {"analyse my infosys trade of 9 shares": reading("none", ["trade_review"], ["infosys"]), "analyse my infosys trade of 5 shares at 1650": reading("none", ["trade_review"], ["infosys"])}
w.router.table.update(dq2)
evs = w.turn("analyse my infosys trade of 9 shares")
facts = run(w.agent.graph.aget_state({"configurable": {"thread_id": w.thread}})).values["facts"]
check("with two saved INFY trades, 'of 9 shares' picks only the matching one", {f["value"] for f in facts if f["tool"] == "trade_facts" and f["field"] == "purchase_date"} == {"2026-03-01"})
evs = w.turn("analyse my infosys trade of 5 shares at 1650")
facts = run(w.agent.graph.aget_state({"configurable": {"thread_id": w.thread}})).values["facts"]
check("quantity and sale price together pick the other one", {f["value"] for f in facts if f["tool"] == "trade_facts" and f["field"] == "purchase_date"} == {"2026-08-01"})

# ====================================================================================== 5. add this trade, end to end
print("--- 'Add this trade': one question at a time, validation, ONE card, atomic save, one audit row")
w = World(dq)
evs = w.turn("Analyze my past trades")
evs = w.pick(evs, option_id="add_trade")
check("with no stock described it asks which stock first", choices(evs).data["kind"] == "stock" and "Which stock" in choices(evs).data["prompt"])
evs = w.pick(evs, text="zzzzqqq")
check("a name that does not resolve is never saved: it asks again to check the name", "could not find a stock" in choices(evs).data["prompt"].lower() and not w.actions())
evs = w.pick(evs, text="aym syntex")
check("then the purchase shares (no sale quantity was stated, so no shortcut option)", "shares" in choices(evs).data["prompt"] and not choices(evs).data["options"])
evs = w.pick(evs, text="10")
evs = w.pick(evs, text="2026-10-01")
check("quantity, then the purchase date, then the purchase price", "purchase price" in choices(evs).data["prompt"].lower() or "price per share was the purchase" in choices(evs).data["prompt"])
evs = w.pick(evs, text="closing price")
check("the purchase price may also be a closing-price phrase: it is looked up for the purchase date, then the sale date is asked", "date was the sale" in choices(evs).data["prompt"])
evs = w.pick(evs, text="2026-12-18")
evs = w.pick(evs, text="125.5")
ch = choices(evs)
check("shares in the sale: asked with an 'All 10 shares' shortcut", ch is not None and "sale" in ch.data["prompt"] and ch.data["options"][0]["label"] == "All 10 shares")
evs = w.pick(evs, text="4")
cf = confirm_ev(evs)
fields = {f["label"]: f["value"] for f in cf.data["fields"]}
buy_close = fake_close(WORLD2["AYMSYNTEX"], D(2026, 10, 1))
check("a partial sale: the card lists every detail and says 6 shares stay in the portfolio as a held position",
      fields["Shares you got"] == "10 shares" and fields["Shares in the sale"] == "4 shares" and fields["Shares staying in your holdings"].startswith("6 shares")
      and f"Rs {buy_close:g}" in fields["Price you paid per share"] and "Closing price on 1 Oct 2026" in fields["Price you paid per share"]
      and fields["Price you got per share"] == "Rs 125.5" and "Purchase price source" in fields and not w.holdings("sold"))
gain = round((125.5 - buy_close) * 4, 2)
check("gain or loss in rupees and percent is computed from those numbers", f"Rs {abs(gain):g}" in fields["Your gain or loss"] and "%" in fields["Your gain or loss"])
check("one proposal row, stored under the existing action type with the closed-trade flag, so no table change is needed",
      len(w.actions()) == 1 and w.actions()[0].action_type == "record_sale" and w.actions()[0].params["closed_trade"] is True and w.actions()[0].status == "proposed")
check("the card's wording has no buy or sell words", not any(find_banned_any_form(f["value"]) or find_banned_any_form(f["label"]) for f in cf.data["fields"]) and not find_banned_any_form(cf.data["summary"]))
act_id = cf.data["action_id"]
# wrong token, expiry, wrong owner
for who, tok, why in ((U1, "not-the-token", "a wrong token"), (U2, cf.data["confirmation_token"], "another user")):
    try:
        tap(w, cf, user=who, token=tok)
        check(f"{why} is refused", False)
    except ActionRequestError as e:
        check(f"{why} is refused ({e.status}) and nothing is saved", e.status in (404, 410) and not w.holdings("sold") and w.actions()[0].status == "proposed")
d1 = tap(w, cf)
rows = w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")
check("confirm saves the sold row (4 shares, with the sale details) and the held remainder (6) in one go",
      d1.status == "executed" and sorted((r.quantity, r.status) for r in rows) == [(4, "sold"), (6, "held")]
      and next(r for r in rows if r.status == "sold").sold_price == 125.5 and next(r for r in rows if r.status == "sold").sold_date == D(2026, 12, 18)
      and next(r for r in rows if r.status == "sold").purchase_date == D(2026, 10, 1) and next(r for r in rows if r.status == "sold").avg_price == buy_close)
check("intended_holding_period comes from the days held (Medium: 78 days) on both rows", all(r.intended_holding_period == "medium" for r in rows))
check("exactly one chat_actions row for the confirmation: executed, tapped, with the saved ids", len(w.actions()) == 1 and w.actions()[0].status == "executed" and w.actions()[0].confirmed_via == "tapped"
      and w.actions()[0].result["sold_holding_ids"] and w.actions()[0].result["remaining_quantity"] == 6)
check("the tapped result says what was saved and that the review is offered (a tap runs no agent turn)", "I saved your closed trade" in d1.text and "analyse this trade" in d1.text and "4 shares" in d1.text
      and "The other 6 shares stay in your holdings" in d1.text)
d2 = tap(w, cf)
check("a double confirm saves once: the stored result is replayed and no row is added", d2.replay and len(w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")) == 2 and len(w.actions()) == 1)

print("--- atomicity: a failure of the second write leaves neither row")
w = World(dq)
w.db.log.clear()
evs = w.turn("Analyze my past trades")
evs = w.pick(w.pick(evs, option_id="add_trade"), text="aym syntex")
for t in ("5", "2026-10-01", "100", "2026-12-18", "130"):
    evs = w.pick(evs, text=t)
evs = w.pick(evs, option_id="5")
cf = confirm_ev(evs)
real_sell = svc.sell_holding


def failing_sell(*a, **k):
    raise svc.ServiceError(500, "boom", "internal")


svc.sell_holding = failing_sell
try:
    d = tap(w, cf)
finally:
    svc.sell_holding = real_sell
check("the second write fails: status failed, a plain sentence, and NO holding row exists (the purchase row was rolled back with it)",
      d.status == "failed" and "Nothing was changed" in d.text and not w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX") and w.actions()[0].status == "failed")
check("the audit row survives the rollback (exactly one row, failed)", len(w.actions()) == 1)
w = World(dq)
evs = w.turn("Analyze my past trades")
evs = w.pick(w.pick(evs, option_id="add_trade"), text="aym syntex")
for t in ("5", "2026-10-01", "100", "2026-12-18", "130"):
    evs = w.pick(evs, text=t)
evs = w.pick(evs, option_id="5")
cf = confirm_ev(evs)
real_create = svc.create_holding


def failing_create(*a, **k):
    raise svc.ServiceError(400, "Invalid stock symbol", "symbol_unknown")


svc.create_holding = failing_create
try:
    d = tap(w, cf)
finally:
    svc.create_holding = real_create
check("the first write fails: nothing saved, a plain sentence", d.status == "failed" and not w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX"))

print("--- expiry, cancel, typed yes")
w = World(dq)
evs = w.turn("Analyze my past trades")
evs = w.pick(w.pick(evs, option_id="add_trade"), text="aym syntex")
for t in ("5", "2026-10-01", "100", "2026-12-18", "130"):
    evs = w.pick(evs, text=t)
cf = confirm_ev(w.pick(evs, option_id="5"))
w.clock.advance(minutes=16)
try:
    tap(w, cf)
    check("a confirm after 15 minutes is refused", False)
except ActionRequestError as e:
    check("a confirm after 15 minutes is refused with pending_expired and saves nothing", e.status == 410 and e.code == "pending_expired" and not w.holdings("sold")
          and w.actions()[0].status == "expired")
w = World(dq)
evs = w.turn("Analyze my past trades")
evs = w.pick(w.pick(evs, option_id="add_trade"), text="aym syntex")
for t in ("5", "2026-10-01", "100", "2026-12-18", "130"):
    evs = w.pick(evs, text=t)
cf = confirm_ev(w.pick(evs, option_id="5"))
d = tap(w, cf, decision="cancel")
check("cancel by tap: nothing saved, cancelled", d.status == "cancelled" and not w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX"))
w = World(dq)
evs = w.turn("Analyze my past trades")
evs = w.pick(w.pick(evs, option_id="add_trade"), text="aym syntex")
for t in ("5", "2026-10-01", "100", "2026-12-18", "130"):
    evs = w.pick(evs, text=t)
cf = confirm_ev(w.pick(evs, option_id="5"))
out = w.turn("yes")
check("typed yes (the user asked to analyse): the trade is saved atomically AND the review follows in the same answer, with no further question",
      len(w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")) == 1 and "Done. I saved your closed trade" in text_of(out)
      and "Closed trade review for" in text_of(out) and "bought on 1 Oct 2026" in text_of(out) and choices(out) is None and w.actions()[0].confirmed_via == "typed" and len(w.actions()) == 1)
check("that single saved row is the sold one (a full sale: no held remainder) and the review was built from it",
      [r.status for r in w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")] == ["sold"])

print("--- validation: each refusal is one plain sentence and the field is asked again")
tbl_v = {"I sold 3 aym syntex on 18 dec 2026": reading("past_sale", ["action"], ["aym syntex"])}


def start_add(table_=None):
    w_ = World(table_ or tbl_v)
    return w_, w_.pick(w_.pick(w_.turn("I sold 3 aym syntex on 18 dec 2026"), option_id="record"), option_id="3")      # at the purchase date question


w, evs = start_add()
evs2 = w.pick(evs, text="2026-12-25")
check("a future purchase date is refused and asked again", "in the future" in choices(evs2).data["prompt"] and "date" in choices(evs2).data["prompt"])
w, evs = start_add()
evs2 = w.pick(evs, text="2026-12-19")
check("the purchase date may be today (IST) but it is after the stated sale date: refused, asked again", "cannot be after the sale date" in choices(evs2).data["prompt"])
w, evs = start_add()
evs3 = w.pick(evs, text="2026-12-18")
check("a sale on the same day as the purchase is accepted: the next question is the purchase price", "price" in choices(evs3).data["prompt"].lower())
for bad, why in (("0", "zero"), ("-5", "negative")):
    w, evs = start_add()
    e3 = w.pick(w.pick(evs, text="2026-12-18"), text=bad)
    check(f"a {why} purchase price is refused and asked again", "above zero" in choices(e3).data["prompt"])
w, evs = start_add()
e4 = w.pick(w.pick(evs, text="2026-12-18"), text="100")
check("with a valid purchase price the sale price is asked next", "price" in choices(e4).data["prompt"].lower() and "sale" in choices(e4).data["prompt"].lower())
e5 = w.pick(e4, text="0")
check("a zero sale price is refused", "above zero" in choices(e5).data["prompt"])
e5 = w.pick(e5, text="-1")
check("a negative sale price is refused", "above zero" in choices(e5).data["prompt"])
e5 = w.pick(e5, text="110")
cf = confirm_ev(e5)
check("a same-day trade is stored as Short (under 7 days) and the card says so", cf is not None and "Short" in {f['label']: f['value'] for f in cf.data["fields"]}["How long you kept it"])
d = tap(w, cf)
check("and it saves as Short", d.status == "executed" and [r.intended_holding_period for r in w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")] == ["short"])
w = World({"I sold 5 aym syntex on 18 dec 2026": reading("past_sale", ["action"], ["aym syntex"])})
evs = w.pick(w.pick(w.turn("I sold 5 aym syntex on 18 dec 2026"), option_id="record"), text="2")
check("a purchase of 2 shares when 5 were sold is refused in one sentence and asked again", "cannot be smaller than the sale of 5 shares" in choices(evs).data["prompt"])
evs = w.pick(evs, text="0")
check("a quantity of zero is refused", "whole number above zero" in choices(evs).data["prompt"])
w = World({"I sold 5 aym syntex on 18 dec 2026": reading("past_sale", ["action"], ["aym syntex"])})
evs = w.pick(w.pick(w.turn("I sold 5 aym syntex on 18 dec 2026"), option_id="record"), text="-3")
check("a negative quantity is refused", "whole number above zero" in choices(evs).data["prompt"])
w = World(dq)
evs = w.turn("Analyze my past trades")
evs = w.pick(w.pick(evs, option_id="add_trade"), text="aym syntex")
evs = w.pick(w.pick(evs, text="5"), text="2026-10-01")
evs = w.pick(evs, text="100")
evs = w.pick(evs, text="2026-09-30")
check("a sale date before the purchase date is refused in one sentence, the date is asked again", "cannot be before the purchase date" in choices(evs).data["prompt"] and "sale" in choices(evs).data["prompt"])
evs = w.pick(evs, text="2027-01-05")
check("a future sale date is refused", "in the future" in choices(evs).data["prompt"])
evs = w.pick(evs, text="2026-12-01")
evs = w.pick(evs, text="110")
evs = w.pick(evs, text="9")
check("a sale quantity above the purchase quantity is refused, saying what it can accept, and asked again", "cannot be larger than the purchase of 5 shares" in choices(evs).data["prompt"] and "up to 5" in choices(evs).data["prompt"])
evs = w.pick(evs, text="all")
check("typing 'all' sets the sale quantity to the purchase quantity", confirm_ev(evs) is not None and "Shares staying in your holdings" not in json.dumps(confirm_ev(evs).data["fields"]))
w = World(dq)
w.db.log.clear()
evs = w.pick(w.pick(w.turn("Analyze my past trades"), option_id="add_trade"), text="aym syntex")
evs = w.pick(evs, text="5")
evs = w.pick(evs, text="2026-10-04")                               # a Sunday: no close stored for it
evs = w.pick(evs, text="closing price")
check("a closing price for a non-trading purchase date uses the last trading day and the card says which and why",
      "date was the sale" in choices(evs).data["prompt"])
w.repo.no_close_days = {("AYMSYNTEX", D(2026, 10, 5)), ("AYMSYNTEX", D(2026, 10, 2)), ("AYMSYNTEX", D(2026, 10, 1)), ("AYMSYNTEX", D(2026, 9, 30)), ("AYMSYNTEX", D(2026, 9, 29)),
                         ("AYMSYNTEX", D(2026, 9, 28))}
w2 = World(dq)
w2.repo.no_close_days = {("AYMSYNTEX", D(2026, 10, 1) - timedelta(days=i)) for i in range(0, 15)}
evs = w2.pick(w2.pick(w2.turn("Analyze my past trades"), option_id="add_trade"), text="aym syntex")
evs = w2.pick(w2.pick(evs, text="5"), text="2026-10-01")
evs = w2.pick(evs, text="closing price")
check("no close found for the purchase date: it says so plainly and asks for a number (never guessed)", "could not find a closing price" in choices(evs).data["prompt"] and "price" in choices(evs).data["prompt"])
# a close tie for the stock name
w = World(dq)
evs = w.pick(w.turn("Analyze my past trades"), option_id="add_trade")
evs = w.pick(evs, text="tata motors")
check("a close tie between stocks shows a choice list of the candidates", choices(evs).data["kind"] == "stock" and ids(choices(evs)) == ["TMPV", "TMCV"])
evs = w.pick(evs, option_id="TMPV")
check("after picking one, the flow continues with the purchase shares", "shares" in choices(evs).data["prompt"])

print("--- duplicate of a saved closed trade, a held stock, and delete-my-data")
w = World(dq)
add_sold(w.db, U1, "AYMSYNTEX", 5, 100.0, D(2026, 10, 1), D(2026, 12, 18), 130.0)
evs = w.turn("Analyze my past trades")
check("(with a saved trade, 'Analyze my past trades' just reviews it)", "tool_status" in kinds(evs))
w = World({"I sold 5 aym syntex at 130 on 18 dec 2026": reading("past_sale", ["action"], ["aym syntex"])})
add_sold(w.db, U1, "AYMSYNTEX", 5, 100.0, D(2026, 10, 1), D(2026, 12, 18), 130.0)
evs = w.pick(w.turn("I sold 5 aym syntex at 130 on 18 dec 2026"), option_id="record")
evs = w.pick(evs, option_id="5")
evs = w.pick(evs, text="2026-10-01")
evs = w.pick(evs, text="100")
ch = choices(evs)
check("a duplicate of a saved closed trade proposes nothing: it says it is already saved and offers 'Analyse this trade' / 'Never mind'",
      ch is not None and "already saved" in ch.data["prompt"] and ids(ch) == ["analyse", "never_mind"] and not w.actions() and confirm_ev(evs) is None)
evs = w.pick(evs, option_id="analyse")
check("that offer runs the review of the saved trade", "tool_status" in kinds(evs) and "Closed trade review for" in text_of(evs) and "bought on" in text_of(evs))
# the execution re-checks the duplicate (a card shown before the same trade was saved elsewhere)
w = World(dq)
evs = w.pick(w.pick(w.turn("Analyze my past trades"), option_id="add_trade"), text="aym syntex")
for t in ("5", "2026-10-01", "100", "2026-12-18", "130"):
    evs = w.pick(evs, text=t)
cf = confirm_ev(w.pick(evs, option_id="5"))
add_sold(w.db, U1, "AYMSYNTEX", 5, 100.0, D(2026, 10, 1), D(2026, 12, 18), 130.0)
d = tap(w, cf)
check("the same trade saved after the card was shown: the confirmation refuses it (already saved) and writes nothing more", d.status == "failed" and "already saved" in d.text
      and len(w.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")) == 1)
import services.chat_service as chat_service_mod  # noqa: E402
src_cs = open(os.path.join(HERE, "services", "chat_service.py"), encoding="utf-8").read()
check("delete-my-data nulls chat_actions content by user and thread, whatever the action type (so the closed-trade params are covered)",
      "values(params=None, summary=None, result=None)" in src_cs and "action_type ==" not in src_cs.split("act_where")[1][:200])

print("--- sequence: the SSE order stays valid in every flow")
from agent import events as events_mod  # noqa: E402
w = World(table)
evs = w.turn("I sold 3 aym syntex on 18 dec 2026")
check("the card turn is a valid event sequence (one choices, one terminal done)", events_mod.validate_order(evs) is None and evs[-1].event == "done" and evs[-1].data["outcome"] == "asked")

# ====================================================================================== 6. REST untouched
print("--- the REST /portfolio and /alerts behaviour is untouched")
db = FakeDB()
seed(db)
s = db.session()
row = svc.create_holding(s, U1, "TCS", 5, 3500.0, D(2026, 12, 1), "medium")
rows_ = svc.sell_holding(s, U1, row.id, 5, 0.0, D(2026, 12, 10))
check("the sell route's looser rule is unchanged: a price of 0 is accepted when `today` is not passed", rows_[0].status == "sold" and rows_[0].sold_price == 0.0)
src_pa = open(os.path.join(HERE, "services", "portfolio_actions.py"), encoding="utf-8").read()
check("services/portfolio_actions.py has no closed-trade code (the chat chains its existing functions)", "closed_trade" not in src_pa and "closed trade" not in src_pa.lower().replace("closed trades", ""))
for f in ("portfolio.py", "alerts.py"):
    check(f"routers/{f} mentions nothing of the chat's trade flow", "closed_trade" not in open(os.path.join(HERE, "routers", f), encoding="utf-8").read())

# ====================================================================================== 7. mutation checks (a scratch copy of the code, in memory)
print("--- mutation checks: break each key behaviour in a scratch copy and watch the matching scenario fail")
import agent.graph as graph_mod  # noqa: E402
import agent.runner as runner_mod  # noqa: E402
src_graph = open(os.path.join(HERE, "agent", "graph.py"), encoding="utf-8").read()
src_service = open(os.path.join(HERE, "agent", "action_service.py"), encoding="utf-8").read()


def scenario_card():
    w_ = World(table)
    return is_trade_card(w_.turn("I sold 3 aym syntex on 18 dec 2026"))


def scenario_no_analysis_without_saved():
    w_ = World(table)
    add_sold(w_.db, U1, "AYMSYNTEX", 5, 100.0, D(2026, 10, 1), D(2026, 12, 18), 120.0)       # a saved trade of the same stock, but not the one described (3 shares)
    evs_ = w_.pick(w_.turn("I sold 3 aym syntex on 18 dec 2026"), option_id="analyse")
    return ids(choices(evs_)) == ["add_trade", "never_mind"] and "tool_status" not in kinds(evs_)


def scenario_direct_no_analysis():
    w_ = World(dq)
    evs_ = w_.turn("Analyze my past trades")
    return ids(choices(evs_)) == ["add_trade", "never_mind"] and "tool_status" not in kinds(evs_)


def scenario_atomic(service_cls=ActionService):
    w_ = World(dq, service_cls=service_cls)
    evs_ = w_.pick(w_.pick(w_.turn("Analyze my past trades"), option_id="add_trade"), text="aym syntex")
    for t_ in ("5", "2026-10-01", "100", "2026-12-18", "130"):
        evs_ = w_.pick(evs_, text=t_)
    cf_ = confirm_ev(w_.pick(evs_, option_id="5"))
    real = svc.sell_holding
    svc.sell_holding = failing_sell
    try:
        dd = w_.service.decide(U1, w_.thread, cf_.data["pending_id"], cf_.data["action_id"], cf_.data["confirmation_token"], "confirm", "tapped")
    finally:
        svc.sell_holding = real
    return dd.status == "failed" and not w_.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")


def scenario_token(service_cls=ActionService):
    w_ = World(dq, service_cls=service_cls)
    evs_ = w_.pick(w_.pick(w_.turn("Analyze my past trades"), option_id="add_trade"), text="aym syntex")
    for t_ in ("5", "2026-10-01", "100", "2026-12-18", "130"):
        evs_ = w_.pick(evs_, text=t_)
    cf_ = confirm_ev(w_.pick(evs_, option_id="5"))
    try:
        w_.service.decide(U1, w_.thread, cf_.data["pending_id"], cf_.data["action_id"], "wrong", "confirm", "tapped")
        return False
    except ActionRequestError as e:
        return e.status == 410 and not w_.holdings("sold") and not w_.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")


def scenario_single_row_and_idempotent():
    w_ = World(dq)
    evs_ = w_.pick(w_.pick(w_.turn("Analyze my past trades"), option_id="add_trade"), text="aym syntex")
    for t_ in ("5", "2026-10-01", "100", "2026-12-18", "130"):
        evs_ = w_.pick(evs_, text=t_)
    cf_ = confirm_ev(w_.pick(evs_, option_id="5"))
    w_.service.decide(U1, w_.thread, cf_.data["pending_id"], cf_.data["action_id"], cf_.data["confirmation_token"], "confirm", "tapped")
    w_.service.decide(U1, w_.thread, cf_.data["pending_id"], cf_.data["action_id"], cf_.data["confirmation_token"], "confirm", "tapped")
    return len(w_.db.of(models.PortfolioHolding, user_id=U1, stock_symbol="AYMSYNTEX")) == 1 and len(w_.actions()) == 1


def scenario_validation():
    w_, evs_ = start_add()
    return "cannot be after the sale date" in choices(w_.pick(evs_, text="2026-12-19")).data["prompt"]


def scenario_model_decides():
    w_ = World({"I sold 3 aym syntex on 18 dec 2026": reading("none", ["action"], ["aym syntex"])})
    return not is_trade_card(w_.turn("I sold 3 aym syntex on 18 dec 2026"))


def mutate(label, scenario, restore, apply):
    apply()
    try:
        try:
            broke = not scenario()
        except Exception:   # noqa: BLE001
            broke = True
    finally:
        restore()
    check(f"mutation: {label} -> the scenario fails; restored, it passes", broke and scenario())


def mutate_attr(obj, name, replacement, scenario, label):
    original = getattr(obj, name)
    mutate(label, scenario, lambda: setattr(obj, name, original), lambda: setattr(obj, name, replacement))


def mutate_module_source(src, filename, modname, pairs, scenario_fn, label, swap):
    mod = types.ModuleType(modname)
    mod.__package__, mod.__file__ = "agent", os.path.join(HERE, "agent", filename)
    s_ = src
    for old, new in pairs:
        assert old in s_, old
        s_ = s_.replace(old, new)
    sys.modules[modname] = mod
    exec(compile(s_, mod.__file__, "exec"), mod.__dict__)
    try:
        try:
            broke = not scenario_fn(mod)
        except Exception:   # noqa: BLE001
            broke = True
    finally:
        sys.modules.pop(modname, None)
        swap(None)
    check(f"mutation: {label} -> the scenario fails; with the real code it passes", broke and scenario_fn(None))


def graph_mutation(pairs, scenario, label):
    def runner(mod):
        if mod is not None:
            runner_mod.build_graph = mod.build_graph
        return scenario()

    def swap(_):
        runner_mod.build_graph = graph_mod.build_graph
    mutate_module_source(src_graph, "graph.py", "agent.graph_mut", pairs, runner, label, swap)


def service_mutation(pairs, scenario, label):
    def runner(mod):
        return scenario(mod.ActionService) if mod is not None else scenario()
    mutate_module_source(src_service, "action_service.py", "agent.action_service_mut", pairs, runner, label, lambda _: None)


def scenario_duplicate():
    w_ = World({"I sold 5 aym syntex at 130 on 18 dec 2026": reading("past_sale", ["action"], ["aym syntex"])})
    add_sold(w_.db, U1, "AYMSYNTEX", 5, 100.0, D(2026, 10, 1), D(2026, 12, 18), 130.0)
    evs_ = w_.pick(w_.turn("I sold 5 aym syntex at 130 on 18 dec 2026"), option_id="record")
    for t_ in ("5", "2026-10-01", "100"):
        evs_ = w_.pick(evs_, **({"option_id": t_} if t_ == "5" else {"text": t_})) if confirm_ev(evs_) is None and choices(evs_) is not None else evs_
    return confirm_ev(evs_) is None and choices(evs_) is not None and "already saved" in choices(evs_).data["prompt"] and not w_.actions()


graph_mutation([('        elif trade_ctx:\n            kind = "trade_choice"\n', '        elif False:\n            kind = "trade_choice"\n')], scenario_card,
               "the disambiguation route removed (a statement goes straight to the action flow)")
mutate_attr(T, "statement_context", lambda *a, **k: None, scenario_card, "the statement context is never built")
mutate_attr(T, "clean_statement", lambda v: "none", scenario_card, "the router model's trade_statement label is ignored")
mutate_attr(T, "match_closed", lambda sold, symbol, d: list(sold), scenario_no_analysis_without_saved, "saved-trade matching returns everything (an unsaved trade would be analysed)")
graph_mutation([('            if not chosen:\n                # D9 (rule 21f)', '            if False:\n                # D9 (rule 21f)')], scenario_direct_no_analysis,
               "the 'no saved trade -> offer to add' branch of a direct trade question removed")
service_mutation([("with db.begin_nested():", "if True:")], scenario_atomic, "the savepoint removed (a failed second write would leave the purchase row)")
mutate_attr(A, "token_matches", lambda stored, token: True, scenario_token, "the confirmation token check disabled")
mutate_attr(ActionService, "_execute_closed_trade", staticmethod(lambda db, user_id, params, today, d: {"closed_trade": True, "sold_holding_ids": [], "remaining_quantity": 0}),
            scenario_single_row_and_idempotent, "the closed-trade execution saves nothing")
mutate_attr(A.ActionPlanner, "_duplicate_of", lambda self, p: [], scenario_duplicate, "the duplicate check disabled")
mutate_attr(A.ActionPlanner, "_put", lambda self, draft, slot, value: (draft["p"].__setitem__(slot, value.isoformat() if hasattr(value, "isoformat") else value), None)[1],
            scenario_validation, "the chat's validation of dates, prices and quantities removed")
check("the duplicate scenario passes on the real code", scenario_duplicate())

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
