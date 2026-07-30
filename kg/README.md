# LifeOS knowledge graph

Turns `lifeos_dataset.txt` (2,880 one-line personal memories) into a Neo4j graph,
using the extraction system prompt in [`system_prompt.txt`](system_prompt.txt)
verbatim.

```
lifeos_dataset.txt
      │  extract.py      one Azure OpenAI call per memory, strict JSON schema
      ▼
out/extractions.jsonl    one graph per memory, local ids (E1, E2…), resumable cache
      │  merge.py        entity resolution across memories + provenance
      ▼
out/graph.json           global nodes and edges
      │  to_neo4j.py
      ▼
out/graph.cypher         idempotent MERGE script  (or load over Bolt directly)
```

## Quick start

Dependencies live in a project venv at `.venv/`, never system-wide. It is already
created with `openai` and `tiktoken` installed; to rebuild it from scratch:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r kg/requirements.txt
```

Then, from the repo root:

```bash
export AZURE_OPENAI_ENDPOINT="https://<resource>.openai.azure.com"
export AZURE_OPENAI_API_KEY="..."
export AZURE_OPENAI_DEPLOYMENT="gpt-4.1"        # your deployment name

.venv/bin/python kg/extract.py --estimate --addendum   # cost projection, no API calls
.venv/bin/python kg/extract.py --limit 50 --addendum   # smoke-test on 50 memories
.venv/bin/python kg/stats.py --extractions kg/out/extractions.jsonl
.venv/bin/python kg/extract.py --addendum              # full corpus (resumes)
.venv/bin/python kg/merge.py
.venv/bin/python kg/to_neo4j.py
cypher-shell -u neo4j -p <password> -f kg/out/graph.cypher
```

`source .venv/bin/activate` first if you would rather type plain `python`. Nothing
in the pipeline imports anything outside the standard library except `openai`,
`tiktoken`, and (optionally) `neo4j`.

### Measured on the real run

The full corpus has been extracted once, on a **`gpt-4o`** deployment:

| | |
|---|---|
| Memories extracted | 2,837 of 2,880 (43 retryable failures) |
| Prompt tokens | 4,052,362 — **90% served from cache** |
| Completion tokens | 416,164 |
| Approx. cost | **≈$9.70** (gpt-4o list, cached input at half rate) |
| Graph produced | 1,083 nodes, 2,197 relationships |

The 90% cache hit rate is worth noting: at ~1,400 prompt tokens per call the request
clears Azure's 1,024-token prompt-caching threshold, so the identical system prompt
is cached across calls rather than re-billed. Estimates from `--estimate` are
therefore pessimistic — it does not model caching.

Finish the last few with:

```bash
.venv/bin/python kg/extract.py --retry-errors --addendum
```

The 43 failures are almost all `invalid_schema`: the model referenced a
relationship endpoint by *name* (`"source": "Me"`) instead of by the entity id it
declared. Structured Outputs cannot catch that — it constrains the field's type,
not whether the string matches a declared id — so `schema.validate` rejects the
record and a retry usually fixes it.

## What is in here

| File | Role |
|---|---|
| `system_prompt.txt` | Your extraction prompt, unmodified. |
| `prompt_addendum.txt` | Rules 16–20 for gaps in the original prompt (see below). Opt in with `--addendum`. |
| `schema.py` | Allowed types, the strict JSON schema, validation, name normalization. |
| `extract.py` | Azure OpenAI driver: concurrent, resumable, validating. |
| `merge.py` | Cross-memory entity resolution → `graph.json`. |
| `to_neo4j.py` | `graph.json` → `graph.cypher`, or a direct Bolt load. |
| `stats.py` | Coverage and quality report. |
| `viz.py` | `graph.json` → a self-contained interactive `graph.html`. |
| `queries.cypher` | Query cookbook: "where is my passport", money, people, provenance, quality checks. |
| `eval/gold.jsonl` | 64 hand-extracted memories — a reference for output shape and a regression fixture. |

## Two decisions the prompt does not cover

Both surfaced immediately on real data, and both change the graph substantially.
They are in `prompt_addendum.txt` rather than in `system_prompt.txt` so your prompt
stays exactly as you wrote it; `--addendum` appends them.

**1. The author has no entity.** Most memories are first-person — *"Bought an air
fryer"*, *"My PAN card is kept in..."*. Rule 4 says never invent entities, so a
literal reading yields no subject for `OWNS` / `PAYS` / `PURCHASED`, and roughly
half the corpus produces entities with no relationships between them. Worse, left
unspecified the model will invent a different subject each time (`Me`, `I`, `User`,
`Self`, `Narrator`), which fragments the single most connected node in the graph.
Rule 16 pins it to one `PERSON` named `Me`. In the 64-memory sample this node has
60 mentions and a degree of 69 out of 146 total edges — remove it and the graph
loses most of its structure.

**2. Amounts and relative dates.** *"paid the water bill 3,100"* can be read as two
entities or as one entity with an `amount` property; *"tonight"* can be read as a
`DATE`. Rules 17–18 keep amounts and unresolvable relative dates as properties, so
`Water Bill` stays one node across the 14 memories that mention it instead of
splintering into one node per amount.

If you disagree with either, drop `--addendum` and the prompt runs exactly as
written.

## How cross-memory merging works

Each extraction is scoped to one memory, so ids are local and `Passport` in memory
46 is unrelated to `my passport` in memory 52. `merge.py` resolves them:

1. **Canonical name** — strip determiners and possessives (`my`, `the`, `teh`),
   normalize whitespace and casing, then apply a corpus alias table
   (`hdfc` / `hdfc bank` → `HDFC Bank`, `aadhaar copy` → `Aadhaar Card`,
   `FD` → `Fixed Deposit`). This is rule 7, extended to the variants that actually
   occur in the data.
2. **Type reconciliation** — the same name can arrive typed differently across
   memories (`Mysore` as `CITY` and as `LOCATION`). The winner is decided by vote,
   with ties broken toward the more specific type. All votes are kept on the node
   as `type_votes` so the decision is auditable.
3. **Edge deduplication** — `(source, type, target)` triples collapse into one
   relationship carrying `count`, every contributing `memory_ids`, and up to five
   distinct `evidence` spans. `count > 1` means several independent memories
   asserted the same fact, which is the strongest confidence signal in the graph.

Self-loops created by step 1 collapsing two endpoints onto one node are dropped and
counted in `stats.dropped`.

## Graph shape in Neo4j

Every node gets `:Entity` plus its type label, so you can query across everything
or by kind:

```cypher
MATCH (d:DOCUMENT)-[r:STORED_IN]->(c) RETURN d.name, c.name, r.evidence
```

Node properties: `id`, `name`, `type`, `aliases`, `mentions`, `memory_count`,
`memory_ids`, `confidence`, plus any extracted attributes prefixed `p_`
(`p_amount`, `p_status`) so model-supplied keys can never collide with the
pipeline's own fields.

Relationship properties: `count`, `memory_count`, `memory_ids`, `evidence`,
`confidence`, `confidence_mean`, plus `p_*`.

`memory_ids` are `m<line number>`, so any claim traces back to its source line:

```bash
sed -n '46p' lifeos_dataset.txt
```

The generated script is `MERGE`-based and safe to re-run; labels and relationship
types are written literally (Cypher cannot parameterize them) while row data stays
parameterized.

## Visualizing it

Two routes, depending on whether Neo4j is running.

**Without Neo4j — `viz.py`.** Renders `graph.json` into one self-contained HTML file:
no CDN, no server, no dependencies. Open it, or send it to someone.

```bash
.venv/bin/python kg/viz.py                          # top 300 nodes by degree
.venv/bin/python kg/viz.py --top 1000               # more of the graph
.venv/bin/python kg/viz.py --min-memories 2         # only entities in 2+ memories
.venv/bin/python kg/viz.py --type DOCUMENT ITEM     # one slice, plus neighbours
.venv/bin/python kg/viz.py --drop me                # hide the author hub
open kg/out/graph.html
```

Click a node for its facts, aliases, source line numbers, and the evidence span
behind every edge; neighbours stay lit while everything else dims. Search matches
names and aliases, the dropdown facets by exact entity type (keeping neighbours, or
you would see nodes with no edges), **Table** gives the same data as two sortable
tables, and there is a light/dark toggle. Thicker edges are facts more than one
memory asserted.

**Filtering is not optional at full scale.** The real graph is 1,083 nodes and 2,197
edges; rendering even 400 of them is a hairball, because the `Me` node alone has 703
edges and pulls everything into one ball. The view that actually reads:

```bash
.venv/bin/python kg/viz.py --drop me --min-memories 3 --hide-isolated \
  --out kg/out/graph-focused.html
