"""Checks for the 2026-12-25 hardening (owner): /analyzer/custom-impulse needs a signed-in user and is limited, and the API
gzips its answers except the live-streamed chat routes. Offline (no database, no network).

    cd apps/api && venv/Scripts/python.exe verify_api_hardening.py
"""
import gzip
import os
import sys
import types
import warnings

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import JSONResponse, StreamingResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


import auth  # noqa: E402
from database import get_db  # noqa: E402
from routers import analyzer  # noqa: E402
from services.compression import SelectiveGZipMiddleware  # noqa: E402

# ------------------------------------------------------------------ /analyzer/custom-impulse
app = FastAPI()
app.include_router(analyzer.router)
app.dependency_overrides[get_db] = lambda: None          # an empty trade list never touches the database
c = TestClient(app)
r = c.post("/analyzer/custom-impulse", json={"trades": []})
check("no login: /analyzer/custom-impulse is refused (401/403)", r.status_code in (401, 403))
app.dependency_overrides[auth.get_current_user] = lambda: "user-a"
r = c.post("/analyzer/custom-impulse", json={"trades": []})
check("signed in: it answers (an empty list gives a zero total)", r.status_code == 200 and r.json()["total_cost"] == 0)
one = {"stock_symbol": "TCS", "buy_price": 1, "buy_date": "2026-01-01", "sell_price": 1, "sell_date": "2026-02-01", "quantity": 1}
r = c.post("/analyzer/custom-impulse", json={"trades": [one] * (analyzer.CUSTOM_MAX_TRADES + 1)})
check(f"more than {analyzer.CUSTOM_MAX_TRADES} trades in one call is refused (422)", r.status_code == 422)
analyzer._custom_calls.clear()
codes = [c.post("/analyzer/custom-impulse", json={"trades": []}).status_code for _ in range(analyzer.CUSTOM_CALLS_PER_WINDOW + 1)]
check(f"the call after {analyzer.CUSTOM_CALLS_PER_WINDOW} in {analyzer.CUSTOM_WINDOW_SECONDS // 60} minutes is refused (429), the ones before answer",
      codes[:-1] == [200] * analyzer.CUSTOM_CALLS_PER_WINDOW and codes[-1] == 429)
app.dependency_overrides[auth.get_current_user] = lambda: "user-b"
check("the limit is per user: another user still gets an answer", c.post("/analyzer/custom-impulse", json={"trades": []}).status_code == 200)
now = 1_000_000.0
analyzer._custom_calls.clear()
for _ in range(analyzer.CUSTOM_CALLS_PER_WINDOW):
    analyzer.custom_rate_ok("u", now)
check("after the window the user can call again", not analyzer.custom_rate_ok("u", now + 1) and analyzer.custom_rate_ok("u", now + analyzer.CUSTOM_WINDOW_SECONDS + 1))

# ------------------------------------------------------------------ gzip
g = FastAPI()
g.add_middleware(SelectiveGZipMiddleware, minimum_size=1000)
BIG = {"rows": ["x" * 50] * 100}


@g.get("/stocks/big")
def big():
    return JSONResponse(BIG)


@g.get("/stocks/small")
def small():
    return JSONResponse({"a": 1})


@g.get("/chat/stream")
def stream():
    def gen():
        for i in range(50):
            yield f"data: {'y' * 60} {i}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


gc = TestClient(g)
r = gc.get("/stocks/big", headers={"Accept-Encoding": "gzip"})
check("a large answer is gzipped when the app asks for it, and reads back the same", r.headers.get("content-encoding") == "gzip" and r.json() == BIG)
raw = gc.get("/stocks/big", headers={"Accept-Encoding": "identity"})
check("without gzip in the request the answer is plain", raw.headers.get("content-encoding") is None and raw.json() == BIG)
check("a small answer is not compressed", gc.get("/stocks/small", headers={"Accept-Encoding": "gzip"}).headers.get("content-encoding") is None)
s = gc.get("/chat/stream", headers={"Accept-Encoding": "gzip"})
check("the live chat stream is never compressed (it would be held back)", s.headers.get("content-encoding") is None and s.text.count("data:") == 50)

# the real app has it, as the outer layer (added after the ETag middleware)
import main  # noqa: E402
names = [m.cls.__name__ for m in main.app.user_middleware]
check("the real app uses the selective gzip as its outer layer, outside the ETag check",
      names[:2] == ["SelectiveGZipMiddleware", "ETagMiddleware"])

print()
print("ALL CHECKS PASSED" if not failures else f"{len(failures)} FAILED:\n  - " + "\n  - ".join(failures))
sys.exit(1 if failures else 0)
