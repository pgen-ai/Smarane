#!/usr/bin/env python3
"""Render graph.json as a self-contained, interactive HTML graph viewer.

No dependencies, no CDN, no server — one file you can open in a browser or hand to
someone else.

    python kg/viz.py                          # top 300 nodes by degree
    python kg/viz.py --top 800                # more of the graph
    python kg/viz.py --min-memories 2         # only entities seen in 2+ memories
    python kg/viz.py --type PERSON DOCUMENT   # only these entity types (+ neighbours)
    python kg/viz.py --drop me                # hide the author hub, see the rest
    open kg/out/graph.html

Colour encodes four coarse families, not the 39 entity types: a node-link diagram
puts arbitrary pairs of colours side by side, and only three categorical hues
survive an all-pairs colourblind check. Exact types come from the labels, the type
filter, and the detail panel instead.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_IN = HERE / "out" / "graph.json"
DEFAULT_OUT = HERE / "out" / "graph.html"

# 3 validated categorical hues + a neutral. Slots 1-3 of the reference palette are
# the only ones that clear the all-pairs CVD and normal-vision floors in BOTH light
# and dark mode; a 4th hue fails (violet collides with blue on dark).
FAMILIES = {
    "people": {"label": "People & pets", "types": ["PERSON", "PET", "DOCTOR"]},
    "documents": {"label": "Documents & credentials",
                  "types": ["DOCUMENT", "ACCOUNT_CREDENTIAL", "PASSWORD", "EMAIL", "PHONE"]},
    "money": {"label": "Money", "types": ["BILL", "PAYMENT", "INSURANCE", "INVESTMENT",
                                          "FINANCIAL_ACCOUNT", "ACCOUNT", "BANK",
                                          "SUBSCRIPTION", "UTILITY"]},
    "other": {"label": "Everything else", "types": []},
}
FAMILY_OF = {t: fam for fam, spec in FAMILIES.items() for t in spec["types"]}

# Secondary encoding: places and containers are drawn as rounded squares, so the
# "where is it" nodes stay distinguishable without spending a fourth hue.
PLACE_TYPES = {"LOCATION", "ROOM", "BUILDING", "CITY", "COUNTRY", "STATE",
               "ADDRESS", "STORE", "ITEM"}


def select(graph: dict, args) -> tuple[list[dict], list[dict], dict]:
    """Apply the CLI filters, returning (nodes, edges, notes)."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    edges = graph["edges"]
    notes: dict[str, object] = {}

    drop = {d.casefold() for d in (args.drop or [])}
    if drop:
        removed = {i for i, n in nodes.items()
                   if i.casefold() in drop or n["name"].casefold() in drop}
        nodes = {i: n for i, n in nodes.items() if i not in removed}
        edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]
        notes["dropped"] = sorted(removed)

    if args.min_memories > 1:
        keep = {i for i, n in nodes.items() if n["memory_count"] >= args.min_memories}
        nodes = {i: n for i, n in nodes.items() if i in keep}
        edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]

    if args.type:
        wanted = {t.upper() for t in args.type}
        seed = {i for i, n in nodes.items() if n["type"] in wanted}
        # Keep direct neighbours too, otherwise the selection has no context.
        keep = set(seed)
        for e in edges:
            if e["source"] in seed:
                keep.add(e["target"])
            if e["target"] in seed:
                keep.add(e["source"])
        nodes = {i: n for i, n in nodes.items() if i in keep}
        edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]

    degree = Counter()
    for e in edges:
        degree[e["source"]] += 1
        degree[e["target"]] += 1

    if args.top and len(nodes) > args.top:
        keep = {i for i, _ in sorted(nodes.items(),
                                     key=lambda kv: (-degree[kv[0]],
                                                     -kv[1]["memory_count"]))[: args.top]}
        nodes = {i: n for i, n in nodes.items() if i in keep}
        edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]
        notes["truncated_to"] = args.top
        notes["total_nodes"] = len(graph["nodes"])
        degree = Counter()
        for e in edges:
            degree[e["source"]] += 1
            degree[e["target"]] += 1

    if args.hide_isolated:
        nodes = {i: n for i, n in nodes.items() if degree[i] > 0}
        edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]

    out_nodes = [{
        "id": n["id"],
        "name": n["name"],
        "type": n["type"],
        "family": FAMILY_OF.get(n["type"], "other"),
        "place": n["type"] in PLACE_TYPES,
        "aliases": n["aliases"],
        "memories": n["memory_count"],
        "memory_ids": n["memory_ids"],
        "mentions": n["mentions"],
        "confidence": n["confidence"],
        "props": n.get("properties", {}),
        "degree": degree[n["id"]],
    } for n in nodes.values()]

    out_edges = [{
        "s": e["source"],
        "t": e["target"],
        "type": e["type"],
        "count": e["count"],
        "evidence": e["evidence"],
        "memory_ids": e["memory_ids"],
        "confidence": e["confidence"],
    } for e in edges]

    return out_nodes, out_edges, notes


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    color-scheme: light;
    --surface-1: #fcfcfb;
    --surface-2: #f4f3f0;
    --text-primary: #0b0b0b;
    --text-secondary: #52514e;
    --hairline: #e2e1dc;
    --grid: #f0efec;
    --fam-people: #2a78d6;
    --fam-documents: #eb6834;
    --fam-money: #1baf7a;
    --fam-other: #7b7a74;
    --edge: #cfcec8;
    --edge-strong: #8d8c85;
  }
  @media (prefers-color-scheme: dark) {
    :root:where(:not([data-theme="light"])) {
      color-scheme: dark;
      --surface-1: #1a1a19;
      --surface-2: #232322;
      --text-primary: #ffffff;
      --text-secondary: #c3c2b7;
      --hairline: #383835;
      --grid: #383835;
      --fam-people: #3987e5;
      --fam-documents: #d95926;
      --fam-money: #199e70;
      --fam-other: #9a9990;
      --edge: #45443f;
      --edge-strong: #7d7c74;
    }
  }
  :root[data-theme="dark"] {
    color-scheme: dark;
    --surface-1: #1a1a19;
    --surface-2: #232322;
    --text-primary: #ffffff;
    --text-secondary: #c3c2b7;
    --hairline: #383835;
    --grid: #383835;
    --fam-people: #3987e5;
    --fam-documents: #d95926;
    --fam-money: #199e70;
    --fam-other: #9a9990;
    --edge: #45443f;
    --edge-strong: #7d7c74;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; }
  body {
    background: var(--surface-1);
    color: var(--text-primary);
    font: 14px/1.5 ui-sans-serif, -apple-system, "Segoe UI", Roboto, sans-serif;
    display: flex; flex-direction: column;
  }
  header {
    display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: center;
    padding: 12px 16px; border-bottom: 1px solid var(--hairline);
  }
  h1 { font-size: 15px; font-weight: 600; margin: 0; }
  .meta { color: var(--text-secondary); font-size: 12px; font-variant-numeric: tabular-nums; }
  .spacer { flex: 1 1 auto; }
  input[type=search], select, button {
    font: inherit; color: var(--text-primary); background: var(--surface-2);
    border: 1px solid var(--hairline); border-radius: 6px; padding: 5px 9px;
  }
  input[type=search] { min-width: 190px; }
  button { cursor: pointer; }
  button[aria-pressed=true] { border-color: var(--edge-strong); font-weight: 600; }
  .legend { display: flex; flex-wrap: wrap; gap: 6px; }
  .legend button {
    display: inline-flex; align-items: center; gap: 6px;
    background: none; border-color: transparent; padding: 3px 7px;
    color: var(--text-secondary);
  }
  .legend button[aria-pressed=true] { color: var(--text-primary); background: var(--surface-2); }
  .legend button[aria-pressed=false] { opacity: .45; }
  .swatch { width: 11px; height: 11px; border-radius: 50%; flex: none; }
  .swatch.sq { border-radius: 3px; }
  main { flex: 1 1 auto; display: flex; min-height: 0; }
  #stage { flex: 1 1 auto; position: relative; min-width: 0; }
  canvas { display: block; width: 100%; height: 100%; }
  #panel {
    width: 340px; flex: none; border-left: 1px solid var(--hairline);
    overflow-y: auto; padding: 14px 16px; background: var(--surface-1);
  }
  #panel h2 { font-size: 15px; margin: 0 0 2px; }
  #panel .type { color: var(--text-secondary); font-size: 12px; letter-spacing: .04em; }
  #panel dl { display: grid; grid-template-columns: auto 1fr; gap: 2px 10px; margin: 12px 0; font-size: 13px; }
  #panel dt { color: var(--text-secondary); }
  #panel dd { margin: 0; }
  #panel h3 { font-size: 12px; text-transform: uppercase; letter-spacing: .06em;
              color: var(--text-secondary); margin: 16px 0 6px; font-weight: 600; }
  .fact { border-top: 1px solid var(--hairline); padding: 7px 0; font-size: 13px; }
  .fact .rel { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px;
               color: var(--text-secondary); }
  .fact .ev { color: var(--text-secondary); font-style: italic; }
  .fact a { color: inherit; cursor: pointer; text-decoration: underline dotted; }
  .hint { color: var(--text-secondary); font-size: 13px; }
  #tooltip {
    position: absolute; pointer-events: none; z-index: 5; max-width: 260px;
    background: var(--surface-1); border: 1px solid var(--hairline); border-radius: 7px;
    padding: 6px 9px; font-size: 12.5px; box-shadow: 0 4px 14px rgb(0 0 0 / .13);
    opacity: 0; transition: opacity .1s;
  }
  #tableview { display: none; overflow: auto; flex: 1 1 auto; padding: 0 16px 24px; }
  #tableview.on { display: block; }
  main.tabled #stage, main.tabled #panel { display: none; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; margin-bottom: 28px; }
  caption { text-align: left; font-weight: 600; padding: 14px 0 8px; }
  th, td { text-align: left; padding: 5px 10px 5px 0; border-bottom: 1px solid var(--grid);
           vertical-align: top; }
  th { color: var(--text-secondary); font-weight: 600; position: sticky; top: 0;
       background: var(--surface-1); }
  td.num { font-variant-numeric: tabular-nums; }
  .chip { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 6px; }
  .chip.sq { border-radius: 2px; }
  @media (max-width: 820px) {
    #panel { display: none; }
    header { padding: 10px 12px; }
  }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <span class="meta" id="counts"></span>
  <div class="spacer"></div>
  <input type="search" id="search" placeholder="Search name or alias…" autocomplete="off">
  <select id="typefilter" aria-label="Entity type"></select>
  <div class="legend" id="legend"></div>
  <button id="labels" aria-pressed="true">Labels</button>
  <button id="fit" title="Frame everything">Fit</button>
  <button id="tabletoggle" aria-pressed="false">Table</button>
  <button id="theme" title="Toggle light/dark">◐</button>
