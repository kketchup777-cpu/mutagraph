"""The persistent Relate ledger (§5.5).

A run writes a **fresh JSON-codec directory store**. The choice is deliberate:
``graph.json`` is plain JSON with no binary envelope, so a diff tool can read it
and a reviewer can see which mutants changed class between two runs. (The file
is one compact document rather than one line per node, so read the diff with a
JSON-aware tool; ``mutagraph survivors --json`` is the convenience path.)

Schema::

    (:Run {id, relate_version, checks_sha256, store_hash, created})
    (:Mutant {id, op, class, equivalent, spec_json})-[:IN_RUN]->(:Run)
    (:Mutant)-[:KILLED_BY {before_json, after_json}]->(:Check {id, suite, clause})
    (:Check)-[:READS]->(:Footprint {key})
    (:Mutant)-[:TOUCHES]->(:Footprint {key})
    (:Check)-[:CITES]->(:Clause {uid})

The coverage question is then a plain graph query, which is the whole point:

    MATCH (m:Mutant)
    WHERE m.class STARTS WITH 'SURVIVED'
      AND NOT EXISTS { (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) }
    RETURN count(m)

That count must equal the report's ``SURVIVED_UNGUARDED`` count. Note the
asymmetry that makes the query correct: a survivor's touches are written for
every footprint key it disturbed, and a check's ``READS`` edge exists for every
declared key — a partial write on either side would silently break the
invariant, so both sides are written from one place and asserted in tests.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import shutil

import relate

from .classify import CheckSuite

__all__ = [
    "COVERAGE_QUERY",
    "SURVIVORS_QUERY",
    "UNGUARDED_QUERY",
    "LedgerError",
    "coverage_rows",
    "explain_mutant",
    "open_ledger",
    "survivor_rows",
    "descriptive_keys",
    "unguarded_count",
    "write_ledger",
]

#: The invariant query from §5.5, verbatim in intent.
UNGUARDED_QUERY = (
    "MATCH (m:Mutant) WHERE m.class STARTS WITH 'SURVIVED' "
    "AND NOT EXISTS { (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) } "
    "RETURN count(m) AS n"
)

SURVIVORS_QUERY = (
    "MATCH (m:Mutant) WHERE m.class STARTS WITH 'SURVIVED' "
    "OPTIONAL MATCH (m)-[:TOUCHES]->(t:Footprint) "
    "OPTIONAL MATCH (m)-[:TOUCHES]->(t2:Footprint)<-[:READS]-(c:Check) "
    "RETURN m.id AS id, m.op AS op, m.class AS class, m.equivalent AS equivalent, "
    "collect(DISTINCT t.key) AS touches, collect(DISTINCT c.id) AS readers "
    "ORDER BY id"
)

COVERAGE_QUERY = (
    "MATCH (c:Check)-[:READS]->(f:Footprint) "
    "OPTIONAL MATCH (m:Mutant)-[:TOUCHES]->(f) "
    "WITH f.key AS footprint, collect(DISTINCT c.id) AS checks, "
    "sum(CASE WHEN m.class = 'KILLED' THEN 1 ELSE 0 END) AS killed, "
    "count(DISTINCT m) AS mutants "
    "RETURN footprint, checks, killed, mutants ORDER BY footprint"
)


class LedgerError(RuntimeError):
    """The ledger could not be written or read back."""


def _batch(conn, cypher: str, rows: list[dict], chunk: int = 400) -> None:
    """``UNWIND $rows`` in chunks so a 500-mutant run stays a few statements."""
    for start in range(0, len(rows), chunk):
        conn.execute(cypher, {"rows": rows[start : start + chunk]})


def _created_timestamp() -> str:
    """The ``created`` stamp for a run, honouring ``SOURCE_DATE_EPOCH``.

    Wall-clock by default. A caller that needs a *byte-stable* ledger -- a committed
    sample, a reproducible artefact, a test that compares two runs -- can set
    ``SOURCE_DATE_EPOCH`` (the same variable reproducible-build tooling uses) and get
    the same stamp every time. Without it, two identical runs differ by one field.
    """
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        try:
            moment = _dt.datetime.fromtimestamp(int(epoch), _dt.UTC)
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise LedgerError(
                f"SOURCE_DATE_EPOCH must be an integer Unix timestamp, got {epoch!r}"
            ) from exc
        return moment.replace(microsecond=0).isoformat()
    return _dt.datetime.now(_dt.UTC).replace(microsecond=0).isoformat()


def write_ledger(path: str, campaign) -> str:
    """Create ``path`` fresh and write one campaign into it.

    An existing ledger directory is replaced: a ledger describes *one* run, and
    silently appending a second campaign to the same graph would make the
    unguarded query meaningless.
    """
    path = os.path.abspath(path)
    if os.path.exists(path):
        if os.path.isdir(path):
            entries = set(os.listdir(path))
            if entries:
                # Only ever replace something that is unambiguously a ledger.
                # Deleting an arbitrary directory because a flag said "fresh"
                # is the kind of convenience that costs someone their data.
                looks_like_ledger = bool(
                    entries & {"graph.json", "mutagraph.json", "MANIFEST.json"}
                ) or (path.rstrip(os.sep).endswith(".mutagraph"))
                if not looks_like_ledger:
                    raise LedgerError(
                        f"refusing to overwrite {path}: it exists, is not empty, and does not "
                        f"look like a Relate ledger (found {sorted(entries)[:6]})"
                    )
                shutil.rmtree(path)
        else:
            os.remove(path)
    os.makedirs(path, exist_ok=True)

    suite: CheckSuite = campaign.suite
    created = _created_timestamp()

    previous = os.environ.get("RELATE_SNAPSHOT_FORMAT")
    os.environ["RELATE_SNAPSHOT_FORMAT"] = "json"
    try:
        conn = relate.connect(path)
        try:
            conn.execute(
                "CREATE (:Run {id: $id, relate_version: $rv, checks_sha256: $cs, "
                "store_hash: $sh, created: $created, mutants: $n, "
                "descriptive: $descriptive})",
                {
                    "id": campaign.run_id,
                    "rv": campaign.relate_version,
                    "cs": campaign.checks_sha256,
                    "sh": campaign.store_hash,
                    "created": created,
                    "n": len(campaign.mutants),
                    # Recorded so `survivors` can tell a real blind spot from a
                    # footprint the suite declares unread on purpose, without
                    # needing the checks file again.
                    "descriptive": list(campaign.suite.descriptive),
                },
            )

            checks = [
                {
                    "id": c.id,
                    "suite": c.suite,
                    "clause": c.clause,
                    "cypher": c.cypher,
                    "reads": list(c.reads),
                }
                for c in suite
            ]
            _batch(
                conn,
                "UNWIND $rows AS row CREATE (:Check {id: row.id, suite: row.suite, "
                "clause: row.clause, cypher: row.cypher})",
                checks,
            )
            _batch(
                conn,
                "UNWIND $rows AS row MATCH (c:Check {id: row.id}) "
                "MERGE (f:Footprint {key: row.key}) MERGE (c)-[:READS]->(f)",
                [
                    {"id": c["id"], "key": key}
                    for c in checks
                    for key in c["reads"]
                ],
            )
            # The `descriptive` declaration belongs in the graph, not only in the
            # checks file: the CLI counts a survivor there as "intentionally unread",
            # and a reader querying the ledger must be able to apply the same rule or
            # the query cannot reproduce the number the tool prints.
            _batch(
                conn,
                "UNWIND $rows AS row MERGE (f:Footprint {key: row.key}) "
                "SET f.descriptive = true",
                [{"key": key} for key in sorted(set(suite.descriptive))],
            )
            _batch(
                conn,
                "UNWIND $rows AS row MATCH (c:Check {id: row.id}), (cl:Clause {uid: row.clause}) "
                "MERGE (c)-[:CITES]->(cl)",
                [{"id": c["id"], "clause": c["clause"]} for c in checks if c["clause"]],
            )

            _batch(
                conn,
                "UNWIND $rows AS row CREATE (m:Mutant {id: row.id, op: row.op, "
                "class: row.class, equivalent: row.equivalent, spec_json: row.spec_json, "
                "target: row.target})",
                [
                    {
                        "id": m.id,
                        "op": m.op,
                        "class": m.cls,
                        "equivalent": m.equivalent,
                        "spec_json": json.dumps(m.spec, sort_keys=True),
                        "target": m.target,
                    }
                    for m in campaign.mutants
                ],
            )
            _batch(
                conn,
                "UNWIND $rows AS row MATCH (m:Mutant {id: row.id}), (r:Run {id: row.run}) "
                "MERGE (m)-[:IN_RUN]->(r)",
                [{"id": m.id, "run": campaign.run_id} for m in campaign.mutants],
            )
            # The relation carries the before/after rows, so `explain` is a pure
            # ledger read and the evidence for a kill travels with the kill.
            _batch(
                conn,
                "UNWIND $rows AS row MATCH (m:Mutant {id: row.id}), (c:Check {id: row.check}) "
                "MERGE (m)-[k:KILLED_BY]->(c) "
                "SET k.before_json = row.before_json, k.after_json = row.after_json",
                [
                    {
                        "id": m.id,
                        "check": cid,
                        "before_json": json.dumps(
                            (m.transitions.get(cid) or [[], []])[0], ensure_ascii=False
                        ),
                        "after_json": json.dumps(
                            (m.transitions.get(cid) or [[], []])[1], ensure_ascii=False
                        ),
                    }
                    for m in campaign.mutants
                    for cid in m.killed_by
                ],
            )
            _batch(
                conn,
                "UNWIND $rows AS row MATCH (m:Mutant {id: row.id}) "
                "MERGE (f:Footprint {key: row.key}) MERGE (m)-[:TOUCHES]->(f)",
                [
                    {"id": m.id, "key": key}
                    for m in campaign.mutants
                    for key in m.touches
                ],
            )
        finally:
            conn.close()
    except Exception as exc:
        raise LedgerError(f"writing ledger {path} failed: {type(exc).__name__}: {exc}") from exc
    finally:
        if previous is None:
            os.environ.pop("RELATE_SNAPSHOT_FORMAT", None)
        else:
            os.environ["RELATE_SNAPSHOT_FORMAT"] = previous

    if not os.path.isfile(os.path.join(path, "graph.json")):
        raise LedgerError(
            f"ledger {path} is not a JSON-codec directory store (no graph.json); "
            "RELATE_SNAPSHOT_FORMAT=json did not take effect"
        )
    return path


def campaign_from_ledger(path: str):
    """Rebuild an in-memory :class:`~mutagraph.runner.Campaign` from a ledger.

    Used by the HTML re-render, so a report can be regenerated (with suggestion
    annotations) from the persisted run rather than by running the mutants
    again. Timing is not recoverable from the ledger and comes back as zeros;
    everything else — classes, kills, touches, specs, the suite — is what the
    ledger stored.
    """
    from .classify import Check, CheckSuite
    from .runner import Campaign, MutantResult

    with open_ledger(path) as conn:
        run = conn.execute(
            "MATCH (r:Run) RETURN r.id AS id, r.relate_version AS rv, "
            "r.checks_sha256 AS cs, r.store_hash AS sh"
        ).fetchall()
        checks = conn.execute(
            "MATCH (c:Check) OPTIONAL MATCH (c)-[:READS]->(f:Footprint) "
            "RETURN c.id AS id, c.suite AS suite, c.clause AS clause, "
            "c.cypher AS cypher, collect(DISTINCT f.key) AS reads ORDER BY c.id"
        ).fetchall()
        mutants = conn.execute(
            "MATCH (m:Mutant) OPTIONAL MATCH (m)-[:TOUCHES]->(f:Footprint) "
            "RETURN m.id AS id, m.op AS op, m.class AS class, "
            "m.equivalent AS equivalent, m.spec_json AS spec_json, "
            "collect(DISTINCT f.key) AS touches ORDER BY m.id"
        ).fetchall()
        kills = conn.execute(
            "MATCH (m:Mutant)-[:KILLED_BY]->(c:Check) "
            "RETURN m.id AS id, collect(DISTINCT c.id) AS killed_by"
        ).fetchall()
        # The `descriptive` declaration is stored on the Footprint nodes, so a rebuilt
        # campaign can apply the same blind-spot rule as the original run. Dropping it
        # here is what made a re-rendered report print 23 where the CLI said 12.
        descriptive = conn.execute(
            "MATCH (f:Footprint) WHERE coalesce(f.descriptive, false) "
            "RETURN collect(f.key) AS keys"
        ).single()["keys"]

    if not run:
        raise LedgerError(f"{path} holds no :Run node")
    killed_by: dict[str, list[str]] = {
        row["id"]: sorted(row["killed_by"] or []) for row in kills
    }
    suite = CheckSuite(
        checks=[
            Check(
                id=row["id"],
                cypher=row["cypher"] or "",
                suite=row["suite"] or "",
                clause=row["clause"] or "",
                reads=tuple(sorted(row["reads"] or [])),
            )
            for row in checks
        ],
        descriptive=tuple(sorted(descriptive or [])),
    )
    results = [
        MutantResult(
            id=row["id"],
            op=row["op"],
            equivalent=bool(row["equivalent"]),
            touches=sorted(row["touches"] or []),
            killed_by=killed_by.get(row["id"], []),
            cls=row["class"],
            spec=json.loads(row["spec_json"]),
        )
        for row in mutants
    ]
    return Campaign(
        run_id=run[0]["id"],
        relate_version=run[0]["rv"] or "",
        checks_sha256=run[0]["cs"] or "",
        store_hash=run[0]["sh"] or "",
        clean={},
        mutants=results,
        per_mutant_ms=[],
        suite=suite,
    )


def open_ledger(path: str):
    """Open an existing ledger read-only. Safe to call from another process."""
    if not os.path.isdir(path):
        raise LedgerError(f"ledger not found: {path} (run `mutagraph run --ledger …` first)")
    return relate.connect(path, read_only=True)


def unguarded_count(conn) -> int:
    """The §5.5 invariant, as a graph query."""
    row = conn.execute(UNGUARDED_QUERY).single()
    return int(row["n"]) if row else 0


def descriptive_keys(conn) -> set[str]:
    """The footprints this ledger's suite declared ``descriptive`` (may be empty)."""
    try:
        row = conn.execute(
            "MATCH (r:Run) RETURN r.descriptive AS keys"
        ).fetchone()
    except relate.Error:  # pragma: no cover - ledger written by an older build
        return set()
    return set((row or {}).get("keys") or [])


