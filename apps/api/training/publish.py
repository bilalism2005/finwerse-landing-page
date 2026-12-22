"""Publish the chosen frozen models for the daily `probability_scores` stage (spec rule 62).

  pin     writes apps/api/config/probability_models.json: which model serves each timeframe, its SHA-256 and the
          display switches. Committed to the repo; the stage refuses any stored model whose bytes do not match.
  upload  inserts the model files and their line tables (past outcome rates by score fifth, from the out-of-sample
          display study) into `model_artifacts`. Needs database access (the API's venv).

    python -m training.publish pin
    venv/Scripts/python.exe -m training.publish upload"""
import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

HERE = os.path.dirname(os.path.abspath(__file__))
ARTIFACTS = os.path.join(HERE, "artifacts")
PINNED = os.path.join(HERE, "..", "config", "probability_models.json")
DISPLAY = os.path.join(HERE, "..", "..", "..", "research", "probability-p3", "display.json")
DIRECTION = os.path.join(HERE, "..", "..", "..", "research", "probability-p3", "direction.json")
VERSION = "p3-4"     # p3-4 (owner 2026-12-23, rule 71): adds the biggest-move-made-60-in-100 models
MOVE = {"short": {"mup": "e3ae229ced522874", "mdn": "1cb29ab8bf54ce23"}, "medium": {"mup": "22d04f89cef0ef1e", "mdn": "6b5e1b04d7027f89"},
        "long": {"mup": "6c34042a36783345", "mdn": "d2246aed6d606432"}}
MOVE_FILE = os.path.join(HERE, "..", "..", "..", "research", "probability-p3", "moves.json")     # p3-3 (owner 2026-12-22, rule 70): adds the "rose / fell X% at some point" models
TOUCH = {"short": {"tup": "16815be8cc0302ae", "tdn": "caa42e088acc9b58"}, "medium": {"tup": "2c16348ae7943662", "tdn": "0b0b9ea4413d9a08"},
         "long": {"tup": "67c14e790feca72d", "tdn": "f43bb1e997b73936"}}
TOUCH_FILE = os.path.join(HERE, "..", "..", "..", "research", "probability-p3", "touch.json")     # p3-2 (owner 2026-12-22, rule 69): adds the direct went-up and went-down models per timeframe
# The direct models (training/freeze.py --label rise|fall), filled in from the freeze output.
DIRECT = {"short": {"rise": "980a2290dc8a09f0", "fall": "027e81188b161314"}, "medium": {"rise": "121fc26f6576a83f", "fall": "dd0f74b6cd8f0f06"},
          "long": {"rise": "29b566177637d109", "fall": "7f9a899c556e4db3"}}
CHOSEN = {   # owner 2026-12-22, spec rule 62
    "short": {"horizon_days": 10, "main": "28b02e345bfd9b1d", "beat": "13d7e5edd5d1a69b", "show_went_up": True, "show_beat_nifty_number": True},
    "medium": {"horizon_days": 30, "main": "519e1c07183adb55", "beat": "bf99aa36b9c00d1a", "show_went_up": True, "show_beat_nifty_number": True},
    "long": {"horizon_days": 126, "main": "c18ac3e24fad1b26", "beat": "a2f4aeba990b7d18", "show_went_up": False, "show_beat_nifty_number": False},
}


