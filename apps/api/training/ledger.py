"""The trial ledger (rule 15): every attempt is written BEFORE its result is read, so the number of tries is known and
the luck penalty can be applied. Append-only JSON lines. The database tables `model_trials` / `model_registry`
(spec/data.md) replace this file once their DDL is applied; until then the file is the record."""
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from . import config

DEFAULT_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "research", "training-ledger.jsonl")


def spec_hash(spec: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:16]


class Ledger:
    def __init__(self, path: Optional[str] = None):
        self.path = os.path.abspath(path or DEFAULT_PATH)

    def _append(self, row: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")

    def rows(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def start(self, spec: Dict[str, Any]) -> str:
        """Record the attempt. Returns its id. Must be called before the result is computed or read."""
        h = spec_hash(spec)
        trial_id = f"{h}-{len(self.rows()) + 1}"
        self._append({"event": "start", "trial_id": trial_id, "spec_hash": h, "spec": spec,
                      "programme": config.PROGRAMME_VERSION, "at": datetime.now(timezone.utc).isoformat()})
        return trial_id

    def result(self, trial_id: str, result: Dict[str, Any]) -> None:
        started = {r["trial_id"] for r in self.rows() if r["event"] == "start"}
        if trial_id not in started:
            raise RuntimeError("a result can only be recorded for an attempt that was started first")
        self._append({"event": "result", "trial_id": trial_id, "result": result, "at": datetime.now(timezone.utc).isoformat()})

    def tries(self, exclude_checks: bool = True) -> int:
        """Distinct specifications tried (retrains of an unchanged spec are not counted; check runs are not tries)."""
        specs = {r["spec_hash"] for r in self.rows() if r["event"] == "start" and not (exclude_checks and r["spec"].get("check"))}
        return len(specs)
