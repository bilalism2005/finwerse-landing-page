"""Checks for the sector fix: scripts/sync_sectors.sector_from and Portfolio Health's sector mix.

    cd apps/api && python verify_sectors.py

No network, no database: Health runs against a tiny fake session with fake holdings.
"""
import sys
from types import SimpleNamespace

import models
from routers.health import compute_portfolio_health
from scripts.sync_sectors import sector_from

failures = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures.append(name)


def payload(sec):
    return {"equityResponse": [{"secInfo": {"sector": sec, "macro": "Industrials"}}]}


# ---- sector_from
check("reads the sector level", sector_from(payload("Capital Goods")) == "Capital Goods")
check("trims and squashes spaces", sector_from(payload("  Financial   Services ")) == "Financial Services")
check("old capitals name folded", sector_from(payload("HEALTHCARE SERVICES")) == "Healthcare" and sector_from(payload("SERVICES")) == "Services")
check("dash means none", sector_from(payload("-")) is None)
check("blank means none", sector_from(payload("   ")) is None)
check("missing secInfo means none", sector_from({"equityResponse": [{}]}) is None)
check("empty list means none", sector_from({"equityResponse": []}) is None)
check("not a dict means none", sector_from(None) is None)
check("non-string means none", sector_from(payload(5)) is None)


# ---- Health with a fake session
class FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *a, **k):
        return self

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None


class FakeDB:
    def __init__(self, holdings, scores):
        self.holdings, self.scores, self.calls = holdings, scores, 0

    def query(self, model):
        if model is models.PortfolioHolding:
            return FakeQuery(self.holdings)
        # Score lookups happen in holding order.
        sym = self.holdings[self.calls].stock_symbol
        self.calls += 1
        s = self.scores.get(sym)
        return FakeQuery([s] if s else [])


def score(sector):
    d = {f"{k}_score_{t}": 10 for k in ("overall", "technical", "safety") for t in ("short", "medium", "long")}
    d.update({f"sentiment_score_{t}": "Not Available" for t in ("short", "medium", "long")})
    return SimpleNamespace(sector=sector, **d)


def holding(sym, qty, price):
    return SimpleNamespace(stock_symbol=sym, quantity=qty, avg_price=price)


# 60% HAL (Capital Goods), 20% TCS (IT), 20% XYZ (no sector)
db = FakeDB([holding("HAL", 6, 100), holding("TCS", 2, 100), holding("XYZ", 2, 100)],
            {"HAL": score("Capital Goods"), "TCS": score("Information Technology"), "XYZ": score(None)})
r = compute_portfolio_health(db, "user", "short")
names = [s.sector for s in r.sectors]
check("no 'Unknown' sector is shown", "Unknown" not in names and None not in names)
check("known sectors only", names == ["Capital Goods", "Information Technology"])
check("weights are over known money (75/25)", abs(r.sectors[0].weight - 0.75) < 1e-9 and abs(r.sectors[1].weight - 0.25) < 1e-9)
check("no-sector share reported (20%)", abs(r.no_sector_weight - 0.2) < 1e-9)
check("sentence says what was left out", "20% of your money is in stocks with no sector on record" in r.sector_summary_sentence)
check("largest sector named", "75% in Capital Goods" in r.sector_summary_sentence)
check("holding with no sector has sector None", [h.sector for h in r.holdings if h.stock_symbol == "XYZ"] == [None])

# No sector anywhere
db = FakeDB([holding("XYZ", 2, 100)], {"XYZ": score(None)})
r = compute_portfolio_health(db, "user", "short")
check("no sector at all: empty list", r.sectors == [])
check("no sector at all: score 0", r.diversification_score == 0)
check("no sector at all: plain sentence", r.sector_summary_sentence == "No sector is on record for your holdings yet.")
check("no sector at all: share 100%", abs(r.no_sector_weight - 1.0) < 1e-9)

# All known: nothing left out, sentence unchanged in shape
db = FakeDB([holding("HAL", 1, 100), holding("TCS", 1, 100)],
            {"HAL": score("Capital Goods"), "TCS": score("Information Technology")})
r = compute_portfolio_health(db, "user", "short")
check("all known: share 0", r.no_sector_weight == 0)
check("all known: no left-out line", "left out" not in r.sector_summary_sentence)

print(f"\n{len(failures)} failed" if failures else "\nALL PASS")
sys.exit(1 if failures else 0)
