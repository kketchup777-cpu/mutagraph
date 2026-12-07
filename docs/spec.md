# Mutagraph technical specification

This document defines the file formats, operators, classification rules and benchmark that Mutagraph and its test suite are built against. To try the tool, start with the [README](../README.md). Section numbers are stable; code comments refer to them (for example "§5.3").

## 1. Purpose

Teams put Cypher guard rules in front of agents: compliance gates, agent-memory hygiene, release and permit checks. Mutagraph measures whether those rules would notice if the graph were wrong. It generates small, realistic corruptions (*mutants*) of a Relate store, applies each one inside a rolled-back transaction on a private clone, re-runs the whole check suite, and classifies the result:

- **KILLED:** a check noticed.
- **SURVIVED_GUARDED:** some check reads that part of the graph but missed this change, so its logic is weak.
- **SURVIVED_UNGUARDED:** no check reads that relationship type or property at all. This is a blind spot.

Results are written to a persistent Relate ledger (a JSON-codec directory store), and the blind-spot classification is itself a graph query over `Mutant-[:TOUCHES]->Footprint<-[:READS]-Check`.

The demo domain is an OSHA lockout/tagout (LOTO) program linked to the verbatim text of 29 CFR 1910.147 (eCFR, public domain). The tool itself is domain-independent; `examples/agent_memory` is a second domain.

## 2. Design principles

- **The source store is never opened for writing.** All work happens on a clone, and every mutant is rolled back.
- **Nothing lives only in memory.** The target is a `.rl` file; the ledger and reports are on disk.
- **Deterministic.** The same seed and store give the same mutant specs; the same specs give byte-identical reports, apart from timings.
- **No LLM and no network at run time.** `suggest` is rule-based and deterministic. Usage metrics are off in every script (`DO_NOT_TRACK=1`).
- **Harmless changes are tested too.** Two *equivalent* operators change nothing a correct rule should see. A suite that flags them has a false-alarm defect, and it is reported as one.

## 3. Users and command-line flow

The intended user is the engineer who owns a Relate- or Neo4j-backed guard suite: compliance tooling, agent-memory hygiene, CI or release gates.

```
mutagraph run       --store S.rl --checks C.json (--spec F.jsonl | --seed N --n M) \
                    --ledger DIR --report R.json [--html R.html]
mutagraph survivors --ledger DIR [--unguarded] [--json]     # survivors + footprint gaps
mutagraph explain   --ledger DIR --mutant ID                # one mutant: target, footprint, readers
mutagraph suggest   --store S.rl --checks C.json --ledger DIR --out NEW.json \
                    [--max-rules K] [--verify (--spec F | --seed N --n M)] [--json]
relate serve --mcp stdio --database DIR --read-only         # agents query the ledger
```

## 4. Architecture (Python 3.12, uv, `relate-db==1.5.0`)

```
src/mutagraph/
  cli.py        argparse entry point `mutagraph`
  store.py      clone the source to a private working copy, canonical dump/hash, read-only opens
  ops.py        the 8 operators: apply(conn, spec) -> touches[]; spec validation (§5.3)
  generate.py   seeded mutant generation
  runner.py     clean baseline, then per mutant: begin -> apply -> run checks -> rollback; timings
  classify.py   kill / guarded / unguarded / equivalent rules (§5.4)
  ledger.py     ledger directory store with the JSON codec (§5.5)
  report.py     JSON report (§5.4) and the static HTML survivor map (see DESIGN.md)
  suggest       guard-check mining from ledger survivor evidence (§5.6)
tests/          pytest suite
examples/       loto (quickstart) and agent_memory; the benchmark uses eval/frozen/
```

## 5. Contracts (the benchmark depends on them)

### 5.1 Target store
- Every node has a unique `uid`; every relationship has a unique `rid`.
- The first label is the primary label.
- The store is never opened for writing. Work happens on `relate clone SRC tmp.rl`.