</header>
<main id="main">
  <div id="stage">
    <canvas id="cv"></canvas>
    <div id="tooltip" role="status"></div>
  </div>
  <aside id="panel">
    <p class="hint">Click a node for its facts, aliases and source memories.
    Drag to reposition, scroll to zoom, drag the background to pan.</p>
  </aside>
  <div id="tableview"></div>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const DATA = JSON.parse(document.getElementById('data').textContent);
const FAMILIES = __FAMILIES__;
const nodes = DATA.nodes, edges = DATA.edges;
const byId = new Map(nodes.map(n => [n.id, n]));
const adj = new Map(nodes.map(n => [n.id, []]));
for (const e of edges) { adj.get(e.s).push(e); adj.get(e.t).push(e); }

const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
if (!ctx.roundRect) {  // Safari < 16 / Chrome < 99
  CanvasRenderingContext2D.prototype.roundRect = function (x, y, w, h) { this.rect(x, y, w, h); };
}
const tooltip = document.getElementById('tooltip');
const css = k => getComputedStyle(document.documentElement).getPropertyValue(k).trim();

/* ---- layout state ---- */
let W = 0, H = 0, dpr = 1;
const view = { x: 0, y: 0, k: 1 };
let alpha = 1, hovered = null, selected = null, dragging = null, panning = null;
let userMoved = false;  // once true, auto-framing stops fighting the user
let showLabels = true, query = '', typeFilter = '', hiddenFams = new Set();