def sha(model_id: str) -> str:
    with open(os.path.join(ARTIFACTS, f"{model_id}.pkl"), "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def line_tables(horizon: int) -> dict:
    with open(DISPLAY, encoding="utf-8") as fh:
        d = json.load(fh)[str(horizon)]
    main = {"beats_most_by_fifth": d["beats_most_by_fifth"], "went_up_by_fifth": d["went_up_by_fifth"],
            "up_usual_by_fifth": d["rose_a_lot"]["usual_move"]["of_all_by_fifth"],
            "down_usual_by_fifth": d["rose_a_lot"]["usual_move"]["fell_usual_of_all_by_fifth"],
            "usual_loss_by_fifth": d["median_loss_of_fallers_by_fifth_pct"], "off_by": d["off_by"],
            "source": "research/probability-p3/display.json (out-of-sample 2016-2026)"}
    beat = {"beat_nifty_by_fifth": d["beat_nifty_by_beat_fifth"], "beat_nifty_all": d["beat_nifty_all"], "off_by": d["off_by"],
            "source": main["source"]}
    out = {"main": main, "beat": beat}
    if os.path.exists(DIRECTION):
        with open(DIRECTION, encoding="utf-8") as fh:
            dd = json.load(fh).get(str(horizon))
        if dd:   # the track record of the number as SHOWN (only where that direction was the more probable one)
            src = "research/probability-p3/direction.json (out-of-sample 2016-2026)"
            out["rise"] = {**dd["shown"]["up"], "source": src}
            out["fall"] = {**dd["shown"]["down"], "source": src}
    if os.path.exists(TOUCH_FILE):
        with open(TOUCH_FILE, encoding="utf-8") as fh:
            tt = json.load(fh).get(str(horizon))
        if tt:
            src = "research/probability-p3/touch.json (out-of-sample 2016-2026)"
            out["tup"] = {"bands": tt["tup"]["bands"], "all": tt["tup"]["all"], "touch_pct": tt["touch_pct"], "source": src}
            out["tdn"] = {"bands": tt["tdn"]["bands"], "all": tt["tdn"]["all"], "touch_pct": tt["touch_pct"], "source": src}
    if os.path.exists(MOVE_FILE):
        with open(MOVE_FILE, encoding="utf-8") as fh:
            mm = json.load(fh).get(str(horizon))
        if mm:
            src = "research/probability-p3/moves.json (out-of-sample 2016-2026)"
            out["mup"] = {"by_size": mm["touch_up"]["by_size"], "came_true": mm["touch_up"]["came_true"], "conf": 60, "source": src}
            out["mdn"] = {"by_size": mm["touch_dn"]["by_size"], "came_true": mm["touch_dn"]["came_true"], "conf": 60, "source": src}
    return out


def pin() -> dict:
    out = {"version": VERSION, "timeframes": {}}
    for tf, c in CHOSEN.items():
        out["timeframes"][tf] = {"horizon_days": c["horizon_days"], "show_went_up": c["show_went_up"],
                                 "show_beat_nifty_number": c["show_beat_nifty_number"],
                                 "main": {"model_id": c["main"], "sha256": sha(c["main"])},
                                 "beat": {"model_id": c["beat"], "sha256": sha(c["beat"])}}
        for role in ("rise", "fall"):
            mid = DIRECT[tf][role]
            if mid:
                out["timeframes"][tf][role] = {"model_id": mid, "sha256": sha(mid)}
        for role in ("tup", "tdn"):
            mid = TOUCH[tf][role]
            if mid:
                out["timeframes"][tf][role] = {"model_id": mid, "sha256": sha(mid)}
        for role in ("mup", "mdn"):
            mid = MOVE[tf][role]
            if mid:
                out["timeframes"][tf][role] = {"model_id": mid, "sha256": sha(mid)}
        if MOVE[tf]["mup"]:
            out["timeframes"][tf]["move_conf"] = 60
        if TOUCH[tf]["tup"]:
            from training import config as tcfg
            out["timeframes"][tf]["touch_pct"] = tcfg.TOUCH_PCT[c["horizon_days"]]
    os.makedirs(os.path.dirname(PINNED), exist_ok=True)
    with open(PINNED, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
        fh.write("\n")
    return out


def upload() -> int:
    import pickle
    from dotenv import load_dotenv
    from sqlalchemy import text
    load_dotenv(os.path.join(HERE, "..", ".env"))
    from database import SessionLocal
    pinned = pin()
    db = SessionLocal()
    try:
        for tf, c in pinned["timeframes"].items():
            tables = line_tables(c["horizon_days"])
            for role in [r for r in ("main", "beat", "rise", "fall", "tup", "tdn", "mup", "mdn") if r in c]:
                mid = c[role]["model_id"]
                with open(os.path.join(ARTIFACTS, f"{mid}.pkl"), "rb") as fh:
                    blob = fh.read()
                spec = pickle.loads(blob)["spec"]  # noqa: S301 - our own frozen file
                db.execute(text("""insert into model_artifacts (model_id, label, horizon_days, timeframe, spec, model, sha256, line_table, status)
                                   values (:i, :l, :h, :tf, cast(:s as jsonb), :m, :sha, cast(:lt as jsonb), 'live')
                                   on conflict (model_id) do nothing"""),
                           {"i": mid, "l": spec["label"], "h": c["horizon_days"], "tf": tf, "s": json.dumps(spec), "m": blob,
                            "sha": c[role]["sha256"], "lt": json.dumps(tables[role])})
        db.commit()
        n = db.execute(text("select count(*) from model_artifacts where model_id = any(:i)"),
                       {"i": [c[r]["model_id"] for c in pinned["timeframes"].values() for r in ("main", "beat", "rise", "fall", "tup", "tdn", "mup", "mdn") if r in c]}).scalar()
        print(f"model_artifacts rows for the pinned models: {n}")
    finally:
        db.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("pin", "upload"))
    a = ap.parse_args(argv)
    if a.cmd == "pin":
        print(json.dumps(pin(), indent=1))
        return 0
    return upload()


if __name__ == "__main__":
    sys.exit(main())