### 5.2 `checks.json`
```json
{"params": {"asOf": "2026-12-01"},
 "checks": [{"id": "G3-annual-inspection", "suite": "graph", "clause": "CL-c6i",
             "cypher": "MATCH ... RETURN p.uid AS v", "reads": ["L:Procedure","R:OF","P:Inspection.date"]}]}
```
- A check returns one column `v`.
- Its **result** is the sorted list of `str(v)`, with booleans as `true`/`false` and dates in ISO form.
- A mutant **kills** a check when that result differs from the clean result, or when the check raises an error.
- `reads` is the declared footprint, using these keys:
  - `L:Label`
  - `R:TYPE`
  - `P:Label.prop` (node property)
  - `RP:TYPE.prop` (relationship property)

### 5.3 Mutant spec (one JSON object per line)

| op | fields | touches |
|---|---|---|
| `DEL_REL` | `rid` | `R:<type>` |
| `REDIRECT_REL` | `rid, side: start\|end, to_uid` (same primary label); recreate with same type + props | `R:<type>` |
| `SET_PROP` | `uid, key, vtype: date\|bool\|plain, value` (date as ISO string) | `P:<primaryLabel>.<key>` |
| `SET_REL_PROP` | `rid, key, vtype, value` | `RP:<type>.<key>` |
| `ADD_REL` | `type, from_uid, to_uid, rid, props{}, prop_types{k: date\|plain}` | `R:<type>` |
| `DEL_NODE` | `uid` (DETACH DELETE) | `L:<each label>` ∪ `R:<each incident type>` |
| `EQ_ADD_NODE` | `uid, label, text`: equivalent control | `L:<label>` |
| `EQ_SET_COSMETIC` | `uid, key, value` (string): equivalent control | `P:<primaryLabel>.<key>` |

Every spec has an `id` and an `op`. Equivalent ops start with `EQ_`.

### 5.4 Report (`--report`)
```json
{"tool":"mutagraph","relate_version":"1.5.0","clean":{"<check>":[...]},
 "mutants":[{"id","op","equivalent":bool,"touches":[sorted],"killed_by":[sorted check ids],
             "class":"KILLED|SURVIVED_GUARDED|SURVIVED_UNGUARDED|EQUIVALENT_OK|EQUIVALENT_FALSE_ALARM",
             "spec":{...the exact §5.3 spec...}}],
 "summary":{"mutants","semantic","classes":{},"kill_rate_graph","kill_rate_naive"},
 "timings":{"per_mutant_ms":[...]}}
```
Classification:
- An equivalent mutant is `EQUIVALENT_FALSE_ALARM` if it killed any check, else `EQUIVALENT_OK`.
- A non-equivalent mutant is `KILLED` if `killed_by` is non-empty.
- Otherwise it is `SURVIVED_GUARDED` if `touches ∩ (∪ reads)` is non-empty, else `SURVIVED_UNGUARDED`.

The mutant order follows the spec order. The report must be byte-stable across runs, apart from `timings`.

### 5.5 Ledger (`--ledger DIR`, created fresh, JSON codec)
```
(:Run {id, relate_version, checks_sha256, store_hash})
(:Mutant {id, op, class, equivalent, spec_json})-[:IN_RUN]->(:Run)
(:Mutant)-[:KILLED_BY]->(:Check {id, suite, clause})
(:Check)-[:READS]->(:Footprint {key})        // one Footprint node per key
(:Mutant)-[:TOUCHES]->(:Footprint {key})
(:Check)-[:CITES]->(:Clause {uid})            // optional
```
**Invariant:** `MATCH (m:Mutant) WHERE m.class STARTS WITH 'SURVIVED' AND NOT EXISTS { (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) } RETURN count(m)` equals the number of `SURVIVED_UNGUARDED` mutants in the report.

### 5.6 Suggestions (`mutagraph suggest`)
- **Input:** only the survivor evidence in the ledger graph: `(:Mutant)-[:TOUCHES]->(:Footprint)` with each mutant's `class` and `op`. No mutant ids, kill lists or benchmark files.
- **Output:** the full augmented checks document (§5.2) written to `--out`. An existing file is never overwritten (exit 2).
- **Ledger:** each proposal is recorded as `(:Suggestion)-[:GUARDS]->(:Footprint)`.
- **`--max-rules K`:** greedy selection by distinct footprints covered, ties broken by id.
- **`--verify`:** replays one mutant deck against the old and the augmented suite on clones and prints the before → after graph kill rate, `SURVIVED_UNGUARDED` count and equivalent false alarms. It exits 4 if any equivalent control fires after augmentation.

