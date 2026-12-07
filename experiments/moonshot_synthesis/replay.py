"""Replay §5.3 specs on a disposable Relate clone and return a §5.4 report."""
from __future__ import annotations

import os
import subprocess
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

os.environ["DO_NOT_TRACK"] = "1"
os.environ["RELATE_TELEMETRY"] = "off"
import relate


def _snapshot(conn):
    """Logical graph, including properties and edge direction (not storage IDs)."""
    queries = (
        "MATCH (n) RETURN labels(n) AS labels, properties(n) AS props ORDER BY n.uid",
        "MATCH (a)-[r]->(b) RETURN a.uid AS src, type(r) AS typ, b.uid AS dst, "
        "properties(r) AS props ORDER BY r.rid",
    )
    # Relate returns property maps in key order. Typed repr distinguishes e.g.
    # True from 1, and a stored NaN compares stably across separate reads.
    return tuple(tuple(repr(dict(row)) for row in conn.execute(q)) for q in queries)


def _typed(value, vtype):
    if vtype == "date":
        return date.fromisoformat(value)
    if vtype == "plain" or (vtype == "bool" and isinstance(value, bool)):
        return value
    raise ValueError(f"invalid {vtype!r} property value: {value!r}")


def _name(value):
    if not isinstance(value, str) or not value:
        raise ValueError(f"expected a nonempty Cypher name, got {value!r}")
    return value


def _apply(conn, s):
    """Each operation must match exactly one target. No input is spliced into Cypher."""
    op = s["op"]
    if op in ("SET_PROP", "EQ_SET_COSMETIC", "SET_REL_PROP"):
        key = _name(s["key"])
        value = s["value"]
        if op == "EQ_SET_COSMETIC":
            if not isinstance(value, str):
                raise ValueError("a cosmetic value must be a string")
        else:
            value = _typed(value, s["vtype"])
        if op == "SET_REL_PROP":
            typ = conn.execute(
                "MATCH ()-[r {rid:$rid}]->() SET r[$key]=$v RETURN type(r) AS typ",
                {"rid": s["rid"], "key": key, "v": value},
            ).single()["typ"]
            return {f"RP:{typ}.{key}"}
        label = conn.execute(
            "MATCH (n {uid:$uid}) SET n[$key]=$v RETURN labels(n)[0] AS label",
            {"uid": s["uid"], "key": key, "v": value},
        ).single()["label"]
        return {f"P:{_name(label)}.{key}"}

    if op == "DEL_NODE":
        row = conn.execute(
            "MATCH (n {uid:$uid}) OPTIONAL MATCH (n)-[incident]-() "
            "WITH n, labels(n) AS ls, collect(DISTINCT type(incident)) AS ts "
            "DETACH DELETE n RETURN ls, ts", {"uid": s["uid"]},
        ).single()
        return {f"L:{label}" for label in row["ls"]} | {f"R:{typ}" for typ in row["ts"]}

    if op == "DEL_REL":
        typ = conn.execute(
            "MATCH ()-[r {rid:$rid}]->() WITH r,type(r) AS typ DELETE r RETURN typ",
            {"rid": s["rid"]},
        ).single()["typ"]
        return {f"R:{typ}"}

    if op == "REDIRECT_REL":
        # Copy properties in the engine so temporal, vector, etc. values stay typed.
        old, src, dst = {"start": ("a", "dest", "b"), "end": ("b", "a", "dest")}[s["side"]]
        typ = conn.execute(
            "MATCH (a)-[r {rid:$rid}]->(b), (dest {uid:$to}) "
            f"WHERE labels(dest)[0] = labels({old})[0] "
            f"WITH {src} AS src, {dst} AS dst, r, properties(r) AS props, type(r) AS typ "
            "DELETE r CREATE (src)-[copy:$(typ)]->(dst) SET copy=props RETURN typ",
            {"rid": s["rid"], "to": s["to_uid"]},
        ).single()["typ"]
        return {f"R:{typ}"}

    if op == "ADD_REL":
        typ = _name(s["type"])
        props = dict(s["props"])
        if props.get("rid", s["rid"]) != s["rid"]:
            raise ValueError("conflicting relationship ids")
        for key, kind in s["prop_types"].items():
            if kind not in ("date", "plain"):
                raise ValueError(f"invalid ADD_REL property type: {kind!r}")
            props[key] = _typed(props[key], kind)
        props["rid"] = s["rid"]
        conn.execute(
            "MATCH (a {uid:$src}), (b {uid:$dst}) WHERE NOT EXISTS { ()-[r {rid:$rid}]->() } "
            "CREATE (a)-[r:$($typ)]->(b) SET r=$props RETURN type(r)",
            {"src": s["from_uid"], "dst": s["to_uid"], "rid": s["rid"], "typ": typ, "props": props},
        ).single()
        return {f"R:{typ}"}

    if op == "EQ_ADD_NODE":
        label = _name(s["label"])
        conn.execute(
            "WITH 1 AS one WHERE NOT EXISTS { (n {uid:$uid}) } "
            "CREATE (n:$($label) {uid:$uid, text:$text}) RETURN n.uid",
            {"uid": s["uid"], "text": s["text"], "label": label},
        ).single()
        return {f"L:{label}"}
    raise ValueError(f"unknown mutation op: {op!r}")


