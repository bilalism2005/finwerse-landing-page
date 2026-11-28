"""Offline probe for the Stock Search API/data side (spec/capabilities/stock-search.md).

No network, no DB writes. Uses in-memory fakes for the NSE downloads and the DB
store, FastAPI's TestClient with a fake session for the index endpoint, and a
recording SQLAlchemy Query (compiled against the PostgreSQL dialect, not SQLite)
for the search endpoint.

    cd apps/api && venv/Scripts/python verify_stock_search_api.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from scripts import sync_company_names as sc

PASSED = 0

# The real floor must stay high enough that a truncated symbolchange.csv (real
# file ~1,100 rows) aborts instead of silently stripping aliases; the fixtures
# below are small, so they run with the floor lowered.
REAL_MIN_SYMBOLCHANGE_ROWS = sc.MIN_SYMBOLCHANGE_ROWS
sc.MIN_SYMBOLCHANGE_ROWS = 100


def check(cond, label):
    global PASSED
    if not cond:
        print(f"FAIL: {label}")
        sys.exit(1)
    PASSED += 1
    print(f"ok   {label}")


def aborts(fn, label):
    try:
        fn()
    except sc.NameSyncAbort:
        check(True, label)
        return
    check(False, label + " (no abort raised)")


# ------------------------------------------------------------------ fixtures
def equity_csv(n_filler=1600, header=None):
    header = header or "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE"
    rows = [header]
    for i in range(n_filler):
        rows.append(f"FILL{i},Filler {i}  Limited,EQ,01-JAN-2000,1,1,INE{i:09d},1")
    rows += [
        "ETERNAL,ETERNAL LIMITED,EQ,23-JUL-2021,1,1,INE758T01015,1",
        "RELIANCE,Reliance   Industries Limited,EQ,01-JAN-1995,10,1,INE002A01018,10",
        "LTM,LTM Limited,EQ,21-JUL-2016,1,1,INE214T01019,1",
        "TMPV,Tata Motors Passenger Vehicles Limited,EQ,22-JUL-1998,2,1,INE155A01022,2",
        "TMCV,Tata Motors Limited,EQ,12-NOV-2025,2,1,INE1TAE01010,2",
        "REUSED,Reused Ticker Co Limited,EQ,01-JAN-2024,1,1,INE000000001,1",
    ]
    return "\n".join(rows) + "\n"


def change_csv(extra=None, n_filler=150, header="NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE"):
    rows = [header]
    for i in range(n_filler):
        rows.append(f" NIPPON INDIA MF - Plan {i},RDX{i}, NDX{i},30-OCT-2019")  # fund noise, leading spaces
    rows += extra or [
        "ETERNAL LIMITED,ZOMATO,ETERNAL,10-MAR-2025",
        "Zomato Limited, ZOMATO ,ETERNAL,10-MAR-2025",
        "LTIMindtree Limited,LTI,LTIM,05-DEC-2022",
        "LTIMindtree Limited, LTIM ,LTM,01-JAN-2026",       # chain LTI -> LTIM -> LTM
        "Chain A Co,AAA,BBB,01-JAN-2020",
        "Chain B Co,BBB,CCC,01-JAN-2021",                    # AAA -> BBB -> CCC (CCC not in DB)
        "Tata Motors Limited,TELCO,TATAMOTORS,26-DEC-2003",
        "Tata Motors Passenger Vehicles Limited,TATAMOTORS,TMPV,24-OCT-2025",
        "Reuse Old Co,REUSED,NEWR,01-JAN-2010",              # REUSED is currently listed -> no alias
        "Cycle One,CYA,CYB,01-JAN-2010",
        "Cycle Two,CYB,CYA,01-JAN-2011",                     # cycle dropped
        "Ambig,AMB,ETERNAL,01-JAN-2010",
        "Ambig,AMB,RELIANCE,01-JAN-2010",                    # ambiguous dropped
    ]
    return "\n".join(rows) + "\n"


CURATED = {"version": 1, "aliases": {
    "zomato": "ETERNAL", "blinkit": "ETERNAL", "ril": "RELIANCE",
    "tata motors": ["TMPV", "TMCV"], "ghost": "NOSUCHSYM"}}

DB_SYMBOLS = ["ETERNAL", "RELIANCE", "LTM", "TMPV", "TMCV", "REUSED", "ZZUNMATCHED"] + [f"FILL{i}" for i in range(60)]


def write_json(obj, raw=None):
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    f.write(raw if raw is not None else json.dumps(obj))
    f.close()
    return f.name


class FakeStore:
    def __init__(self, symbols=DB_SYMBOLS):
        self.rows = {s: (None, None) for s in symbols}
        self.writes = []

    def read(self):
        return dict(self.rows)

    def write(self, rows):
        self.writes.append(rows)
        for sym, v in rows.items():
            name, _ = self.rows[sym]
            self.rows[sym] = (v["company_name"] if v["set_name"] else name, v["aliases"])

    def close(self):
        pass


def run_main(equity=None, change=None, curated_path=None, store=None, argv=(), fail_url=None):
    equity = equity if equity is not None else equity_csv()
    change = change if change is not None else change_csv()

    def fake_download(url):
        if fail_url and fail_url in url:
            raise sc.NameSyncAbort("simulated download failure")
        return equity if "EQUITY_L" in url else change

    store = store or FakeStore()
    created = []

    def factory():
        created.append(1)
        return store

    cp = curated_path or write_json(CURATED)
    code = sc.main(list(argv), download=fake_download, store_factory=factory, curated_path=cp)
    return code, store, bool(created)


# ------------------------------------------------------------------ parsing
eq = sc.parse_equity_l(equity_csv())
check(eq["RELIANCE"] == "Reliance Industries Limited", "EQUITY_L: whitespace collapsed in names")
check(len(eq) >= 1600 and "ETERNAL" in eq, "EQUITY_L: parses with leading-space headers (' SERIES')")
check(sc.parse_equity_l(equity_csv(header="symbol,name of company"))["ETERNAL"] == "ETERNAL LIMITED",
      "EQUITY_L: headers matched case-insensitively")
ch = sc.parse_symbolchange(change_csv())
check(("ETERNAL LIMITED", "ZOMATO", "ETERNAL") in ch and ("Zomato Limited", "ZOMATO", "ETERNAL") in ch,
      "symbolchange: leading spaces trimmed, symbols upper-cased")

# ------------------------------------------------------- chain resolution
terms, stats, _ = sc.resolve_chains(ch, set(eq))
check(terms["LTI"] == "LTM" and terms["LTIM"] == "LTM", "chain A->B->C: both A and B resolve to C (LTI,LTIM -> LTM)")
check(terms["AAA"] == "CCC" and terms["BBB"] == "CCC", "chain AAA->BBB->CCC resolves both")
check(terms["TELCO"] == "TMPV" and terms["TATAMOTORS"] == "TMPV", "chain TELCO->TATAMOTORS->TMPV")
check("REUSED" not in terms and stats["currently_listed"] == 1, "currently-listed old symbol dropped and counted")
check("CYA" not in terms and "CYB" not in terms and stats["cycles_or_overlong"] == 2, "cycle dropped and counted")
check("AMB" not in terms and stats["ambiguous"] == 1, "ambiguous old symbol dropped and counted")
deep = [("n", f"S{i}", f"S{i+1}") for i in range(15)]
check(sc.resolve_chains(deep, set())[1]["cycles_or_overlong"] >= 1, "overlong chain (>10) dropped")

# ------------------------------------------------------------------ derive
plan = sc.derive(DB_SYMBOLS, eq, ch, sc.load_curated(write_json(CURATED)))
u = plan["updates"]
check(u["ETERNAL"]["company_name"] == "ETERNAL LIMITED", "ETERNAL company_name from EQUITY_L")
check("zomato" in u["ETERNAL"]["aliases"] and "blinkit" in u["ETERNAL"]["aliases"], "ETERNAL aliases include zomato (+ curated blinkit)")
check(len([a for a in u["ETERNAL"]["aliases"] if a.casefold() == "zomato"]) == 1, "zomato de-duplicated (curated + symbolchange)")
check("Zomato Limited" in u["ETERNAL"]["aliases"], "former company name added as alias")
check("ETERNAL LIMITED" not in u["ETERNAL"]["aliases"], "alias equal to current company name dropped")
check(set(u["LTM"]["aliases"]) >= {"lti", "ltim", "LTIMindtree Limited"}, "LTM gets chained old tickers and former name")
check("tata motors" in u["TMPV"]["aliases"] and "tata motors" in u["TMCV"]["aliases"], "'tata motors' alias on BOTH TMPV and TMCV")
check(u["TMPV"]["aliases"] == sorted(u["TMPV"]["aliases"], key=str.casefold), "aliases sorted (stable ETag)")
check(u["REUSED"]["aliases"] == [], "currently-listed REUSED got no alias")
check("ZZUNMATCHED" not in u and plan["unmatched"].count("ZZUNMATCHED") == 1, "unmatched symbol left out of updates and listed")
check(plan["stats"]["curated_targets_missing"] == 1, "missing curated target counted (warn + skip, not abort)")
check(not any("rdx" in a.lower() or "nippon" in a.lower() for v in u.values() for a in v["aliases"]),
      "mutual-fund noise rows produce no alias")
check(set(u) <= set(DB_SYMBOLS), "never plans an insert (only existing DB rows)")
many = sc.finalize_aliases([f"alias{i:02d}" for i in range(30)], "X", "X LTD")
check(len(many) == sc.MAX_ALIASES, "alias cap enforced")
check(sc.finalize_aliases(["L&T", "lt", "Lt"], "LT", None) == [], "aliases normalizing to the symbol dropped")
check(sc.decode_aliases(sc.encode_aliases(["zomato", "Ünï & co"])) == ["zomato", "Ünï & co"],
      "alias JSON round-trip (unicode)")
check(sc.encode_aliases([]) is None and sc.decode_aliases(None) == [] and sc.decode_aliases("{bad") == [],
      "empty -> NULL; malformed -> []")
check(sc.normalize("L&T") == "lt" and sc.normalize("Larsen & Toubro") == "larsen and toubro",
      "normalize mirrors spec rule 12")

# ------------------------------------------------------ main(): success path
code, store, _ = run_main()
check(code == 0 and len(store.writes) == 1, "successful run exits 0 and writes once")
check(store.rows["ETERNAL"][0] == "ETERNAL LIMITED" and "zomato" in json.loads(store.rows["ETERNAL"][1]),
      "ETERNAL -> 'ETERNAL LIMITED' with zomato alias after run")
check(store.rows["ZZUNMATCHED"] == (None, None), "unmatched row untouched")
check(set(store.writes[0]) <= set(DB_SYMBOLS), "writes only existing rows")
snapshot = dict(store.rows)
code2, _, _ = run_main(store=store)
check(code2 == 0 and len(store.writes) == 1 and store.rows == snapshot, "second run changes nothing (idempotent, no write)")
check(all(set(v) == {"company_name", "aliases", "set_name"} for v in store.writes[0].values()),
      "write payload carries only company_name/aliases")

code, store, _ = run_main(argv=["--dry-run"])
check(code == 0 and store.writes == [], "--dry-run: exit 0, zero writes")


# --------------------------------------------------- fail-closed paths
def closed(label, **kw):
    code, store, opened = run_main(**kw)
    check(code == 1 and store.writes == [], f"fail-closed: {label} -> exit 1, zero writes")
    return opened


check(not closed("EQUITY_L download raises", fail_url="EQUITY_L"), "  (no DB opened on download failure)")
closed("symbolchange download raises", fail_url="symbolchange")
closed("EQUITY_L missing NAME OF COMPANY header", equity=equity_csv(header="SYMBOL,SERIES"))
closed("EQUITY_L missing SYMBOL header", equity=equity_csv(header="TICKER,NAME OF COMPANY"))
closed("EQUITY_L too few rows", equity=equity_csv(n_filler=100))
closed("symbolchange missing header", change=change_csv(header="NAME OF THE COMPANY,OLD,NEW"))
closed("symbolchange too few rows", change=change_csv(n_filler=5, extra=["X,AAA,BBB,1"]))
closed("curated JSON malformed", curated_path=write_json(None, raw="{not json"))
closed("curated JSON unknown version", curated_path=write_json({"version": 2, "aliases": {}}))
closed("curated JSON missing file", curated_path=os.path.join(tempfile.gettempdir(), "nope_aliases.json"))
closed("curated JSON bad entry", curated_path=write_json({"version": 1, "aliases": {"x": 5}}))
closed("match rate < 80%", store=FakeStore(symbols=["NOPE%d" % i for i in range(50)] + ["ETERNAL"]))


class Resp:
    def __init__(self, code, body=b""):
        self.status_code, self.content = code, body


class Client:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        return self.resp


aborts(lambda: sc.download_csv("u", client=Client(Resp(403))), "download_csv: non-200 aborts")
aborts(lambda: sc.download_csv("u", client=Client(exc=RuntimeError("boom"))), "download_csv: network error aborts")
c = Client(Resp(200, "﻿SYMBOL\n".encode("utf-8")))
check(sc.download_csv("u", client=c).startswith("SYMBOL"), "download_csv: utf-8-sig BOM stripped")
h = c.calls[0][1]
check("Mozilla" in h["headers"]["User-Agent"] and h["headers"]["Referer"] == "https://www.nseindia.com"
      and h["timeout"] == 30.0 and h["follow_redirects"] is True, "download_csv: browser UA + Referer + 30s + redirects")


class BoomStore(FakeStore):
    def write(self, rows):
        raise RuntimeError("db down")


code, _, _ = run_main(store=BoomStore())
check(code == 1, "DB write error -> exit 1")

# --------------------------------------------- /stocks/search-index endpoint
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routers import stocks
import models
from database import get_db

ROWS = [("TMPV", "Tata Motors Passenger Vehicles Limited", '["tata motors"]', 2), ("TMCV", "Tata Motors Limited", '["tata motors"]', 2), ("ETERNAL", "ETERNAL LIMITED", '["blinkit","zomato"]', 1),
        ("NONAME", None, None, 3), ("BADJSON", "Bad Co", "{oops", 3)]


class FakeSession:
    def __init__(self):
        self.queried = []

    def query(self, *cols):
        self.queried.append(cols)
        return self

    def all(self):
        return list(ROWS)


fake = FakeSession()
app = FastAPI()
app.include_router(stocks.router)
app.dependency_overrides[get_db] = lambda: fake
client = TestClient(app)

r = client.get("/stocks/search-index")
body = r.json()
check(r.status_code == 200 and body["schema"] == 1, "search-index 200 with schema 1")
syms = [i[0] for i in body["items"]]
check(syms == sorted(syms), "search-index rows sorted by symbol")
by = {i[0]: i for i in body["items"]}
check(by["NONAME"] == ["NONAME", None, [], 3, 0], "NULL company_name -> null, NULL aliases -> [], priority 0")
check(by["BADJSON"][2] == [], "malformed aliases treated as empty")
check(by["ETERNAL"] == ["ETERNAL", "ETERNAL LIMITED", ["blinkit", "zomato"], 1, 0],
      "tuple [symbol, name, aliases, tier, priority]")
check(by["TMPV"][4] == 1, "TMPV priority 1 emitted from stock_aliases.json")
check(all(len(i) == 5 for i in body["items"]), "every tuple has 5 elements")
check(by["TMCV"][4] == 0, "TMCV priority 0 (from curated config)")
check(all(getattr(c, "class_", None) is models.SymbolMapping for cols in fake.queried for c in cols),
      "search-index selects only symbol_mapping columns (no stock_scores read)")
etag = r.headers["etag"]
check(etag.startswith('"') and etag.endswith('"') and len(etag) == 42, "ETag is a quoted SHA-1")
check(r.headers["cache-control"] == "public, max-age=3600, stale-while-revalidate=86400", "Cache-Control header")
r2 = client.get("/stocks/search-index", headers={"If-None-Match": etag})
check(r2.status_code == 304 and r2.content == b"" and r2.headers["etag"] == etag, "If-None-Match current ETag -> 304 empty body")
r3 = client.get("/stocks/search-index", headers={"If-None-Match": '"stale"'})
check(r3.status_code == 200 and r3.content == r.content, "stale ETag -> full 200")
check(client.get("/stocks/search-index", headers={"If-None-Match": "W/" + etag}).status_code == 304,
      "weak validator form accepted")
check(stocks.search_index_etag(stocks.build_search_index_body(ROWS, stocks._curated_priorities())) == etag, "ETag deterministic for same data")
check(stocks.build_search_index_body(list(reversed(ROWS))) == stocks.build_search_index_body(ROWS),
      "body independent of DB row order")
routes = [rt.path for rt in app.routes]
check(routes.index("/stocks/search-index") < routes.index("/stocks/{symbol}/score"),
      "search-index registered before /{symbol}/score")

# priority parsing / 4-tuple tolerance contract
from services import stock_aliases as sa
al, pr = sa.parse_curated({"version": 1, "aliases": {"x y": [{"symbol": "aa", "priority": 2}, "BB"], "z": "CC"}})
check(al == {"x y": ["AA", "BB"], "z": ["CC"]} and pr == {"AA": 2, "BB": 0, "CC": 0},
      "curated parse: object/string items, default priority 0, per-symbol max")
for bad in ({"version": 1, "aliases": {"x": [{"symbol": "A", "priority": "1"}]}}, {"version": 1, "aliases": {"x": 5}}):
    try:
        sa.parse_curated(bad)
        check(False, "bad curated entry rejected")
    except ValueError:
        check(True, "bad curated entry rejected")
live_al, live_pr = sa.load_curated_file()
check(live_pr.get("TMPV") == 1 and live_pr.get("TMCV") == 0 and live_al["tata motors"] == ["TMPV", "TMCV"],
      "live stock_aliases.json: tata motors -> TMPV(1) before TMCV(0)")
# the sync script still accepts the new entry format
check(sc.load_curated()["tata motors"] == ["TMPV", "TMCV"], "sync script reads object-form entries")
b4 = json.loads(stocks.build_search_index_body(ROWS))
check(all(i[4] == 0 for i in b4["items"]), "no priorities map -> all priority 0 (4-tuple semantic)")

# --------------------------------------------------- /stocks/search endpoint
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, Query

captured = {}


class RecQuery(Query):
    def all(self):
        captured["sql"] = str(self.statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        return [("ETERNAL", 55.5, "ETERNAL LIMITED"), ("OTHER", None, None)]


recdb = Session(query_cls=RecQuery)
out = stocks.search_stocks(q="zomato", timeframe="medium", db=recdb)
sql = captured["sql"]
check(out == [{"symbol": "ETERNAL", "overall_score": 55.5, "company_name": "ETERNAL LIMITED"},
              {"symbol": "OTHER", "overall_score": None, "company_name": None}],
      "search response keeps symbol/overall_score and adds company_name")
check("LEFT OUTER JOIN symbol_mapping" in sql, "search left-joins symbol_mapping")
check("symbol_mapping.company_name ILIKE" in sql and "symbol_mapping.aliases ILIKE" in sql
      and "stock_scores.stock_symbol ILIKE" in sql, "search ILIKEs symbol, company_name and aliases")
check("overall_score_medium DESC NULLS LAST" in sql and "LIMIT 10" in sql,
      "search orders by timeframe score desc nulls last, limit 10")
stocks.search_stocks(q="100%_x", timeframe="short", db=recdb)
check("\\%" in captured["sql"] and "\\_" in captured["sql"], "LIKE wildcards in q are escaped")
r = client.get("/stocks/search", params={"q": "a", "timeframe": "short"})
check(r.status_code == 422, "search keeps the 2-char minimum")

# --- real symbolchange floor guards against a truncated download
check(REAL_MIN_SYMBOLCHANGE_ROWS >= 500, "real MIN_SYMBOLCHANGE_ROWS floor is >= 500 (truncated file must abort)")

print(f"\nALL {PASSED} CHECKS PASSED")