## 6. Non-goals and constraints
- No LLM or hosted service anywhere in the tool or the benchmark.
- Mutants are single, local edits; coordinated multi-edit corruption is out of scope.
- Footprints are declared by each check (`reads`), not inferred from the Cypher plan.
- Target stores must carry `uid` on every node and `rid` on every relationship.

## 7. Benchmark: `./eval.sh`

`./eval.sh` scores the implementation from 0 to 100 against an independent reference implementation (`eval/frozen/oracle.py`) on a fixed LOTO fixture. The fixture, checks, reference and scorer are pinned by `eval/frozen/SHA256SUMS`; any change to them gives **SCORE 0, exit 3**. The last line of output is `SCORE <n>` followed by a JSON breakdown.

| Component | Pts | How it is measured |
|---|---|---|
| smoke | 10 | `smoke_test/run_smoke.sh`: persistent `.rl` + JSON dir store, reload in a new process, BM25 and vector SEARCH after reload, crash (hard exit) + WAL replay, lock refusal, CLI exit 6 on read-only write, clone |
| oracle_selftest | 5 | frozen oracle invariants |
| agreement_killed_by | 15 | product `killed_by` == oracle on 200 frozen-seed mutants |
| agreement_class | 10 | product `class` == oracle |
| generated_rejudged | 10 | product's own `--seed 7 --n 30` mutants (≥20 mutants, ≥4 ops), re-applied by the oracle from the `spec` fields, must give the same `killed_by` and `class` |
| source_untouched | 10 | canonical dump hash of the source store, before and after 4 product runs |
| ledger_persisted | 15 | fresh-process read-only open: JSON codec, Mutant count, KILLED_BY count, the unguarded-survivor **graph query**, Check→READS completeness |
| determinism | 10 | spec replay A==B; seeded generation G1==G2 (timings excluded) |
| performance | 5 | median ms per mutant: ≤5 ms gives full points, ≥200 ms gives 0 (log scale) |
| tests | 5 | `uv run pytest -q tests` exits 0 with ≥5 passed |
| readme_claims | 5 | ≥3 `<!-- claim:key=value -->` markers in README.md, all equal to the oracle summary (`kill_rate_graph`, `kill_rate_naive`, `class_SURVIVED_UNGUARDED`, …) |
| independence gate | → 0 | the implementation under `src/` references `eval/frozen` or imports the reference, or `MUTAGRAPH_CMD` points into `eval/frozen` |

Additional details:
- **Mutant deck.** 200 mutants from seeds 101–105. `EVAL_SEEDS="201 202 203" ./eval.sh` runs the same code path on held-out seeds.
- **Product command.** Default `uv run --quiet mutagraph`; override with `MUTAGRAPH_CMD`.
- **The scorer was itself fault-injected** with a deliberately broken stand-in implementation:

  | Stand-in behaviour | Score effect |
  |---|---|
  | Correct | 100/100 |
  | Wrong kills on ⅓ of mutants | −2.85 agreement and −2.33 re-judged |
  | Writes to the source store | source_untouched = 0 |
  | No ledger | ledger_persisted = 0 |
  | Nondeterministic output | determinism = 0, ledger −3 |
  | Tampered frozen file | SCORE 0, exit 3 |
  | Imports the reference | gated to 0 |

## 8. Notes on Relate 1.5.0 found while building
- Python `relate.Vector(...)` cannot be constructed; pass vectors as plain lists.
- Relate rejects `RETURN x >= count(y)` (`AmbiguousAggregationExpression`); write `WITH x, count(y) AS n RETURN x >= n`.
- Usage metrics are on by default in release binaries; `DO_NOT_TRACK=1` turns them off.
- Stores migrate forward only: an older engine rejects a store that a newer one has opened.
- A `.rl` file is locked by its writer (`storage locked`, exit 5); directory stores can be read beside a writer.
