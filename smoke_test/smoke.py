"""Relate persistent-store smoke test.

Every phase runs in a *separate Python process* so a pass proves the data came
back from disk, not from a live in-memory object.

Phases
  write     open ./data/smoke.rl (single file) + ./data/smoke_dir (JSON-codec
            directory store), create constraint, full-text + vector index,
            a small Graph-RAG provenance graph, then close.
  reload    reopen both stores READ-ONLY in a fresh process; check counts,
            constraint/index catalog, multi-hop provenance query, BM25 SEARCH,
            vector SEARCH, and that a write is rejected.
  crash     open writable, commit one statement, then os._exit(1) without
            close(); a fresh process must see the committed fact (WAL replay).
  lock      while a writer holds smoke.rl, a second writer must fail
            (storage locked) instead of corrupting it.

Run: ./run_smoke.sh   (wraps this script + CLI cross-checks)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import relate

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
RL = os.path.join(DATA, "smoke.rl")
DIR = os.path.join(DATA, "smoke_dir")

SEED = """
CREATE (d1:Document {id: 'doc-osha-1910-147', title: 'Control of hazardous energy (lockout/tagout)'}),
       (d2:Document {id: 'doc-incident-2026-04', title: 'Press line incident report'}),
       (c1:Chunk {id: 'c1', text: 'Each energy source must be isolated and locked out before servicing the press.', embedding: vector([0.9, 0.1, 0.1], 3, FLOAT32)}),
       (c2:Chunk {id: 'c2', text: 'Lockout devices must be applied by each authorized employee.', embedding: vector([0.8, 0.2, 0.1], 3, FLOAT32)}),
       (c3:Chunk {id: 'c3', text: 'The operator reached into the press while the hydraulic line was still pressurized.', embedding: vector([0.2, 0.9, 0.1], 3, FLOAT32)}),
       (e1:Entity {name: 'hydraulic press'}),
       (e2:Entity {name: 'lockout device'}),
       (cl:Claim {id: 'claim-1', text: 'Servicing the press requires isolating hydraulic energy.', status: 'supported'}),
       (c1)-[:PART_OF]->(d1), (c2)-[:PART_OF]->(d1), (c3)-[:PART_OF]->(d2),
       (c1)-[:MENTIONS]->(e1), (c2)-[:MENTIONS]->(e2), (c3)-[:MENTIONS]->(e1),
       (cl)-[:SUPPORTED_BY {quote_start: 0, quote_end: 40}]->(c1),
       (cl)-[:ABOUT]->(e1)