const maxDeg = Math.max(1, ...nodes.map(n => n.degree));
const radius = n => 3.6 + 10 * Math.sqrt(n.degree / maxDeg);

// Label budget: the highest-degree nodes are labelled unconditionally, the rest
// on hover/selection/search. Labelling every node is unreadable.
const LABEL_BUDGET = 45;
nodes.slice().sort((a, b) => b.degree - a.degree).forEach((n, i) => { n.rank = i; });

for (const n of nodes) {
  const spread = 80 + 16 * Math.sqrt(nodes.length);
  const a = Math.random() * Math.PI * 2, r = 40 + Math.random() * spread;
  n.x = Math.cos(a) * r; n.y = Math.sin(a) * r; n.vx = 0; n.vy = 0;
}

/* Node is visible if its family is on and it survives the type filter.
   The type filter keeps direct neighbours too: entities of one type mostly link to
   entities of other types, so a strict filter would show nodes and no edges. */
let focusSet = null;   // null = no type filter active
function recomputeFocus() {
  if (!typeFilter) { focusSet = null; return; }
  const seed = new Set(nodes.filter(n => n.type === typeFilter).map(n => n.id));
  const keep = new Set(seed);
  for (const e of edges) {
    if (seed.has(e.s)) keep.add(e.t);
    if (seed.has(e.t)) keep.add(e.s);
  }
  focusSet = keep;
  focusSeedCount = seed.size;
}
let focusSeedCount = 0;
function visible(n) {
  if (hiddenFams.has(n.family)) return false;
  if (focusSet && !focusSet.has(n.id)) return false;
  return true;
}
function matches(n) {
  if (!query) return false;
  const q = query.toLowerCase();
  return n.name.toLowerCase().includes(q) ||
         n.aliases.some(a => a.toLowerCase().includes(q));
}

