"""FROZEN scorer for the Mutagraph benchmark (see SPEC.md §7). Do not edit.

Invoked by eval.sh after it has built eval/out/source.rl, the bench spec and the oracle report.
Runs the product CLI, compares against the oracle, inspects the persisted ledger in this
(separate) process, and prints one JSON line with the 0-100 score and a per-component breakdown.
"""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import statistics
import subprocess
import sys

import relate

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oracle  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "eval", "out")
CHECKS = os.path.join(ROOT, "eval", "frozen", "checks.json")
SRC = os.path.join(OUT, "source.rl")
SPEC = os.path.join(OUT, "bench_spec.jsonl")
TIMEOUT = int(os.environ.get("MUTAGRAPH_TIMEOUT", "300"))
VALID_OPS = {name for name, _ in oracle.OPS}

parts: dict[str, dict] = {}


def part(name, pts, maxpts, note=""):
    parts[name] = {"pts": round(pts, 2), "max": maxpts, "note": note}


def run_product(args: list[str]) -> tuple[int, str]:
    cmd = shlex.split(os.environ["MUTAGRAPH_CMD"]) + args
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT)
        return p.returncode, (p.stdout + p.stderr)[-600:]
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def load(path):
    try:
        return json.load(open(path))
    except Exception:
        return None


def strip(rep):
    return json.dumps([{k: m.get(k) for k in ("id", "op", "killed_by", "class", "touches", "spec")}
                       for m in rep.get("mutants", [])], sort_keys=True)


