"""Checks of the 'has it changed?' middleware (services/etag.py). No database: a tiny app with the same middleware.

    cd apps/api && venv/Scripts/python.exe verify_etag.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi import FastAPI, Header  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from services.etag import ETagMiddleware, matches  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


app = FastAPI()
app.add_middleware(ETagMiddleware)
state = {"top": [{"symbol": "HAL", "score": 70}]}


@app.get("/stocks/top")
def top():
    return state["top"]


@app.get("/alerts")
def alerts(authorization: str = Header(default="")):
    return [{"owner": authorization}]          # a per-user answer


@app.get("/chat/stream")
def stream():
    return StreamingResponse(iter([b"data: a\n\n", b"data: b\n\n"]), media_type="text/event-stream")


@app.get("/other")
def other():
    return {"x": 1}


c = TestClient(app)
r1 = c.get("/stocks/top")
tag = r1.headers.get("etag")
check("a listed read gets a fingerprint and is marked private", r1.status_code == 200 and bool(tag) and r1.headers.get("cache-control") == "private, no-cache")
r2 = c.get("/stocks/top", headers={"If-None-Match": tag})
check("the same answer again is an empty 304", r2.status_code == 304 and r2.content == b"")
state["top"] = [{"symbol": "HAL", "score": 71}]
r3 = c.get("/stocks/top", headers={"If-None-Match": tag})
check("a changed answer comes back in full with a new fingerprint", r3.status_code == 200 and r3.json()[0]["score"] == 71 and r3.headers["etag"] != tag)
a = c.get("/alerts", headers={"Authorization": "Bearer A"})
b = c.get("/alerts", headers={"Authorization": "Bearer B", "If-None-Match": a.headers["etag"]})
check("user B never gets a 304 for user A's fingerprint", b.status_code == 200 and b.json()[0]["owner"] == "Bearer B")
s = c.get("/chat/stream")
check("the chat stream is untouched (no fingerprint, body intact)", "etag" not in s.headers and s.text.count("data:") == 2)
o = c.get("/other")
check("paths not listed are untouched", "etag" not in o.headers)
check("weak and strong forms match", matches('"abc"', 'W/"abc"') and matches('W/"abc"', 'W/"abc"') and not matches('"x"', 'W/"abc"'))

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CHECKS PASSED")