/* ---- force simulation: grid-bucketed repulsion + edge springs + gravity ---- */
const CELL = 90, MAXV = 22;
function tick() {
  if (alpha < 0.004) return;
  const live = nodes.filter(visible);
  const grid = new Map();
  for (const n of live) {
    const key = ((n.x / CELL) | 0) + ',' + ((n.y / CELL) | 0);
    (grid.get(key) || grid.set(key, []).get(key)).push(n);
  }
  // Short-range repulsion, 3x3 neighbourhood only — keeps this O(n) not O(n^2).
  for (const n of live) {
    const cx = (n.x / CELL) | 0, cy = (n.y / CELL) | 0;
    for (let gx = cx - 1; gx <= cx + 1; gx++)
      for (let gy = cy - 1; gy <= cy + 1; gy++) {
        const bucket = grid.get(gx + ',' + gy);
        if (!bucket) continue;
        for (const m of bucket) {
          if (m === n) continue;
          let dx = n.x - m.x, dy = n.y - m.y;
          let d2 = dx * dx + dy * dy;
          if (d2 > CELL * CELL * 4) continue;
          if (d2 < 0.01) { dx = Math.random() - .5; dy = Math.random() - .5; d2 = 0.01; }
          const f = (520 + 40 * (radius(n) + radius(m))) / d2;
          const d = Math.sqrt(d2);
          n.vx += dx / d * f * alpha; n.vy += dy / d * f * alpha;
        }
      }
  }
  // Edge springs. Two hub protections, without which a node like "Me" (700+
  // edges) accumulates enough force per tick to flatten the whole layout into a
  // line: the spring is weakened by the lower degree of its two endpoints, and
  // the higher-degree endpoint absorbs proportionally less of the correction.
  for (const e of edges) {
    const a = byId.get(e.s), b = byId.get(e.t);
    if (!visible(a) || !visible(b)) continue;
    const dx = b.x - a.x, dy = b.y - a.y;
    const d = Math.max(1, Math.hypot(dx, dy));
    const ideal = 46 + radius(a) + radius(b);
    const da = Math.max(1, a.degree), db = Math.max(1, b.degree);
    const f = (d - ideal) * 0.05 * alpha / Math.min(da, db);
    const ux = dx / d * f, uy = dy / d * f;
    const ma = 2 * db / (da + db), mb = 2 * da / (da + db);
    a.vx += ux * ma; a.vy += uy * ma;
    b.vx -= ux * mb; b.vy -= uy * mb;
  }
  for (const n of live) {
    n.vx -= n.x * 0.0045 * alpha; n.vy -= n.y * 0.0045 * alpha;
    if (n === dragging) { n.vx = n.vy = 0; continue; }
    n.vx *= 0.82; n.vy *= 0.82;
    // Speed limit: one bad tick otherwise throws a node to infinity and the
    // auto-fit squashes everything else into a dot.
    const sp = Math.hypot(n.vx, n.vy);
    if (sp > MAXV) { n.vx = n.vx / sp * MAXV; n.vy = n.vy / sp * MAXV; }
    n.x += n.vx; n.y += n.vy;
    if (!Number.isFinite(n.x) || !Number.isFinite(n.y)) {
      n.x = (Math.random() - .5) * 400; n.y = (Math.random() - .5) * 400;
      n.vx = n.vy = 0;
    }
  }
  alpha *= 0.994;
  // Keep the graph framed while it moves; stop the moment the user takes over.
  if (!userMoved) fit();
}
const reheat = (a = 0.65) => { alpha = Math.max(alpha, a); };

