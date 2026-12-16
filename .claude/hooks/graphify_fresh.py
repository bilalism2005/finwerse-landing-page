"""Bring the graphify code map up to date before it is queried.

Code:            `graphify update` (free, includes uncommitted edits and deletions).
Docs and images: entries extracted from content that has since changed, been
                 deleted or been ignored are removed, so the map cannot answer
                 from them. Entries are restored from graphify's cache if the old
                 content comes back. New content needs a model pass, so it is only
                 listed, never extracted here.

Run with the graphify venv's Python. Prints one line per thing worth knowing.
"""
import json
import os
import subprocess
from pathlib import Path

from graphify.cache import check_semantic_cache
from graphify.detect import detect

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "graphify-out"
GRAPH = OUT / "graph.json"
EXE = Path.home() / ".graphify-venv" / "Scripts" / "graphify.exe"
SPEC = REPO / ".claude" / "skills" / "graphify" / "references" / "extraction-spec.md"


def rel(path):
    p = Path(str(path))
    try:
        p = p.resolve().relative_to(REPO) if p.is_absolute() else p
    except ValueError:
        pass
    return str(p).replace("\\", "/")


def graphify(*args):
    subprocess.run([str(EXE), *args], cwd=REPO, capture_output=True, timeout=60)


def main():
    if not GRAPH.is_file():
        return
    os.chdir(REPO)
    graphify("update", ".")

    found = detect(REPO)["files"]
    docs = [f for kind in ("document", "paper", "image") for f in found.get(kind, [])]
    nodes, edges, hyper, uncached = check_semantic_cache(docs, root=REPO, prompt_file=str(SPEC))
    stale = {rel(f) for f in uncached}
    current = {rel(f) for f in docs} - stale

    g = json.loads(GRAPH.read_text(encoding="utf-8"))
    semantic = lambda item: item.get("_origin") == "semantic"
    mapped = {rel(n.get("source_file")) for n in g["nodes"] if semantic(n)}

    # Remove anything not backed by the current content of its file.
    dead = {n["id"] for n in g["nodes"] if semantic(n) and rel(n.get("source_file")) not in current}
    bad_link = lambda e: (e["source"] in dead or e["target"] in dead
                          or (semantic(e) and rel(e.get("source_file")) not in current))
    keep_nodes = [n for n in g["nodes"] if n["id"] not in dead]
    keep_links = [e for e in g["links"] if not bad_link(e)]
    removed = (len(g["nodes"]) - len(keep_nodes)) + (len(g["links"]) - len(keep_links))
    g["hyperedges"] = [h for h in g.get("hyperedges", []) if not dead & set(h.get("nodes", []))]

    # Restore cached entries for unchanged files that have none in the map.
    ids = {n["id"] for n in keep_nodes}
    back = {rel(n.get("source_file")) for n in nodes} - mapped
    added = 0
    for n in nodes:
        if rel(n.get("source_file")) in back and n["id"] not in ids:
            keep_nodes.append({**n, "source_file": rel(n["source_file"]), "_origin": "semantic"})
            ids.add(n["id"])
            added += 1
    for e in edges:
        if rel(e.get("source_file")) in back and e["source"] in ids and e["target"] in ids:
            keep_links.append({**e, "source_file": rel(e["source_file"]), "_origin": "semantic"})
            added += 1

    if removed or added:
        g["nodes"], g["links"] = keep_nodes, keep_links
        tmp = GRAPH.with_suffix(".tmp")
        tmp.write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, GRAPH)
        graphify("export", "wiki")
        graphify("export", "html")
        print(f"code map: removed {removed} outdated entries, restored {added}.")
    if stale:
        shown = ", ".join(sorted(stale)[:8]) + (f" (+{len(stale) - 8} more)" if len(stale) > 8 else "")
        print(f"code map: {len(stale)} changed or new documents are NOT in the map, "
              f"read them directly or ask to update the map docs: {shown}")


if __name__ == "__main__":
    main()
