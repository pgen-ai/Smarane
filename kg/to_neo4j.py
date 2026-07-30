#!/usr/bin/env python3
"""Load graph.json into Neo4j — as a .cypher script, or straight over Bolt.

Every node gets the `:Entity` label plus its type label (`:PERSON`, `:DOCUMENT`,
...) so you can query across everything or by kind. Relationship types come from
the allowed list. Labels and relationship types cannot be parameterized in
Cypher, so statements are grouped by type and the label is written literally
while the rows stay parameterized.

    python kg/to_neo4j.py                                   # -> out/graph.cypher
    cypher-shell -u neo4j -p secret -f kg/out/graph.cypher

    python kg/to_neo4j.py --bolt bolt://localhost:7687 --user neo4j --password secret
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema  # noqa: E402

HERE = Path(__file__).resolve().parent
DEFAULT_IN = HERE / "out" / "graph.json"
DEFAULT_OUT = HERE / "out" / "graph.cypher"
BATCH = 500

CONSTRAINTS = [
    "CREATE CONSTRAINT entity_id IF NOT EXISTS "
    "FOR (e:Entity) REQUIRE e.id IS UNIQUE",
    "CREATE INDEX entity_name IF NOT EXISTS FOR (e:Entity) ON (e.name)",
    "CREATE INDEX entity_type IF NOT EXISTS FOR (e:Entity) ON (e.type)",
]


def prop_key(key: str) -> str:
    """Model-supplied property names become `p_<safe_name>` so they can never
    collide with our own fields or break Cypher's identifier rules."""
    safe = re.sub(r"[^A-Za-z0-9_]+", "_", str(key)).strip("_") or "prop"
    return f"p_{safe.lower()}"


def prop_value(values: list):
    """Neo4j array properties must be homogeneous primitives."""
    if len(values) == 1:
        return values[0]
    if len({type(v) for v in values}) > 1:
        return [str(v) for v in values]
    return values


def node_row(node: dict) -> dict:
    row = {
        "id": node["id"],
        "name": node["name"],
        "type": node["type"],
        "aliases": node["aliases"],
        "mentions": node["mentions"],
        "memory_count": node["memory_count"],
        "memory_ids": node["memory_ids"],
        "confidence": node["confidence"],
    }
    for key, values in node.get("properties", {}).items():
        row[prop_key(key)] = prop_value(values)
    return row


def edge_row(edge: dict) -> dict:
    # `s`/`t` are match keys, not relationship properties, so the payload that
    # gets `SET r += ...` lives in a nested map.
    props = {
        "count": edge["count"],
        "memory_count": edge["memory_count"],
        "memory_ids": edge["memory_ids"],
        "evidence": edge["evidence"],
        "confidence": edge["confidence"],
        "confidence_mean": edge["confidence_mean"],
    }
    for key, values in edge.get("properties", {}).items():
        props[prop_key(key)] = prop_value(values)
    return {"s": edge["source"], "t": edge["target"], "props": props}


def statements(graph: dict) -> list[tuple[str, dict]]:
    """(cypher, params) pairs, in execution order."""
    out: list[tuple[str, dict]] = [(c, {}) for c in CONSTRAINTS]

    by_type: dict[str, list[dict]] = defaultdict(list)
    for node in graph["nodes"]:
        by_type[node["type"]].append(node_row(node))
    for type_name in sorted(by_type):
        assert type_name in schema.ENTITY_TYPE_SET, type_name  # label is literal
        rows = by_type[type_name]
        for i in range(0, len(rows), BATCH):
            out.append((
                "UNWIND $rows AS row\n"
                f"MERGE (e:Entity:{type_name} {{id: row.id}})\n"
                "SET e += row",
                {"rows": rows[i:i + BATCH]},
            ))

    by_rel: dict[str, list[dict]] = defaultdict(list)
    for edge in graph["edges"]:
        by_rel[edge["type"]].append(edge_row(edge))
    for rel_type in sorted(by_rel):
        assert rel_type in schema.RELATIONSHIP_TYPE_SET, rel_type  # type is literal
        rows = by_rel[rel_type]
        for i in range(0, len(rows), BATCH):
            out.append((
                "UNWIND $rows AS row\n"
                "MATCH (a:Entity {id: row.s})\n"
                "MATCH (b:Entity {id: row.t})\n"
                f"MERGE (a)-[r:{rel_type}]->(b)\n"
                "SET r += row.props",
                {"rows": rows[i:i + BATCH]},
            ))
    return out


def to_literal(value) -> str:
    """Render a params value as inline Cypher (for the .cypher script)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        escaped = (value.replace("\\", "\\\\").replace("'", "\\'")
                        .replace("\n", "\\n").replace("\r", "\\r"))
        return f"'{escaped}'"
    if isinstance(value, list):
        return "[" + ", ".join(to_literal(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {to_literal(v)}" for k, v in value.items()) + "}"
    raise TypeError(f"cannot render {type(value)} as Cypher")


def write_script(graph: dict, path: Path) -> None:
    lines = [
        "// LifeOS knowledge graph — generated by kg/to_neo4j.py",
        f"// {graph['stats']['nodes']} nodes, {graph['stats']['edges']} relationships,"
        f" from {graph['stats']['memories_merged']} memories",
        "// Idempotent: MERGE-based, safe to re-run.",
        "",
    ]
    for cypher, params in statements(graph):
        if params:
            # Inline $rows so the file runs in cypher-shell / Neo4j Browser with
            # no parameter setup.
            cypher = cypher.replace("$rows", to_literal(params["rows"]))
        lines.append(cypher.rstrip() + ";")
        lines.append("")
    path.write_text("\n".join(lines))


def load_bolt(graph: dict, uri: str, user: str, password: str,
              database: str | None, wipe: bool) -> None:
    try:
        from neo4j import GraphDatabase
    except ImportError:
        raise SystemExit("pip install neo4j  # required for --bolt")

    driver = GraphDatabase.driver(uri, auth=(user, password))
    try:
        driver.verify_connectivity()
        with driver.session(database=database) as session:
            if wipe:
                session.run("MATCH (n:Entity) DETACH DELETE n")
                print("wiped existing :Entity nodes")
            for i, (cypher, params) in enumerate(statements(graph), start=1):
                session.run(cypher, **params)
            print(f"ran {i} statements against {uri}")
            counts = session.run(
                "MATCH (n:Entity) WITH count(n) AS nodes "
                "MATCH ()-[r]->() RETURN nodes, count(r) AS rels"
            ).single()
            if counts:
                print(f"database now has {counts['nodes']} nodes, {counts['rels']} relationships")
    finally:
        driver.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="input", type=Path, default=DEFAULT_IN)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--bolt", help="Bolt URI; load directly instead of writing a script")
    ap.add_argument("--user", default=os.environ.get("NEO4J_USER", "neo4j"))
    ap.add_argument("--password", default=os.environ.get("NEO4J_PASSWORD"))
    ap.add_argument("--database", default=os.environ.get("NEO4J_DATABASE"))
    ap.add_argument("--wipe", action="store_true",
                    help="with --bolt: delete existing :Entity nodes first")
    args = ap.parse_args()

    graph = json.loads(args.input.read_text())

    if args.bolt:
        if not args.password:
            raise SystemExit("--password (or NEO4J_PASSWORD) is required with --bolt")
        load_bolt(graph, args.bolt, args.user, args.password, args.database, args.wipe)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        write_script(graph, args.out)
        print(f"wrote {args.out} "
              f"({graph['stats']['nodes']} nodes, {graph['stats']['edges']} relationships)")
        print(f"load it with:  cypher-shell -u neo4j -p <password> -f {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