/* Frame the visible nodes in the viewport — without this the layout can settle
   anywhere, including mostly off-screen. */
function fit(pad = 60) {
  const live = nodes.filter(visible);
  if (!live.length || !W) return;
  const xs = live.map(n => n.x), ys = live.map(n => n.y);
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  const y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (![x0, x1, y0, y1].every(Number.isFinite)) return;
  const k = Math.min((W - pad * 2) / Math.max(1, x1 - x0),
                     (H - pad * 2) / Math.max(1, y1 - y0));
  view.k = Math.min(2.2, Math.max(0.05, k));
  view.x = -(x0 + x1) / 2;
  view.y = -(y0 + y1) / 2;
}

/* ---- drawing ---- */
function resize() {
  dpr = Math.min(2, window.devicePixelRatio || 1);
  const r = cv.parentElement.getBoundingClientRect();
  W = r.width; H = r.height;
  cv.width = W * dpr; cv.height = H * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
const toScreen = n => ({ x: (n.x + view.x) * view.k + W / 2, y: (n.y + view.y) * view.k + H / 2 });

function famColor(n) { return css('--fam-' + n.family) || css('--fam-other'); }

function draw() {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);

  const focus = hovered || selected;
  const near = new Set();
  if (focus) {
    near.add(focus.id);
    for (const e of adj.get(focus.id)) { near.add(e.s); near.add(e.t); }
  }

  // Edges first, so nodes sit on top.
  ctx.lineWidth = Math.max(0.6, 1 * view.k);
  for (const e of edges) {
    const a = byId.get(e.s), b = byId.get(e.t);
    if (!visible(a) || !visible(b)) continue;
    const lit = focus && (e.s === focus.id || e.t === focus.id);
    ctx.strokeStyle = lit ? css('--edge-strong') : css('--edge');
    ctx.globalAlpha = focus ? (lit ? 1 : 0.22) : (e.count > 1 ? 0.95 : 0.62);
    ctx.lineWidth = Math.max(0.6, (e.count > 1 ? 2 : 1) * view.k);
    const p = toScreen(a), q = toScreen(b);
    ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke();
  }
  ctx.globalAlpha = 1;

  // Nodes: circles, or rounded squares for places/containers (secondary encoding).
  const labelled = [];
  for (const n of nodes) {
    if (!visible(n)) continue;
    const p = toScreen(n);
    if (p.x < -40 || p.x > W + 40 || p.y < -40 || p.y > H + 40) continue;
    const r = Math.max(3.5, radius(n) * view.k);
    const hit = matches(n);
    ctx.globalAlpha = focus && !near.has(n.id) ? 0.28 : 1;
    ctx.fillStyle = famColor(n);
    ctx.beginPath();
    if (n.place) {
      const s = r * 1.75;
      ctx.roundRect(p.x - s / 2, p.y - s / 2, s, s, Math.max(1, r * 0.42));
    } else {
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
    }
    ctx.fill();
    // 2px surface ring so overlapping marks stay separable.
    ctx.lineWidth = 2 * Math.min(1, view.k);
    ctx.strokeStyle = css('--surface-1');
    ctx.stroke();
    if (hit || n === selected) {
      ctx.lineWidth = 2.5; ctx.strokeStyle = css('--text-primary');
      ctx.beginPath(); ctx.arc(p.x, p.y, r + 4, 0, Math.PI * 2); ctx.stroke();
    }
    if (showLabels && (n.rank < LABEL_BUDGET || hit || near.has(n.id) || n === selected)) {
      labelled.push([n, p, r]);
    }
  }
  ctx.globalAlpha = 1;

  // Labels last, with a halo so they stay legible over marks and edges.
  // Placed greedily in importance order, skipping any that would collide with one
  // already placed — an unreadable pile of overlapping text is worse than fewer
  // labels. Hover/selection always wins its slot.
  ctx.font = '600 11.5px ui-sans-serif, -apple-system, sans-serif';
  ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
  ctx.lineJoin = 'round';
  labelled.sort((a, b) => {
    const pri = m => (m === selected || m === hovered) ? -1 : m.rank;
    return pri(a[0]) - pri(b[0]);
  });
  const placed = [];
  for (const [n, p, r] of labelled) {
    const w = ctx.measureText(n.name).width;
    const box = { x0: p.x - w / 2 - 2, x1: p.x + w / 2 + 2,
                  y0: p.y - r - 16, y1: p.y - r - 1 };
    const forced = n === selected || n === hovered;
    if (!forced && placed.some(q => box.x0 < q.x1 && box.x1 > q.x0 &&
                                    box.y0 < q.y1 && box.y1 > q.y0)) continue;
    placed.push(box);
    ctx.globalAlpha = focus && !near.has(n.id) ? 0.3 : 1;
    ctx.lineWidth = 3.5; ctx.strokeStyle = css('--surface-1');
    ctx.strokeText(n.name, p.x, p.y - r - 3);
    ctx.fillStyle = css('--text-primary');
    ctx.fillText(n.name, p.x, p.y - r - 3);
  }
  ctx.globalAlpha = 1;
}