def survivor_rows(conn, *, unguarded_only: bool = False) -> list[dict]:
    rows = conn.execute(SURVIVORS_QUERY).fetchall()
    declared = descriptive_keys(conn)
    out = []
    for r in rows:
        touches = sorted(r["touches"] or [])
        readers = sorted(r["readers"] or [])
        # "descriptive" here means: the only reason this is unguarded is that the
        # suite declares its footprints unread on purpose.
        descriptive = bool(touches) and all(k in declared for k in touches)
        out.append(
            {
                "id": r["id"],
                "op": r["op"],
                "class": r["class"],
                "equivalent": bool(r["equivalent"]),
                "touches": touches,
                "readers": readers,
                "descriptive": descriptive,
            }
        )
    if unguarded_only:
        # Blind spots only: a mutant whose footprints are all declared
        # descriptive is not a gap, and listing it as one is what made the CLI
        # say 23 while the report said 12.
        out = [r for r in out if not r["readers"] and not r["descriptive"]]
    return out


def coverage_rows(conn) -> list[dict]:
    rows = conn.execute(COVERAGE_QUERY).fetchall()
    return [
        {
            "footprint": r["footprint"],
            "checks": sorted(r["checks"] or []),
            "killed": int(r["killed"] or 0),
            "mutants": int(r["mutants"] or 0),
        }
        for r in rows
    ]


