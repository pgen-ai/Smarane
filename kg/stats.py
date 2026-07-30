#!/usr/bin/env python3
"""Report on extractions and the merged graph — coverage, quality, hubs.

    python kg/stats.py                                  # graph.json
    python kg/stats.py --extractions kg/out/extractions.jsonl
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent


def report_extractions(path: Path) -> None:
    ok, errors, warnings = 0, Counter(), Counter()
    ents = rels = 0
    empty = 0
    tokens = {"prompt": 0, "completion": 0, "cached": 0}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        u = rec.get("usage") or {}
        tokens["prompt"] += u.get("prompt_tokens", 0)
        tokens["completion"] += u.get("completion_tokens", 0)
        tokens["cached"] += u.get("cached_tokens", 0)
        if rec.get("error"):
            errors[rec["error"]] += 1
            continue
        ok += 1
        ents += len(rec["entities"])
        rels += len(rec["relationships"])
        if not rec["entities"]:
            empty += 1
        for w in rec.get("warnings") or []:
            warnings[w.split(":")[0]] += 1

    print(f"== extractions: {path.name} ==")
    print(f"  succeeded          {ok}")
    print(f"  failed             {sum(errors.values())} {dict(errors) or ''}")
    print(f"  empty extractions  {empty}")
    if ok:
        print(f"  entities/memory    {ents / ok:.1f}")
        print(f"  relationships/mem  {rels / ok:.1f}")
    if warnings:
        print(f"  warnings           {dict(warnings)}")
    if tokens["prompt"]:
        print(f"  tokens             {tokens['prompt']:,} prompt "
              f"({tokens['cached']:,} cached), {tokens['completion']:,} completion")
    print()


def report_graph(path: Path) -> None:
    graph = json.loads(path.read_text())
    nodes, edges, s = graph["nodes"], graph["edges"], graph["stats"]
    by_id = {n["id"]: n for n in nodes}

    degree = Counter()
    for e in edges:
        degree[e["source"]] += 1
        degree[e["target"]] += 1

    print(f"== graph: {path.name} ==")
    print(f"  memories merged    {s['memories_merged']}")
    print(f"  nodes              {s['nodes']}")
    print(f"  edges              {s['edges']} (from {s['edge_assertions']} assertions)")
    if s["dropped"]:
        print(f"  dropped            {s['dropped']}")
    shared = [n for n in nodes if n["memory_count"] > 1]
    print(f"  nodes seen in >1 memory  {len(shared)} "
          f"({len(shared) / max(1, len(nodes)):.0%}) — these are the merge wins")
    isolated = [n for n in nodes if degree[n["id"]] == 0]
    if isolated:
        print(f"  isolated nodes     {len(isolated)}")
    print()

    print("  entity types:")
    for t, c in s["entity_types"].items():
        print(f"    {c:>4}  {t}")
    print("  relationship types:")
    for t, c in s["relationship_types"].items():
        print(f"    {c:>4}  {t}")
    print()

    print("  most connected nodes:")
    for node_id, deg in degree.most_common(15):
        n = by_id[node_id]
        print(f"    {deg:>3} edges  {n['type']:<18} {n['name']}  "
              f"({n['memory_count']} memories)")
    print()

    conflicted = [n for n in nodes if len(n["type_votes"]) > 1]
    if conflicted:
        print(f"  nodes with disagreeing types ({len(conflicted)}) — "
              f"resolved by specificity:")
        for n in conflicted[:10]:
            print(f"    {n['name']}: chose {n['type']} from {n['type_votes']}")
        print()

    low = [e for e in edges if e["confidence"] < 0.7]
    if low:
        print(f"  low-confidence edges (<0.7): {len(low)}; "
              f"re-run merge with --min-confidence 0.7 to drop them")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graph", type=Path, default=HERE / "out" / "graph.json")
    ap.add_argument("--extractions", type=Path)
    args = ap.parse_args()

    if args.extractions:
        report_extractions(args.extractions)
    if args.graph.exists():
        report_graph(args.graph)
    else:
        print(f"no graph at {args.graph} — run kg/merge.py first")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