function frame() { tick(); draw(); requestAnimationFrame(frame); }

/* ---- hit testing & interaction ---- */
function pick(mx, my) {
  let best = null, bestD = 1e9;
  for (const n of nodes) {
    if (!visible(n)) continue;
    const p = toScreen(n);
    const r = Math.max(6, radius(n) * view.k + 4);
    const d = Math.hypot(p.x - mx, p.y - my);
    if (d < r && d < bestD) { best = n; bestD = d; }
  }
  return best;
}

cv.addEventListener('mousemove', ev => {
  const r = cv.getBoundingClientRect();
  const mx = ev.clientX - r.left, my = ev.clientY - r.top;
  if (dragging) {
    userMoved = true;
    dragging.x = (mx - W / 2) / view.k - view.x;
    dragging.y = (my - H / 2) / view.k - view.y;
    reheat(0.32); return;
  }
  if (panning) {
    userMoved = true;
    view.x += (mx - panning.x) / view.k; view.y += (my - panning.y) / view.k;
    panning = { x: mx, y: my }; return;
  }
  const n = pick(mx, my);
  hovered = n;
  cv.style.cursor = n ? 'pointer' : 'grab';
  if (n) {
    tooltip.innerHTML = `<strong>${esc(n.name)}</strong><br>` +
      `<span style="color:var(--text-secondary)">${n.type} · ${n.degree} link${n.degree === 1 ? '' : 's'} · ` +
      `${n.memories} memor${n.memories === 1 ? 'y' : 'ies'}</span>`;
    tooltip.style.opacity = 1;
    tooltip.style.left = Math.min(mx + 14, W - 270) + 'px';
    tooltip.style.top = (my + 14) + 'px';
  } else { tooltip.style.opacity = 0; }
});
cv.addEventListener('mousedown', ev => {
  const r = cv.getBoundingClientRect();
  const mx = ev.clientX - r.left, my = ev.clientY - r.top;
  const n = pick(mx, my);
  if (n) { dragging = n; select(n); } else { panning = { x: mx, y: my }; }
});
window.addEventListener('mouseup', () => { dragging = null; panning = null; });
cv.addEventListener('mouseleave', () => { hovered = null; tooltip.style.opacity = 0; });
cv.addEventListener('wheel', ev => {
  ev.preventDefault();
  userMoved = true;
  const f = Math.exp(-ev.deltaY * 0.0016);
  view.k = Math.min(5, Math.max(0.12, view.k * f));
}, { passive: false });