```

Dropping the author hub and the once-mentioned long tail leaves the structure
visible: documents and their containers cluster on one side (Passport, PAN Card, Car
RC around Green File Folder, Study Table Drawer, Bank Locker, Suitcase), recurring
money in another (Credit Card Bill, Electricity Bill, Autopay, AMC), and the people
(Meghana, Aarav, Bruno) each with their own neighbourhood. Cloud Storage sits in the
middle as the largest non-author hub, at 121 memories.

Colour encodes **four coarse families** (people, documents, money, everything else),
not the 39 entity types. That is a deliberate limit: a node-link diagram places
arbitrary colour pairs next to each other, and only three categorical hues clear an
all-pairs colourblind-separation check in both light and dark mode. Exact types come
from labels, the type filter, and the detail panel. Places and containers are drawn
as rounded squares — secondary encoding, so the "where is it" nodes stay
distinguishable without spending a fourth hue.

**With Neo4j — the browser.** Once the graph is loaded, Neo4j Browser
(`http://localhost:7474`) renders any query's result as a graph. Start from
[`queries.cypher`](queries.cypher) — every query there returns something worth
looking at.

Install on macOS via Homebrew (this machine has no Docker and no Java runtime;
the formula pulls `cypher-shell` and `openjdk@21` as dependencies, so both are
handled):

