"""Claude Code hook: query the graphify code map before searching or reading code.

PreToolUse  -> deny code search / code reads until a map query ran in the last
               30 minutes. Specs, harness, .claude, Markdown, config and anything
               outside this repo are never blocked.
PostToolUse -> record a successful map query.

Fails open: if graphify or the map is missing, or anything goes wrong, the tool
call is allowed (with a warning) so work can never get stuck.
"""
import json
import os
import re
import subprocess
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(REPO, "graphify-out")
EXE = os.path.join(os.path.expanduser("~"), ".graphify-venv", "Scripts", "graphify.exe")
STAMP = os.path.join(OUT, ".gate_last_query")
LOG = os.path.join(OUT, "gate.log")
FRESH_SECONDS = 30 * 60

CODE_EXT = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".sql")
EXEMPT_DIRS = ("harness/", "spec/", "prds/", ".claude/", "graphify-out/", "node_modules/")
QUERY_RE = re.compile(r"graphify(\.exe)?[\"']?\s+(query|path|explain|affected|section|god-nodes)\b")
SEARCH_RE = re.compile(r"^\s*(cd\s+\S+\s*&&\s*)?(grep|egrep|fgrep|rg|find|findstr|git\s+grep|Select-String)\b")
READ_RE = re.compile(r"^\s*(cat|head|tail|sed|awk|type|Get-Content|gc)\b")


def log(kind, detail):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {kind} {detail[:120]}\n")
    except OSError:
        pass


def rel(path):
    """Repo-relative forward-slash path, or None if outside the repo."""
    if not path:
        return None
    p = path.strip("\"'")
    m = re.match(r"^/([a-zA-Z])/(.*)$", p)  # Git Bash /c/... -> c:/...
    if m:
        p = f"{m.group(1)}:/{m.group(2)}"
    full = os.path.normcase(os.path.abspath(p if os.path.isabs(p) else os.path.join(REPO, p)))
    root = os.path.normcase(REPO)
    if full != root and not full.startswith(root + os.sep):
        return None
    return os.path.relpath(full, root).replace("\\", "/")


def exempt(r):
    return r is None or r.endswith(".md") or any((r + "/").startswith(d) or d in r + "/" for d in EXEMPT_DIRS)


def gated(tool, inp):
    """Return a short description if this call searches or reads code, else None."""
    if tool == "Read":
        r = rel(inp.get("file_path"))
        return r if r and not exempt(r) and r.lower().endswith(CODE_EXT) else None
    if tool in ("Grep", "Glob"):
        path = inp.get("path")
        r = rel(path) if path else "."
        pat = str(inp.get("glob") or "") + " " + str(inp.get("pattern") if tool == "Glob" else "")
        if (path and exempt(r)) or pat.strip().endswith(".md") or any(pat.strip().startswith(d) for d in EXEMPT_DIRS):
            return None
        return f"{tool} {r}"
    if tool in ("Bash", "PowerShell"):
        cmd = str(inp.get("command") or "")
        if QUERY_RE.search(cmd):
            return None
        # Only the start of a command or of an && / ; segment: filtering another
        # command's output (`npm test | grep FAIL`) is not a code search.
        for seg in re.split(r"&&|;|\n", cmd):
            head = seg.split("|")[0]
            words = [w.strip("\"'") for w in head.split()]
            files = [w for w in words[1:] if w.lower().endswith(CODE_EXT) and not exempt(rel(w))]
            if SEARCH_RE.search(head):
                targets = [w for w in words[1:] if "/" in w or "\\" in w or w.lower().endswith(".md")]
                if targets and all(exempt(rel(t)) for t in targets):
                    continue
                return head.strip()[:80]
            if READ_RE.search(head) and files:
                return head.strip()[:80]
    return None


def recently_queried():
    try:
        return time.time() - os.path.getmtime(STAMP) < FRESH_SECONDS
    except OSError:
        return False


def refresh():
    """Update the map before it answers. A failure warns and lets the query run."""
    python = os.path.join(os.path.dirname(EXE), "python.exe")
    if not os.path.isfile(python):
        return
    try:
        r = subprocess.run([python, os.path.join(os.path.dirname(__file__), "graphify_fresh.py")],
                           cwd=REPO, capture_output=True, text=True, timeout=90,
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        note = r.stdout.strip() if r.returncode == 0 else "code map: freshness check FAILED, answers may be outdated."
    except (OSError, subprocess.SubprocessError):
        note = "code map: freshness check FAILED, answers may be outdated."
    if note:
        log("FRESH", note)
        print(json.dumps({"systemMessage": note, "hookSpecificOutput": {
            "hookEventName": "PreToolUse", "additionalContext": note}}))


def main():
    data = json.load(sys.stdin)
    event = data.get("hook_event_name", "PreToolUse")
    tool = data.get("tool_name", "")
    inp = data.get("tool_input") or {}

    if event == "PostToolUse":
        cmd = str(inp.get("command") or "")
        if QUERY_RE.search(cmd) or tool.startswith("mcp__graphify"):
            os.makedirs(OUT, exist_ok=True)
            with open(STAMP, "w") as f:
                f.write("ok")
            log("QUERY", cmd or tool)
        return

    if QUERY_RE.search(str(inp.get("command") or "")) or tool.startswith("mcp__graphify"):
        refresh()
        return

    what = gated(tool, inp)
    if not what or recently_queried():
        return
    if not os.path.isfile(EXE) or not os.path.isfile(os.path.join(OUT, "graph.json")):
        print(json.dumps({"systemMessage": "graphify gate: tool or map missing, not enforcing."}))
        return
    log("BLOCK", f"{tool} {what}")
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            "Query the code map first (CLAUDE.md -> graphify), then retry: "
            '"$HOME/.graphify-venv/Scripts/graphify.exe" query "<symbol or file names>" '
            "(or explain / affected / path). Specs and harness files are not blocked."),
    }}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # fail open
        print(json.dumps({"systemMessage": f"graphify gate error, not enforcing: {type(e).__name__}"}))
