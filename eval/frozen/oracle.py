"""FROZEN reference oracle for the Mutagraph benchmark. Do not edit (eval.sh checks SHA256SUMS).

A deliberately plain implementation of the mutation-testing contract in SPEC.md, used as
ground truth. The product (`mutagraph`) must reproduce its kill matrix and survivor classes.

Commands
  build  --out STORE                         create a store from loto_seed.cypher
  dump   --store STORE                       print sha256 of the canonical graph dump (read-only open)
  gen    --store STORE --seed S --n N        print N mutant specs (JSONL) for that seed
  eval   --store STORE --checks C --spec F --report R
                                             apply each mutant on a private copy inside a
                                             transaction, run checks, roll back
  selftest                                   oracle invariants (clean graph passes, equivalents inert,
                                             deterministic)
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

import relate

HERE = os.path.dirname(os.path.abspath(__file__))
SEED_FILE = os.path.join(HERE, "loto_seed.cypher")
CHECKS_FILE = os.path.join(HERE, "checks.json")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Semantic node properties a mutant may change, with how to change them.
NODE_PROPS = [("Machine", "cordAndPlug", "bool"), ("Procedure", "revised", "date"),
              ("Inspection", "date", "date"), ("Employee", "role", "role"), ("WorkOrder", "date", "date")]
REL_PROPS = [("TRAINED_ON", "date", "date"), ("LOCKED", "wo", "wo")]
DATE_SHIFTS = [-400, -200, -45, 45, 200, 400]
OPS = [("DEL_REL", 20), ("REDIRECT_REL", 15), ("SET_PROP", 20), ("SET_REL_PROP", 10),
       ("ADD_REL", 10), ("DEL_NODE", 10), ("EQ_ADD_NODE", 7), ("EQ_SET_COSMETIC", 8)]


def ident(s: str) -> str:
    if not IDENT.match(s):
        raise ValueError(f"bad identifier {s!r}")
    return s


def canon(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return str(v)


# ---------------------------------------------------------------- store helpers
def build(out: str) -> None:
    if os.path.exists(out):
        shutil.rmtree(out) if os.path.isdir(out) else os.remove(out)
    with relate.connect(out) as conn:
        conn.execute(open(SEED_FILE).read())


def dump(conn) -> str:
    nodes = [(r["uid"], sorted(r["labels"]), {k: canon(v) for k, v in sorted(r["props"].items())})
             for r in conn.execute("MATCH (n) RETURN n.uid AS uid, labels(n) AS labels, properties(n) AS props")]
    rels = [(r["rid"], r["t"], r["a"], r["b"], {k: canon(v) for k, v in sorted(r["props"].items())})
            for r in conn.execute("MATCH (a)-[r]->(b) RETURN r.rid AS rid, type(r) AS t, a.uid AS a, b.uid AS b, properties(r) AS props")]
    blob = json.dumps({"nodes": sorted(nodes, key=lambda x: str(x[0])), "rels": sorted(rels, key=lambda x: str(x[0]))},
                      sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def snapshot(conn):
    nodes = [dict(r) for r in conn.execute("MATCH (n) RETURN n.uid AS uid, head(labels(n)) AS label ORDER BY uid")]
    rels = [dict(r) for r in conn.execute(
        "MATCH (a)-[r]->(b) RETURN r.rid AS rid, type(r) AS t, a.uid AS a, b.uid AS b, "
        "head(labels(a)) AS la, head(labels(b)) AS lb ORDER BY rid")]
    return nodes, rels


# ---------------------------------------------------------------- generation
def gen(conn, seed: int, n: int) -> list[dict]:
    rng = random.Random(seed)
    nodes, rels = snapshot(conn)
    by_label: dict[str, list[str]] = {}
    for nd in nodes:
        by_label.setdefault(nd["label"], []).append(nd["uid"])
    rel_props = {}
    for r in conn.execute("MATCH ()-[r]->() RETURN r.rid AS rid, properties(r) AS p ORDER BY rid"):
        rel_props[r["rid"]] = r["p"]
    wo_uids = sorted(by_label.get("WorkOrder", []))
    pairs = sorted({(r["t"], r["la"], r["lb"]) for r in rels})
    existing = {(r["t"], r["a"], r["b"]) for r in rels}
    names, weights = zip(*OPS)
    out = []
    i = 0
    while len(out) < n:
        i += 1
        op = rng.choices(names, weights)[0]
        mid = f"s{seed}-m{len(out):03d}"
        m = {"id": mid, "op": op}
        if op == "DEL_REL":
            m["rid"] = rng.choice(rels)["rid"]
        elif op == "REDIRECT_REL":
            r = rng.choice(rels)
            side = rng.choice(["start", "end"])
            label = r["la"] if side == "start" else r["lb"]
            cur = r["a"] if side == "start" else r["b"]
            cands = sorted(u for u in by_label[label] if u != cur)
            if not cands:
                continue
            m.update(rid=r["rid"], side=side, to_uid=rng.choice(cands))
        elif op == "SET_PROP":
            label, key, kind = rng.choice(NODE_PROPS)
            uid = rng.choice(sorted(by_label[label]))
            cur = conn.execute(f"MATCH (n:{ident(label)} {{uid: $u}}) RETURN n.{ident(key)} AS v", {"u": uid}).single()["v"]
            m.update(uid=uid, key=key, **mutate_value(rng, kind, cur, wo_uids))
        elif op == "SET_REL_PROP":
            t, key, kind = rng.choice(REL_PROPS)
            cands = [r["rid"] for r in rels if r["t"] == t]
            rid = rng.choice(cands)
            m.update(rid=rid, key=key, **mutate_value(rng, kind, rel_props[rid].get(key), wo_uids))
        elif op == "ADD_REL":
            t, la, lb = rng.choice(pairs)
            a, b = rng.choice(sorted(by_label[la])), rng.choice(sorted(by_label[lb]))
            if (t, a, b) in existing or a == b:
                continue
            template = rel_props[rng.choice(sorted(r["rid"] for r in rels if r["t"] == t))]
            props, types = {}, {}
            for k, v in sorted(template.items()):
                if k == "rid":
                    continue
                props[k], types[k] = (v.isoformat(), "date") if isinstance(v, dt.date) else (v, "plain")
            m.update(type=t, from_uid=a, to_uid=b, rid=f"x-{mid}", props=props, prop_types=types)
        elif op == "DEL_NODE":
            m["uid"] = rng.choice(nodes)["uid"]
        elif op == "EQ_ADD_NODE":
            m.update(uid=f"EQ-{mid}", label="Annotation", text=f"reviewer note {rng.randint(1, 999)}")
        elif op == "EQ_SET_COSMETIC":
            m.update(uid=rng.choice(nodes)["uid"], key="_note", value=f"cosmetic-{rng.randint(1, 999)}")
        out.append(m)
    return out


def mutate_value(rng, kind, cur, wo_uids):
    if kind == "bool":
        return {"vtype": "bool", "value": not bool(cur)}
    if kind == "date":
        return {"vtype": "date", "value": (cur + dt.timedelta(days=rng.choice(DATE_SHIFTS))).isoformat()}
    if kind == "role":
        return {"vtype": "plain", "value": "affected" if cur == "authorized" else "authorized"}
    if kind == "wo":
        return {"vtype": "plain", "value": rng.choice([w for w in wo_uids if w != cur])}
    raise ValueError(kind)


# ---------------------------------------------------------------- application
def typed(value, vtype):
    return f"date('{value}')" if vtype == "date" else None


def apply(conn, m: dict) -> list[str]:
    """Apply mutant inside the open transaction; return its footprint (touch keys)."""
    op = m["op"]
    if op == "DEL_REL":
        t = conn.execute("MATCH ()-[r {rid: $rid}]->() RETURN type(r) AS t", {"rid": m["rid"]}).single()["t"]
        conn.execute("MATCH ()-[r {rid: $rid}]->() DELETE r", {"rid": m["rid"]})
        return [f"R:{t}"]
    if op == "REDIRECT_REL":
        row = conn.execute("MATCH (a)-[r {rid: $rid}]->(b) RETURN type(r) AS t, a.uid AS a, b.uid AS b",
                           {"rid": m["rid"]}).single()
        t = ident(row["t"])
        a, b = (m["to_uid"], row["b"]) if m["side"] == "start" else (row["a"], m["to_uid"])
        conn.execute(f"MATCH (x)-[r {{rid: $rid}}]->(), (na {{uid: $a}}), (nb {{uid: $b}}) "
                     f"CREATE (na)-[r2:{t}]->(nb) SET r2 = properties(r) DELETE r",
                     {"rid": m["rid"], "a": a, "b": b})
        return [f"R:{t}"]
    if op == "SET_PROP":
        lab = conn.execute("MATCH (n {uid: $u}) RETURN head(labels(n)) AS l", {"u": m["uid"]}).single()["l"]
        expr = f"date($v)" if m["vtype"] == "date" else "$v"
        conn.execute(f"MATCH (n {{uid: $u}}) SET n.{ident(m['key'])} = {expr}", {"u": m["uid"], "v": m["value"]})
        return [f"P:{lab}.{m['key']}"]
    if op == "SET_REL_PROP":
        t = conn.execute("MATCH ()-[r {rid: $rid}]->() RETURN type(r) AS t", {"rid": m["rid"]}).single()["t"]
        expr = f"date($v)" if m["vtype"] == "date" else "$v"
        conn.execute(f"MATCH ()-[r {{rid: $rid}}]->() SET r.{ident(m['key'])} = {expr}", {"rid": m["rid"], "v": m["value"]})
        return [f"RP:{t}.{m['key']}"]
    if op == "ADD_REL":
        sets = ", ".join(f"r.{ident(k)} = " + ("date($p_" + k + ")" if m["prop_types"][k] == "date" else "$p_" + k)
                         for k in sorted(m["props"]))
        params = {"a": m["from_uid"], "b": m["to_uid"], "rid": m["rid"], **{f"p_{k}": v for k, v in m["props"].items()}}
        conn.execute(f"MATCH (a {{uid: $a}}), (b {{uid: $b}}) CREATE (a)-[r:{ident(m['type'])} {{rid: $rid}}]->(b)"
                     + (f" SET {sets}" if sets else ""), params)
        return [f"R:{m['type']}"]
    if op == "DEL_NODE":
        row = conn.execute("MATCH (n {uid: $u}) OPTIONAL MATCH (n)-[r]-() "
                           "RETURN labels(n) AS ls, collect(DISTINCT type(r)) AS ts", {"u": m["uid"]}).single()
        conn.execute("MATCH (n {uid: $u}) DETACH DELETE n", {"u": m["uid"]})
        return sorted({f"L:{l}" for l in row["ls"]} | {f"R:{t}" for t in row["ts"]})
    if op == "EQ_ADD_NODE":
        conn.execute(f"CREATE (:{ident(m['label'])} {{uid: $u, text: $t}})", {"u": m["uid"], "t": m["text"]})
        return [f"L:{m['label']}"]
    if op == "EQ_SET_COSMETIC":
        lab = conn.execute("MATCH (n {uid: $u}) RETURN head(labels(n)) AS l", {"u": m["uid"]}).single()["l"]
        conn.execute(f"MATCH (n {{uid: $u}}) SET n.{ident(m['key'])} = $v", {"u": m["uid"], "v": m["value"]})
        return [f"P:{lab}.{m['key']}"]
    raise ValueError(f"unknown op {op}")


def run_checks(conn, checks, params) -> dict[str, list[str] | str]:
    res = {}
    for c in checks:
        try:
            res[c["id"]] = sorted(canon(r["v"]) for r in conn.execute(c["cypher"], params))
        except relate.Error as e:
            res[c["id"]] = f"ERROR:{type(e).__name__}"
    return res


def evaluate(store: str, checks_path: str, specs: list[dict]) -> dict:
    cfg = json.load(open(checks_path))
    checks, params = cfg["checks"], cfg.get("params", {})
    reads = {k for c in checks for k in c["reads"]}
    tmp = tempfile.mkdtemp(prefix="oracle-")
    work = os.path.join(tmp, "work.rl")
    subprocess.run(["relate", "clone", store, work], check=True, capture_output=True)
    conn = relate.connect(work)
    conn.autocommit = False
    clean = run_checks(conn, checks, params)
    conn.rollback()
    mutants, timings = [], []
    for m in specs:
        t0 = time.perf_counter()
        touches = apply(conn, m)
        got = run_checks(conn, checks, params)
        conn.rollback()
        timings.append((time.perf_counter() - t0) * 1000)
        killed = sorted(cid for cid in got if got[cid] != clean[cid])
        eq = m["op"].startswith("EQ_")
        if eq:
            cls = "EQUIVALENT_FALSE_ALARM" if killed else "EQUIVALENT_OK"
        elif killed:
            cls = "KILLED"
        else:
            cls = "SURVIVED_GUARDED" if set(touches) & reads else "SURVIVED_UNGUARDED"
        mutants.append({"id": m["id"], "op": m["op"], "equivalent": eq, "touches": sorted(touches),
                        "killed_by": killed, "class": cls})
    conn.close()
    shutil.rmtree(tmp, ignore_errors=True)
    suites = {c["id"]: c["suite"] for c in checks}
    sem = [x for x in mutants if not x["equivalent"]]

    def kill_rate(suite):
        k = sum(1 for x in sem if any(suites[c] == suite for c in x["killed_by"]))
        return round(k / len(sem), 4) if sem else 0.0

    classes = {}
    for x in mutants:
        classes[x["class"]] = classes.get(x["class"], 0) + 1
    return {"tool": "oracle", "relate_version": relate.__version__,
            "clean": clean, "mutants": mutants,
            "summary": {"mutants": len(mutants), "semantic": len(sem), "classes": classes,
                        "kill_rate_graph": kill_rate("graph"), "kill_rate_naive": kill_rate("naive")},
            "timings": {"per_mutant_ms": [round(t, 3) for t in timings]}}


# ---------------------------------------------------------------- selftest
def selftest() -> int:
    tmp = tempfile.mkdtemp(prefix="oracle-self-")
    store = os.path.join(tmp, "s.rl")
    build(store)
    with relate.connect(store, read_only=True) as c:
        h1 = dump(c)
        specs = gen(c, 11, 40)
    with relate.connect(store, read_only=True) as c:
        specs2 = gen(c, 11, 40)
    rep = evaluate(store, CHECKS_FILE, specs)
    rep2 = evaluate(store, CHECKS_FILE, specs)
    with relate.connect(store, read_only=True) as c:
        h2 = dump(c)
    clean_ok = all(v == [] for k, v in rep["clean"].items() if k.startswith("G")) and \
        all(v == ["true"] for k, v in rep["clean"].items() if k.startswith("N"))
    strip = lambda r: json.dumps(r["mutants"], sort_keys=True)
    checks = {
        "clean graph passes every check": clean_ok,
        "generation deterministic": specs == specs2,
        "evaluation deterministic": strip(rep) == strip(rep2),
        "source store untouched": h1 == h2,
        "no equivalent false alarms": rep["summary"]["classes"].get("EQUIVALENT_FALSE_ALARM", 0) == 0,
        "graph suite beats naive suite": rep["summary"]["kill_rate_graph"] > rep["summary"]["kill_rate_naive"],
    }
    for k, v in checks.items():
        print(("PASS " if v else "FAIL ") + k)
    print(json.dumps(rep["summary"]))
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if all(checks.values()) else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "dump", "gen", "eval", "selftest"])
    ap.add_argument("--out"); ap.add_argument("--store"); ap.add_argument("--checks", default=CHECKS_FILE)
    ap.add_argument("--spec"); ap.add_argument("--report"); ap.add_argument("--seed", type=int); ap.add_argument("--n", type=int)
    a = ap.parse_args()
    if a.cmd == "build":
        build(a.out)
    elif a.cmd == "dump":
        with relate.connect(a.store, read_only=True) as c:
            print(dump(c))
    elif a.cmd == "gen":
        with relate.connect(a.store, read_only=True) as c:
            for m in gen(c, a.seed, a.n):
                print(json.dumps(m, sort_keys=True))
    elif a.cmd == "eval":
        specs = [json.loads(l) for l in open(a.spec) if l.strip()]
        rep = evaluate(a.store, a.checks, specs)
        json.dump(rep, open(a.report, "w"), indent=1, sort_keys=True)
    elif a.cmd == "selftest":
        sys.exit(selftest())


if __name__ == "__main__":
    main()
