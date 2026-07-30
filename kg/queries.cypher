// Query cookbook for the LifeOS knowledge graph.
// Every node carries :Entity plus its type label, so you can query broadly
// (:Entity) or narrowly (:DOCUMENT). Every relationship carries `evidence`,
// `memory_ids` and `confidence`, so any answer can be traced back to the
// memories it came from.

// --- 1. "Where is my passport?" — the core retrieval question ---------------
// Returns a HISTORY, not a current location: this corpus records the passport in
// 12+ containers over time and carries no timestamps. Do NOT rank these by
// max(memory_ids) — the dataset is not in chronological order (Bruno's insurance is
// renewed at line 1219, he is adopted at 1285), so line number is not a clock.
MATCH path = (d:DOCUMENT {name: 'Passport'})-[:STORED_IN|IS_LOCATED_IN*1..4]->(place)
RETURN [n IN nodes(path) | n.name] AS chain,
       [r IN relationships(path) | r.evidence] AS evidence;

// Anything stored anywhere, with the container chain.
MATCH (thing)-[s:STORED_IN]->(container)
OPTIONAL MATCH (container)-[:IS_LOCATED_IN*1..3]->(place)
RETURN thing.name, thing.type, container.name,
       collect(DISTINCT place.name) AS located_in, s.evidence, s.memory_ids
ORDER BY thing.type, thing.name;

// --- 2. What lives in one container ----------------------------------------
MATCH (thing)-[:STORED_IN]->(c {name: 'Green File Folder'})
RETURN c.name AS container, collect(thing.name) AS contents;

// Containers ranked by how much depends on them.
MATCH (thing)-[:STORED_IN]->(c)
RETURN c.name, c.type, count(thing) AS items, collect(thing.name) AS contents
ORDER BY items DESC;

// --- 3. Money: what am I paying, and to whom? ------------------------------
MATCH (me:PERSON {name: 'Me'})-[p:PAYS]->(x)
RETURN x.name, x.type, p.p_amount AS amount, p.count AS times_recorded,
       p.memory_ids, p.evidence
ORDER BY p.count DESC;

// Every financial object and the institution behind it.
MATCH (acct)-[:BELONGS_TO]->(b:BANK)
RETURN b.name AS bank, collect({name: acct.name, type: acct.type}) AS holdings;

// Recurring commitments in one view.
MATCH (me:PERSON {name: 'Me'})-[r:HAS_SUBSCRIPTION|HAS_POLICY|INVESTED_IN]->(x)
RETURN type(r) AS commitment, x.name, x.type, r.p_status AS status,
       x.p_amount AS amount, x.p_premium AS premium
ORDER BY commitment, x.name;

// --- 4. People and how they connect ---------------------------------------
MATCH (p:PERSON)-[r]-(other:PERSON)
WHERE p.name = 'Me' AND other.name <> 'Me'
RETURN other.name, collect(DISTINCT type(r)) AS relationships,
       collect(DISTINCT r.p_relation) AS stated_relation, other.memory_count
ORDER BY other.memory_count DESC;

// Everything one person touches.
MATCH (p:PERSON {name: 'Meghana'})-[r]-(x)
RETURN type(r) AS rel, x.name, x.type, r.evidence, r.memory_ids;

// --- 5. Timeline: what has a date attached ---------------------------------
MATCH (e)-[r:RELATED_TO]->(d:DATE)
RETURN d.name AS date, e.name AS what, e.type, r.memory_ids
ORDER BY d.name;

// --- 6. Provenance: pull the memories behind an answer ---------------------
// memory_ids are `m<line>` — m00046 is line 46 of lifeos_dataset.txt:
//   sed -n '46p' lifeos_dataset.txt
MATCH (a)-[r]->(b)
WHERE 'm00006' IN r.memory_ids
RETURN a.name, type(r), b.name, r.evidence;

// --- 7. Quality checks ----------------------------------------------------
// Facts asserted by several independent memories are the ones to trust most.
MATCH (a)-[r]->(b)
WHERE r.count > 1
RETURN a.name, type(r), b.name, r.count, r.memory_ids
ORDER BY r.count DESC;

// Weakly supported edges — candidates for review or a confidence cutoff.
MATCH (a)-[r]->(b)
WHERE r.confidence < 0.8
RETURN a.name, type(r), b.name, r.confidence, r.evidence
ORDER BY r.confidence;

// Possible duplicate nodes that normalization did not catch (shared prefix).
MATCH (a:Entity), (b:Entity)
WHERE a.id < b.id AND a.type = b.type
  AND (toLower(a.name) STARTS WITH toLower(b.name)
       OR toLower(b.name) STARTS WITH toLower(a.name))
RETURN a.name, b.name, a.type;

// Hubs — highest-degree nodes.
MATCH (n:Entity)
RETURN n.name, n.type, n.memory_count, count { (n)--() } AS degree
ORDER BY degree DESC LIMIT 25;

// --- 8. Full-text-ish search over names and aliases -----------------------
MATCH (n:Entity)
WHERE toLower(n.name) CONTAINS 'insurance'
   OR any(a IN n.aliases WHERE toLower(a) CONTAINS 'insurance')
RETURN n.name, n.type, n.aliases, n.memory_count;