def main():
    orc = json.load(open(os.path.join(OUT, "oracle_bench.json")))
    with relate.connect(SRC, read_only=True) as c:
        h_before = c and oracle.dump(c)

    # --- product runs ---------------------------------------------------------------
    base = ["run", "--store", SRC, "--checks", CHECKS]
    runs = {
        "A": base + ["--spec", SPEC, "--ledger", f"{OUT}/ledgerA", "--report", f"{OUT}/A.json"],
        "B": base + ["--spec", SPEC, "--ledger", f"{OUT}/ledgerB", "--report", f"{OUT}/B.json"],
        "G1": base + ["--seed", "7", "--n", "30", "--ledger", f"{OUT}/ledgerG1", "--report", f"{OUT}/G1.json"],
        "G2": base + ["--seed", "7", "--n", "30", "--ledger", f"{OUT}/ledgerG2", "--report", f"{OUT}/G2.json"],
    }
    logs = {}
    for k, a in runs.items():
        rc, tail = run_product(a)
        logs[k] = {"exit": rc, "tail": tail if rc else ""}
    A, B, G1, G2 = (load(f"{OUT}/{k}.json") if logs[k]["exit"] == 0 else None for k in ("A", "B", "G1", "G2"))

    # --- agreement with oracle on the frozen bench spec (25) -------------------------
    if A:
        om = {m["id"]: m for m in orc["mutants"]}
        pm = {m.get("id"): m for m in A.get("mutants", [])}
        n = len(om)
        kb = sum(1 for i, m in om.items() if i in pm and sorted(pm[i].get("killed_by", [])) == m["killed_by"])
        cl = sum(1 for i, m in om.items() if i in pm and pm[i].get("class") == m["class"])
        part("agreement_killed_by", 15 * kb / n, 15, f"{kb}/{n}")
        part("agreement_class", 10 * cl / n, 10, f"{cl}/{n}")
    else:
        part("agreement_killed_by", 0, 15, f"run A failed: {logs['A']}")
        part("agreement_class", 0, 10, "run A failed")

    # --- product-generated mutants re-judged by the oracle (10) ---------------------
    if G1 and len(G1.get("mutants", [])) >= 20:
        specs = [m.get("spec") for m in G1["mutants"]]
        ok_specs = all(isinstance(s, dict) and s.get("op") in VALID_OPS and s.get("id") == m.get("id")
                       for s, m in zip(specs, G1["mutants"]))
        ops = {s["op"] for s in specs if isinstance(s, dict) and "op" in s}
        if ok_specs and len(ops) >= 4:
            try:
                re_judged = oracle.evaluate(SRC, CHECKS, specs)
                rm = {m["id"]: m for m in re_judged["mutants"]}
                same = sum(1 for m in G1["mutants"] if rm[m["id"]]["killed_by"] == sorted(m.get("killed_by", []))
                           and rm[m["id"]]["class"] == m.get("class"))
                part("generated_rejudged", 10 * same / len(specs), 10, f"{same}/{len(specs)} ops={sorted(ops)}")
            except Exception as e:
                part("generated_rejudged", 0, 10, f"oracle could not apply product specs: {e}")
        else:
            part("generated_rejudged", 0, 10, f"invalid specs or <4 ops ({sorted(ops)})")
    else:
        part("generated_rejudged", 0, 10, f"run G1 failed or <20 mutants: {logs['G1']}")

    # --- source store untouched (10) -------------------------------------------------
    with relate.connect(SRC, read_only=True) as c:
        h_after = oracle.dump(c)
    ran = any(v["exit"] == 0 for v in logs.values())
    part("source_untouched", 10 if (ran and h_before == h_after) else 0, 10,
         "hash equal" if h_before == h_after else "SOURCE STORE CHANGED")

    # --- persisted ledger, inspected from this separate process (15) ----------------
    led = f"{OUT}/ledgerA"
    pts, notes = 0, []
    if A and os.path.isdir(led):
        if os.path.isfile(os.path.join(led, "graph.json")):
            pts += 3
        else:
            notes.append("ledger is not a json-codec directory store")
        try:
            with relate.connect(led, read_only=True) as c:
                q = lambda s: c.execute(s).single()["n"]
                pm = A["mutants"]
                if q("MATCH (m:Mutant) RETURN count(m) AS n") == len(pm):
                    pts += 3
                else:
                    notes.append("Mutant count mismatch")
                if q("MATCH (:Mutant)-[r:KILLED_BY]->(:Check) RETURN count(r) AS n") == sum(len(m["killed_by"]) for m in pm):
                    pts += 3
                else:
                    notes.append("KILLED_BY count mismatch")
                ung = q("MATCH (m:Mutant) WHERE m.class STARTS WITH 'SURVIVED' AND NOT EXISTS "
                        "{ (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) } RETURN count(m) AS n")
                if ung == sum(1 for m in pm if m["class"] == "SURVIVED_UNGUARDED"):
                    pts += 3
                else:
                    notes.append(f"unguarded graph query={ung} disagrees with report")
                nchecks = len(json.load(open(CHECKS))["checks"])
                if q("MATCH (c:Check) WHERE EXISTS { (c)-[:READS]->(:Footprint) } RETURN count(c) AS n") == nchecks:
                    pts += 3
                else:
                    notes.append("Check-[:READS]->Footprint incomplete")
        except relate.Error as e:
            notes.append(f"ledger open/query failed: {e}")
    else:
        notes.append("no ledger directory")
    part("ledger_persisted", pts, 15, "; ".join(notes) or "ok")

    # --- determinism (10) ------------------------------------------------------------
    d1 = 5 if (A and B and strip(A) == strip(B)) else 0
    d2 = 5 if (G1 and G2 and strip(G1) == strip(G2)) else 0
    part("determinism", d1 + d2, 10, f"spec-replay={'ok' if d1 else 'NO'} seeded-gen={'ok' if d2 else 'NO'}")

    # --- performance (5) ---------------------------------------------------------------
    try:
        med = statistics.median(A["timings"]["per_mutant_ms"])
        perf = 5.0 if med <= 5 else 0.0 if med >= 200 else 5 * (1 - math.log(med / 5) / math.log(40))
        part("performance", perf, 5, f"median {med:.2f} ms/mutant")
    except Exception:
        part("performance", 0, 5, "no timings")

    # --- product tests (5) -------------------------------------------------------------
    tdir = os.path.join(ROOT, "tests")
    if os.path.isdir(tdir):
        cmd = shlex.split(os.environ.get("PYTEST_CMD", "uv run --quiet pytest -q"))
        p = subprocess.run(cmd + ["tests"], cwd=ROOT, capture_output=True, text=True, timeout=TIMEOUT)
        m = re.search(r"(\d+) passed", p.stdout)
        passed = int(m.group(1)) if m else 0
        part("tests", 5 if p.returncode == 0 and passed >= 5 else 0, 5, f"exit={p.returncode} passed={passed}")
    else:
        part("tests", 0, 5, "no tests/ directory")

    # --- README claims verified against the oracle (5) --------------------------------
    readme = os.path.join(ROOT, "README.md")
    claims = re.findall(r"<!--\s*claim:([A-Za-z_]+)=([0-9.]+)\s*-->", open(readme).read()) if os.path.exists(readme) else []
    summ = {**orc["summary"], **{f"class_{k}": v for k, v in orc["summary"]["classes"].items()}}
    bad = [(k, v) for k, v in claims if k not in summ or abs(float(summ[k]) - float(v)) > 1e-3]
    part("readme_claims", 5 if len(claims) >= 3 and not bad else 0, 5,
         f"{len(claims)} claims, false={bad}" if claims else "no <!-- claim:key=value --> markers")

    total = round(sum(p["pts"] for p in parts.values()), 2)

    # --- independence gate: the product may not reuse the oracle ----------------------
    leaks = []
    for d in ("src", "mutagraph", "app", "web"):
        for dp, _, fs in os.walk(os.path.join(ROOT, d)):
            if ".venv" in dp or "node_modules" in dp:
                continue
            for f in fs:
                if f.endswith((".py", ".ts", ".js", ".rs", ".sh")):
                    txt = open(os.path.join(dp, f), errors="ignore").read()
                    if re.search(r"eval/frozen|eval\.frozen|import oracle|from oracle", txt):
                        leaks.append(os.path.relpath(os.path.join(dp, f), ROOT))
    if leaks or "eval/frozen" in os.environ["MUTAGRAPH_CMD"]:
        parts["independence_gate"] = {"pts": -total, "max": 0, "note": f"product reuses oracle: {leaks or 'MUTAGRAPH_CMD'}"}
        total = 0.0
    print(json.dumps({"score_product": total, "max_product": sum(p["max"] for p in parts.values()),
                      "parts": parts, "logs": {k: v for k, v in logs.items() if v["exit"]}}))


if __name__ == "__main__":
    main()