```bash
brew install neo4j
neo4j-admin dbms set-initial-password password   # before first start
brew services start neo4j                        # or: neo4j console
```

Then load the graph — either the generated script:

```bash
cypher-shell -a bolt://localhost:7687 -u neo4j -p password -f kg/out/graph.cypher
```

…or over Bolt with the driver, which passes rows as real parameters instead of
inlined literals and prints a node/relationship count to confirm:

```bash
.venv/bin/python kg/to_neo4j.py --bolt bolt://localhost:7687 --password password
```

## Reliability notes

- **Structured Outputs** (`--response-format json_schema`, the default) makes rules
  8–13 decode-time constraints rather than instructions: an out-of-vocabulary entity
  type or a lowercase relationship name cannot be produced. Azure Structured Outputs
  forbids free-form objects, so the `properties` bag travels as `[{key, value}]`
  pairs and is folded back into a dict by `schema.normalize_payload` — invisible
  downstream. Use `--response-format json_object` for deployments or API versions
  without Structured Outputs; `schema.validate` is then the only guard, and
  `--retry-errors` mops up rejects.
- **Rule 15 (verbatim evidence)** is checked but is a *warning*, not a rejection —
  models paraphrase, and dropping an otherwise good extraction over that loses more
  than it gains. `stats.py` reports the rate. Flip `strict_evidence=True` in
  `schema.validate` to make it fatal.
- **Resumability** — `extract.py` skips memories already in the JSONL cache, so an
  interrupted run continues where it stopped. `--retry-errors` re-runs only failed
  records.
- **Throughput** — `--workers 8` by default. Raise it only as far as your Azure TPM
  quota allows; 429s are retried with backoff honouring `Retry-After`.

## Known limitations

- Entity resolution is **surface-form based**. `Green File Folder` and `Green Folder`
  merge because they are in the alias table; `Drawer` vs `Study Table Drawer` do not,
  because they may genuinely be different drawers. Extend `schema.ALIASES` as you
  find real cases — the `queries.cypher` duplicate-detection query is there to find
  them.
- **"Where is it *now*" is not answerable from this dataset.** The graph records
  every assertion faithfully, which for `Passport` means 12+ different containers —
  steel almirah top drawer, bank locker, blue folder, office drawer, study table
  drawer, suitcase, wardrobe top shelf, `cloud > Important Docs`. Each is correct
  for the memory it came from ("Moved the passport to the bank locker"), and nothing
  in the data says which came last.

  Line number is **not** a usable clock — the corpus is not chronological. Bruno's
  pet insurance is renewed at line 1219 but he is adopted at 1285; the wedding
  anniversary lands at 516 while the proposal is at 785. So ordering by
  `max(memory_ids)` produces a confident-looking answer with no basis. Resolving
  current state needs a real per-memory timestamp at ingestion; the in-text dates
  ("Happened in November") carry no year and cannot substitute. Until then, treat
  multi-location results as a history, and use `r.count` — how many independent
  memories assert a fact — as the confidence signal, since that does not depend on
  order.
- `RELATED_TO` is the single largest relationship type. It is the allowed list's
  catch-all, and the prompt offers no better fit for things like "watched a film" or
  "screenshot kept for this bill". If those matter, the fix is to add specific types
  to the allowed list rather than to prompt harder.