def _text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _values(conn, check, params):
    cursor = conn.execute(check["cypher"], params)
    if cursor.columns != ["v"]:
        raise ValueError(f"check {check['id']!r} must return exactly one column named v")
    return sorted(_text(row["v"]) for row in cursor)


def _trial(conn, spec, suite, params, clean, snapshot):
    def rollback():
        conn.rollback()
        if _snapshot(conn) != snapshot:
            raise RuntimeError(f"rollback did not restore the graph after {spec['id']!r}")

    def apply():
        try:
            return _apply(conn, spec)
        except (relate.Error, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"cannot apply mutant {spec.get('id')!r} ({spec.get('op')}): {exc}") from exc

    killed = []
    try:
        touches = apply()
        for i, check in enumerate(suite):
            cid = check["id"]
            try:
                changed = _values(conn, check, params) != clean[cid]
            except relate.Error:
                # A failed statement poisons the entire Relate transaction. Do not
                # count that failure against later checks: give them the same mutant.
                changed = True
                if i + 1 < len(suite):
                    rollback()
                    apply()
            if changed:
                killed.append(cid)
    finally:
        rollback()
    return touches, sorted(killed)


def replay(store, checks: dict, specs: list) -> dict:
    """Run ordered specs independently; invalid inputs/clean check failures abort replay."""
    source = Path(store).resolve(strict=True)
    suite, params = checks["checks"], checks.get("params", {})
    check_suites = {c["id"]: c["suite"] for c in suite}
    if len(check_suites) != len(suite):
        raise ValueError("duplicate check id")
    reads = {key for c in suite for key in c["reads"]}
    mutants, timings = [], []
    suite_kills = Counter()
    semantic = 0
    with TemporaryDirectory(prefix="mutagraph-replay-") as tmp:
        clone = str(Path(tmp) / "working.rl")
        subprocess.run(["relate", "clone", str(source), clone], check=True, stdout=subprocess.DEVNULL)
        # Refuse mutating check queries at baseline, before any writable open.
        with relate.connect(clone, read_only=True) as conn:
            snapshot = _snapshot(conn)
            clean = {c["id"]: _values(conn, c, params) for c in suite}
        with relate.connect(clone) as conn:
            conn.autocommit = False
            for spec in specs:
                start = perf_counter()
                touches, killed = _trial(conn, spec, suite, params, clean, snapshot)
                equivalent = spec["op"].startswith("EQ_")
                if equivalent:
                    outcome = "EQUIVALENT_FALSE_ALARM" if killed else "EQUIVALENT_OK"
                else:
                    semantic += 1
                    suite_kills.update({check_suites[cid] for cid in killed})
                    if killed:
                        outcome = "KILLED"
                    else:
                        outcome = "SURVIVED_GUARDED" if touches & reads else "SURVIVED_UNGUARDED"
                mutants.append({"id": spec["id"], "op": spec["op"], "equivalent": equivalent,
                                "touches": sorted(touches), "killed_by": killed, "class": outcome,
                                "spec": spec})
                timings.append((perf_counter() - start) * 1000)

    return {"tool": "mutagraph", "relate_version": relate.__version__, "clean": clean,
            "mutants": mutants,
            "summary": {"mutants": len(mutants), "semantic": semantic,
                        "classes": dict(Counter(m["class"] for m in mutants)),
                        "kill_rate_graph": suite_kills["graph"] / semantic if semantic else 0.0,
                        "kill_rate_naive": suite_kills["naive"] / semantic if semantic else 0.0},
            "timings": {"per_mutant_ms": timings}}