def explain_mutant(conn, mutant_id: str) -> dict | None:
    """Everything the ledger knows about one mutant, for ``mutagraph explain``.

    Two queries, not one: the before/after evidence lives on the ``KILLED_BY``
    relationship, and collecting it alongside the footprint matches would make
    the row shape depend on the graph fan-out. Asking for the kills directly
    keeps each list flat and keyed by check id.
    """
    rows = conn.execute(
        "MATCH (m:Mutant {id: $id}) "
        "OPTIONAL MATCH (m)-[:TOUCHES]->(f:Footprint) "
        "OPTIONAL MATCH (f)<-[:READS]-(r:Check) "
        "RETURN m.id AS id, m.op AS op, m.class AS class, m.equivalent AS equivalent, "
        "m.spec_json AS spec_json, m.target AS target, "
        "collect(DISTINCT f.key) AS touches, collect(DISTINCT r.id) AS readers",
        {"id": mutant_id},
    ).fetchall()
    if not rows:
        return None
    row = rows[0]
    evidence_rows = conn.execute(
        "MATCH (m:Mutant {id: $id})-[k:KILLED_BY]->(c:Check) "
        "RETURN c.id AS check, k.before_json AS before_json, k.after_json AS after_json "
        "ORDER BY check",
        {"id": mutant_id},
    ).fetchall()
    evidence = []
    for item in evidence_rows:
        try:
            before = json.loads(item["before_json"] or "[]")
            after = json.loads(item["after_json"] or "[]")
        except (TypeError, ValueError):  # pragma: no cover - defensive
            before, after = [], []
        evidence.append({"check": item["check"], "before": before, "after": after})
    return {
        "id": row["id"],
        "op": row["op"],
        "class": row["class"],
        "equivalent": bool(row["equivalent"]),
        "spec": json.loads(row["spec_json"]),
        "target": row["target"] or "",
        "killed_by": sorted(e["check"] for e in evidence),
        "evidence": evidence,
        "touches": sorted(row["touches"] or []),
        "readers": sorted(row["readers"] or []),
    }