"""

DDL = [
    "CREATE CONSTRAINT chunk_id IF NOT EXISTS FOR (c:Chunk) REQUIRE c.id IS UNIQUE",
    "CREATE FULLTEXT INDEX chunk_text IF NOT EXISTS FOR (c:Chunk) ON EACH [c.text]",
    "CREATE VECTOR INDEX chunk_vec IF NOT EXISTS FOR (c:Chunk) ON (c.embedding) "
    "OPTIONS {indexConfig: {`vector.dimensions`: 3, `vector.similarity_function`: 'cosine'}}",
]

EXPECT = {"nodes": 8, "rels": 8}

results: list[dict] = []


def check(name: str, ok: bool, detail=None):
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + ("" if detail is None else f"  -> {detail}"))


def counts(conn):
    n = conn.execute("MATCH (n) RETURN count(n) AS n").single()["n"]
    r = conn.execute("MATCH ()-[r]->() RETURN count(r) AS n").single()["n"]
    return n, r


def phase_write():
    os.makedirs(DATA, exist_ok=True)
    for path in (RL, DIR):
        if path == DIR:
            os.environ["RELATE_SNAPSHOT_FORMAT"] = "json"
        with relate.connect(path) as conn:
            for ddl in DDL:
                conn.execute(ddl)
            if counts(conn)[0] == 0:
                conn.execute(SEED)
            n, r = counts(conn)
            check(f"write:{os.path.basename(path)} counts", (n, r) == (EXPECT["nodes"], EXPECT["rels"]), [n, r])
        os.environ.pop("RELATE_SNAPSHOT_FORMAT", None)
    check("write:.rl file exists on disk", os.path.isfile(RL), os.path.getsize(RL) if os.path.exists(RL) else None)
    check("write:dir store has graph.json", os.path.isfile(os.path.join(DIR, "graph.json")),
          sorted(os.listdir(DIR)) if os.path.isdir(DIR) else None)


def phase_reload():
    for path in (RL, DIR):
        tag = os.path.basename(path)
        conn = relate.connect(path, read_only=True)
        n, r = counts(conn)
        check(f"reload:{tag} counts from disk", (n, r) == (EXPECT["nodes"], EXPECT["rels"]), [n, r])

        cons = [row["name"] for row in conn.execute("SHOW CONSTRAINTS YIELD name RETURN name")]
        idx = sorted(row["name"] for row in conn.execute("SHOW INDEXES YIELD name RETURN name"))
        check(f"reload:{tag} constraint persisted", "chunk_id" in cons, cons)
        check(f"reload:{tag} indexes persisted", {"chunk_text", "chunk_vec"} <= set(idx), idx)

        prov = conn.execute(
            "MATCH (cl:Claim {id: $id})-[s:SUPPORTED_BY]->(c:Chunk)-[:PART_OF]->(d:Document) "
            "MATCH (cl)-[:ABOUT]->(e:Entity)<-[:MENTIONS]-(other:Chunk)-[:PART_OF]->(d2:Document) "
            "WHERE other <> c "
            "RETURN d.id AS source, s.quote_end AS qe, collect(DISTINCT d2.id) AS related LIMIT 5",
            {"id": "claim-1"},
        ).single()
        check(f"reload:{tag} multi-hop provenance", prov["source"] == "doc-osha-1910-147"
              and prov["related"] == ["doc-incident-2026-04"], dict(prov))

        ft = [row["id"] for row in conn.execute(
            "MATCH (c:Chunk) SEARCH c IN (FULLTEXT INDEX chunk_text FOR $q LIMIT 3) SCORE AS s "
            "RETURN c.id AS id ORDER BY s DESC, id", {"q": "lockout"})]
        check(f"reload:{tag} BM25 SEARCH after reload", ft[:1] == ["c2"] or "c2" in ft, ft)

        vec = [row["id"] for row in conn.execute(
            "MATCH (c:Chunk) SEARCH c IN (VECTOR INDEX chunk_vec FOR $v LIMIT 1) SCORE AS s "
            "RETURN c.id AS id", {"v": [0.1, 0.95, 0.1]})]
        check(f"reload:{tag} vector SEARCH after reload", vec == ["c3"], vec)

        try:
            conn.execute("CREATE (:Bogus)")
            check(f"reload:{tag} read-only rejects write", False, "write succeeded")
        except relate.Error as e:
            check(f"reload:{tag} read-only rejects write", True, type(e).__name__)
        conn.close()


def phase_crash_child():
    conn = relate.connect(RL)
    conn.execute("MERGE (:Claim {id: 'claim-crash', text: 'written before hard exit', status: 'pending'})")
    sys.stdout.flush()
    os._exit(1)  # no close(), no checkpoint


def phase_crash():
    rc = subprocess.run([sys.executable, __file__, "_crash_child"]).returncode
    check("crash:child hard-exited without close()", rc == 1, rc)
    with relate.connect(RL, read_only=True) as conn:
        got = conn.execute("MATCH (c:Claim {id: 'claim-crash'}) RETURN count(c) AS n").single()["n"]
    check("crash:committed fact survived (WAL replay)", got == 1, got)
    with relate.connect(RL) as conn:  # clean up so reload counts stay stable
        conn.execute("MATCH (c:Claim {id: 'claim-crash'}) DETACH DELETE c")


def phase_lock():
    holder = subprocess.Popen([sys.executable, "-c",
        f"import relate,time; c=relate.connect({RL!r}); print('held', flush=True); time.sleep(4); c.close()"],
        stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    try:
        relate.connect(RL)
        check("lock:second writer refused", False, "opened")
    except relate.Error as e:
        check("lock:second writer refused", "lock" in str(e).lower(), str(e)[:120])
    holder.wait()


def main():
    phase = sys.argv[1]
    if phase == "_crash_child":
        return phase_crash_child()
    t0 = time.perf_counter()
    {"write": phase_write, "reload": phase_reload, "crash": phase_crash, "lock": phase_lock}[phase]()
    out = os.path.join(DATA, f"result_{phase}.json")
    with open(out, "w") as f:
        json.dump({"phase": phase, "relate": relate.__version__, "ms": round((time.perf_counter() - t0) * 1000, 1),
                   "results": results}, f, indent=2, default=str)
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
