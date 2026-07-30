#!/usr/bin/env python3
"""Merge per-memory extractions into one global knowledge graph.

Each extraction is scoped to a single memory, so "Passport" in memory 46 and "my
passport" in memory 52 arrive as unrelated entities with local ids (E1, E2...).
This resolves them to one node, reconciles disagreeing entity types, and collapses
duplicate relationships while keeping full provenance (which memories asserted
each edge, and the evidence span from each).

    python kg/merge.py                              # out/extractions.jsonl -> out/graph.json
    python kg/merge.py --in kg/out/sample.jsonl --min-confidence 0.6
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha1
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema  # noqa: E402

HERE = Path(__file__).resolve().parent
DEFAULT_IN = HERE / "out" / "extractions.jsonl"
DEFAULT_OUT = HERE / "out" / "graph.json"
MAX_EVIDENCE_PER_EDGE = 5


def read_records(paths: list[Path]) -> tuple[list[dict], list[dict]]:
    ok, failed = [], []
    for path in paths:
        if not path.exists():
            raise SystemExit(
                f"no such extraction file: {path}\n"
                "Run kg/extract.py first, or merge the hand-extracted sample:\n"
                "  python kg/merge.py --in kg/eval/gold.jsonl"
            )
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            (failed if rec.get("error") else ok).append(rec)
    # A resumed run can append a second record for the same memory; last wins.
    deduped: dict[str, dict] = {}
    for rec in ok:
        deduped[rec["memory_id"]] = rec
    return list(deduped.values()), failed


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")
    return slug or "entity"


def merge(records: list[dict], min_confidence: float) -> dict:
    nodes: dict[str, dict] = {}
    edges: dict[tuple[str, str, str], dict] = {}
    dropped = Counter()

    for rec in records:
        mem_id, mem_text = rec["memory_id"], rec["text"]

        # local extraction id -> global merge key
        local_to_key: dict[str, str] = {}
        for ent in rec["entities"]:
            if ent["confidence"] < min_confidence:
                dropped["entity_low_confidence"] += 1
                continue
            key = schema.entity_key(ent["name"])
            local_to_key[ent["id"]] = key
            node = nodes.setdefault(key, {
                "key": key,
                "names": Counter(),
                "type_votes": Counter(),
                "aliases": set(),
                "memory_ids": [],
                "confidences": [],
                "properties": defaultdict(set),
            })
            canonical = schema.canonical_name(ent["name"])
            node["names"][canonical] += 1
            node["type_votes"][ent["type"]] += 1
            node["confidences"].append(float(ent["confidence"]))
            if mem_id not in node["memory_ids"]:
                node["memory_ids"].append(mem_id)
            # Anything that isn't the canonical form is an alias worth keeping.
            for alias in [ent["name"], *ent.get("aliases", [])]:
                alias = (alias or "").strip()
                if alias and alias.casefold() != canonical.casefold():
                    node["aliases"].add(alias)
            for prop_key, prop_val in (ent.get("properties") or {}).items():
                if prop_val not in (None, "", [], {}):
                    node["properties"][prop_key].add(_scalar(prop_val))

        for rel in rec["relationships"]:
            if rel["confidence"] < min_confidence:
                dropped["edge_low_confidence"] += 1
                continue
            src = local_to_key.get(rel["source"])
            tgt = local_to_key.get(rel["target"])
            if src is None or tgt is None:
                dropped["edge_dangling_endpoint"] += 1
                continue
            if src == tgt:
                # Normalization collapsed both endpoints onto one node.
                dropped["edge_self_loop"] += 1
                continue
            ekey = (src, rel["type"], tgt)
            edge = edges.setdefault(ekey, {
                "source": src, "target": tgt, "type": rel["type"],
                "count": 0, "memory_ids": [], "evidence": [],
                "confidences": [], "properties": defaultdict(set),
            })
            edge["count"] += 1
            edge["confidences"].append(float(rel["confidence"]))
            if mem_id not in edge["memory_ids"]:
                edge["memory_ids"].append(mem_id)
            ev = (rel.get("evidence") or "").strip()
            if ev and ev not in edge["evidence"] and len(edge["evidence"]) < MAX_EVIDENCE_PER_EDGE:
                edge["evidence"].append(ev)
            for prop_key, prop_val in (rel.get("properties") or {}).items():
                if prop_val not in (None, "", [], {}):
                    edge["properties"][prop_key].add(_scalar(prop_val))
            _ = mem_text  # kept for future span offsets

    # Stable, human-readable node ids.
    id_for: dict[str, str] = {}
    used: set[str] = set()
    for key in sorted(nodes):
        base = slugify(nodes[key]["names"].most_common(1)[0][0])
        node_id = base
        if node_id in used:
            node_id = f"{base}_{sha1(key.encode()).hexdigest()[:6]}"
        used.add(node_id)
        id_for[key] = node_id

    out_nodes = []
    for key, node in nodes.items():
        chosen_type = schema.pick_type(node["type_votes"])
        out_nodes.append({
            "id": id_for[key],
            "name": node["names"].most_common(1)[0][0],
            "type": chosen_type,
            "aliases": sorted(node["aliases"]),
            "mentions": sum(node["names"].values()),
            "memory_count": len(node["memory_ids"]),
            "memory_ids": node["memory_ids"],
            "confidence": round(sum(node["confidences"]) / len(node["confidences"]), 3),
            "type_votes": dict(node["type_votes"].most_common()),
            "properties": {k: sorted(v) for k, v in node["properties"].items()},
        })
    out_nodes.sort(key=lambda n: (-n["mentions"], n["id"]))

    out_edges = []
    for (src, rtype, tgt), edge in edges.items():
        out_edges.append({
            "source": id_for[src],
            "target": id_for[tgt],
            "type": rtype,
            "count": edge["count"],
            "memory_count": len(edge["memory_ids"]),
            "memory_ids": edge["memory_ids"],
            "evidence": edge["evidence"],
            "confidence": round(max(edge["confidences"]), 3),
            "confidence_mean": round(sum(edge["confidences"]) / len(edge["confidences"]), 3),
            "properties": {k: sorted(v) for k, v in edge["properties"].items()},
        })
    out_edges.sort(key=lambda e: (-e["count"], e["source"], e["type"], e["target"]))

    return {
        "nodes": out_nodes,
        "edges": out_edges,
        "stats": {
            "memories_merged": len(records),
            "nodes": len(out_nodes),
            "edges": len(out_edges),
            "edge_assertions": sum(e["count"] for e in out_edges),
            "dropped": dict(dropped),
            "entity_types": dict(Counter(n["type"] for n in out_nodes).most_common()),
            "relationship_types": dict(Counter(e["type"] for e in out_edges).most_common()),
        },
    }


def _scalar(value):
    """Property values must be Neo4j-storable primitives."""
    if isinstance(value, (str, int, float, bool)):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="inputs", type=Path, nargs="+", default=[DEFAULT_IN])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--min-confidence", type=float, default=0.0)
    args = ap.parse_args()

    records, failed = read_records(args.inputs)
    graph = merge(records, args.min_confidence)
    graph["stats"]["inputs"] = [str(p) for p in args.inputs]
    graph["stats"]["failed_extractions"] = len(failed)
    graph["stats"]["min_confidence"] = args.min_confidence
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n")

    s = graph["stats"]
    print(f"merged {s['memories_merged']} memories "
          f"({len(failed)} failed extractions skipped)")
    print(f"  {s['nodes']} nodes, {s['edges']} distinct edges "
          f"from {s['edge_assertions']} assertions")
    if s["dropped"]:
        print(f"  dropped: {s['dropped']}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