/* ---- detail panel ---- */
const panel = document.getElementById('panel');
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function select(n) {
  selected = n;
  const facts = adj.get(n.id).slice().sort((a, b) => b.count - a.count);
  const rows = facts.map(e => {
    const out = e.s === n.id;
    const other = byId.get(out ? e.t : e.s);
    const arrow = out ? '→' : '←';
    return `<div class="fact">
      <span class="rel">${arrow} ${e.type}</span>
      <a data-goto="${esc(other.id)}">${esc(other.name)}</a>
      <span class="rel">(${other.type})</span>
      ${e.evidence.length ? `<div class="ev">“${esc(e.evidence[0])}”</div>` : ''}
      <div class="rel">${e.memory_ids.map(m => 'line ' + Number(m.slice(1))).join(', ')}${e.count > 1 ? ` · asserted ${e.count}×` : ''}</div>
    </div>`;
  }).join('');
  const props = Object.entries(n.props || {});
  panel.innerHTML = `
    <h2>${esc(n.name)}</h2>
    <div class="type">${n.type}</div>
    <dl>
      <dt>Links</dt><dd>${n.degree}</dd>
      <dt>Memories</dt><dd>${n.memories}</dd>
      <dt>Confidence</dt><dd>${n.confidence}</dd>
      ${n.aliases.length ? `<dt>Also called</dt><dd>${n.aliases.map(esc).join('; ')}</dd>` : ''}
      ${props.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc([].concat(v).join(', '))}</dd>`).join('')}
    </dl>
    <h3>Source lines</h3>
    <div class="rel">${n.memory_ids.map(m => Number(m.slice(1))).join(', ')}</div>
    <h3>${facts.length} fact${facts.length === 1 ? '' : 's'}</h3>
    ${rows || '<p class="hint">No relationships in this view.</p>'}`;
  panel.querySelectorAll('[data-goto]').forEach(a => a.onclick = () => {
    const t = byId.get(a.dataset.goto);
    if (t) { select(t); view.x = -t.x; view.y = -t.y; reheat(0.2); }
  });
}

/* ---- controls ---- */
const counts = document.getElementById('counts');
function updateCounts() {
  const nv = nodes.filter(visible).length;
  const ev = edges.filter(e => visible(byId.get(e.s)) && visible(byId.get(e.t))).length;
  counts.textContent = `${nv} entities · ${ev} relationships` +
    (typeFilter ? ` · ${focusSeedCount} ${typeFilter} + neighbours` : '') +
    (DATA.notes.total_nodes ?
      ` · top ${DATA.notes.truncated_to} of ${DATA.notes.total_nodes}` : '');
}

const legend = document.getElementById('legend');
for (const [key, spec] of Object.entries(FAMILIES)) {
  const b = document.createElement('button');
  b.type = 'button'; b.setAttribute('aria-pressed', 'true');
  b.innerHTML = `<span class="swatch" style="background:var(--fam-${key})"></span>${spec.label}`;
  b.onclick = () => {
    const on = b.getAttribute('aria-pressed') === 'true';
    b.setAttribute('aria-pressed', String(!on));
    if (on) hiddenFams.add(key); else hiddenFams.delete(key);
    updateCounts(); renderTable(); reheat(); userMoved = false;
  };
  legend.appendChild(b);
}
const shapeNote = document.createElement('span');
shapeNote.className = 'meta';
shapeNote.innerHTML = `<span class="swatch sq" style="background:var(--fam-other);display:inline-block;vertical-align:-1px"></span> = place/container`;
legend.appendChild(shapeNote);

const tf = document.getElementById('typefilter');
tf.innerHTML = '<option value="">All types</option>' +
  [...new Set(nodes.map(n => n.type))].sort()
    .map(t => `<option value="${t}">${t} (${nodes.filter(n => n.type === t).length})</option>`).join('');
tf.onchange = () => {
  typeFilter = tf.value; recomputeFocus();
  updateCounts(); renderTable(); reheat(); userMoved = false;
};

document.getElementById('search').oninput = ev => { query = ev.target.value.trim(); };
const labelBtn = document.getElementById('labels');
labelBtn.onclick = () => {
  showLabels = !showLabels;
  labelBtn.setAttribute('aria-pressed', String(showLabels));
};
document.getElementById('fit').onclick = () => { userMoved = false; fit(); };
document.getElementById('theme').onclick = () => {
  const dark = matchMedia('(prefers-color-scheme: dark)').matches;
  const cur = document.documentElement.dataset.theme || (dark ? 'dark' : 'light');
  document.documentElement.dataset.theme = cur === 'dark' ? 'light' : 'dark';
};

/* ---- table view: the required non-colour route to the same data ---- */
const tableview = document.getElementById('tableview');
const main = document.getElementById('main');
function renderTable() {
  if (!tableview.classList.contains('on')) return;
  const vis = nodes.filter(visible).sort((a, b) => b.degree - a.degree);
  const ve = edges.filter(e => visible(byId.get(e.s)) && visible(byId.get(e.t)))
                  .sort((a, b) => b.count - a.count);
  const chip = n => `<span class="chip${n.place ? ' sq' : ''}" style="background:var(--fam-${n.family})"></span>`;
  tableview.innerHTML = `
    <table><caption>Entities (${vis.length})</caption>
      <thead><tr><th>Name</th><th>Type</th><th>Links</th><th>Memories</th><th>Also called</th><th>Lines</th></tr></thead>
      <tbody>${vis.map(n => `<tr><td>${chip(n)}${esc(n.name)}</td><td>${n.type}</td>
        <td class="num">${n.degree}</td><td class="num">${n.memories}</td>
        <td>${esc(n.aliases.join('; '))}</td>
        <td class="num">${n.memory_ids.map(m => Number(m.slice(1))).join(', ')}</td></tr>`).join('')}</tbody>
    </table>
    <table><caption>Relationships (${ve.length})</caption>
      <thead><tr><th>From</th><th>Relationship</th><th>To</th><th>×</th><th>Evidence</th><th>Lines</th></tr></thead>
      <tbody>${ve.map(e => `<tr><td>${esc(byId.get(e.s).name)}</td><td>${e.type}</td>
        <td>${esc(byId.get(e.t).name)}</td><td class="num">${e.count}</td>
        <td>${esc(e.evidence[0] || '')}</td>
        <td class="num">${e.memory_ids.map(m => Number(m.slice(1))).join(', ')}</td></tr>`).join('')}</tbody>
    </table>`;
}
const tblBtn = document.getElementById('tabletoggle');
tblBtn.onclick = () => {
  const on = !tableview.classList.contains('on');
  tableview.classList.toggle('on', on);
  main.classList.toggle('tabled', on);
  tblBtn.setAttribute('aria-pressed', String(on));
  renderTable();
};

window.addEventListener("resize", () => { resize(); fit(); });
resize(); updateCounts(); frame();
</script>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="input", type=Path, default=DEFAULT_IN)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--top", type=int, default=300,
                    help="keep only the N highest-degree nodes (0 = all)")
    ap.add_argument("--min-memories", type=int, default=1,
                    help="drop entities mentioned in fewer than N memories")
    ap.add_argument("--type", nargs="+", help="keep only these entity types, plus neighbours")
    ap.add_argument("--drop", nargs="+",
                    help="hide nodes by id or name, e.g. --drop me (the author hub)")
    ap.add_argument("--hide-isolated", action="store_true",
                    help="drop nodes left with no edges after filtering")
    ap.add_argument("--title", default="LifeOS knowledge graph")
    args = ap.parse_args()

    if not args.input.exists():
        raise SystemExit(f"no graph at {args.input} — run kg/merge.py first")
    graph = json.loads(args.input.read_text())
    nodes, edges, notes = select(graph, args)
    if not nodes:
        raise SystemExit("filters removed every node — loosen them")

    payload = json.dumps({"nodes": nodes, "edges": edges, "notes": notes},
                         ensure_ascii=False, separators=(",", ":"))
    families = json.dumps({k: {"label": v["label"]} for k, v in FAMILIES.items()},
                          ensure_ascii=False)
    html = (TEMPLATE
            .replace("__DATA__", payload.replace("</", "<\\/"))
            .replace("__FAMILIES__", families)
            .replace("__TITLE__", args.title))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html)

    fam_counts = Counter(n["family"] for n in nodes)
    print(f"wrote {args.out}  ({len(nodes)} nodes, {len(edges)} edges, "
          f"{args.out.stat().st_size // 1024} KB)")
    print(f"  families: {dict(fam_counts)}")
    if notes.get("truncated_to"):
        print(f"  showing top {notes['truncated_to']} of {notes['total_nodes']} nodes "
              f"— raise with --top")
    if notes.get("dropped"):
        print(f"  dropped: {', '.join(notes['dropped'])}")
    print(f"  open it:  open {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
