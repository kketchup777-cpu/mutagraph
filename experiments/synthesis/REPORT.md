# What did the new checks actually catch?

On the frozen LOTO deck, adding the synthesized rules caught **43 more semantic mutants: 105/168 → 148/168 (62.50% → 88.10%)**. On the separately authored [agent-memory graph](../../examples/agent_memory/README.md), the same synthesizer raised graph-suite kills from **31/56 to 50/56 (55.36% → 89.29%)**. No equivalent control changed a result on either deck. These are paired replays of the mutants that informed synthesis, not estimates of production accuracy.

| §5.4 measure | LOTO before | LOTO after | Agent memory before | Agent memory after |
|---|---:|---:|---:|---:|
| Checks (graph + naive) | 15 | 72 | 5 | 42 |
| Semantic mutants killed by graph checks | 105/168 | 148/168 | 31/56 | 50/56 |
| Semantic mutants killed by naive checks | 9/168 | 9/168 | 7/56 | 7/56 |
| KILLED by either suite | 105 | 148 | 34 | 52 |
| SURVIVED_GUARDED | 53 | 20 | 11 | 1 |
| SURVIVED_UNGUARDED | 10 | 0 | 11 | 3 |
| EQUIVALENT_FALSE_ALARM / equivalent controls | 0/32 | 0/32 | 0/12 | 0/12 |

**Coverage is not detection.** Of the 10 originally unguarded LOTO survivors, 7 were killed and 3 gained a reader that still misses them, so the unguarded count reaches 0 without the catch rate reaching 100%. Of the 53 guarded survivors, 36 were killed. On agent memory, 11 of 11 guarded survivors were killed, and of 11 unguarded, 7 were killed, 1 gained a missing reader and 3 stayed unread. The ones that survive include a change to the meaning of a belief's free text; a value-pinning check cannot detect that.

**This is the second set of numbers.** An earlier version of the synthesizer emitted null/type-only profile rules; those guards read a footprint without being able to notice a drift, so they scored 155/168 while killing nothing real. They were replaced with rules that pin an observed value or abstain, which is why the LOTO figure is 88.1% rather than 92.3%. The lower number is the honest one.

## Reproduce from this checkout

Run in the repository root with the Relate **1.5.0** CLI on `PATH`. `PY` below uses the existing `eval/.venv/bin/python`; nothing is installed into the evaluator. In a linked checkout, `git rev-parse --show-toplevel` resolves the repository root this report and its evidence live in.

```sh
export DO_NOT_TRACK=1 RELATE_TELEMETRY=off PYTHONDONTWRITEBYTECODE=1
MAIN=$(git rev-parse --show-toplevel)
PY="$MAIN/eval/.venv/bin/python"
X="$MAIN/experiments/synthesis"
D=$(mktemp -d)
"$PY" "$X/verify_lift.py" --out "$D/run"
"$PY" -m unittest discover -s "$X" -v
for domain in loto agent_memory; do
  cmp "$D/run/$domain/metrics.json" "$X/evidence/$domain/metrics.json"
  cmp "$D/run/$domain/rules.json"   "$X/evidence/$domain/rules.json"
done
```

`verify_lift.py` writes `before.json`, `after.json`, `augmented.json` (ready for `mutagraph run`), `rules.json` (new checks only), and `metrics.json` per domain in a **new** output directory. It exits nonzero if a lift/control gate fails. `eval/out/source.rl` is used if available, otherwise a temporary persistent store is built from `eval/frozen/loto_seed.cypher`. `--loto-store PATH` overrides the source. The agent-memory store is always built fresh, closed, and reopened. All mine/replay clones are removed on exit. Remove `$D` after inspecting the results.

The [pinned replay deck](evidence/loto/bench_spec.jsonl) is the byte-identical data artifact from `eval/out/bench_spec.jsonl` (SHA-256 `9d79a29537bfe8b003ca8a90831603469e3fd747c1d832ff4922e1b52bad5ceb`, seeds 101–105). Other benchmark jobs can replace that untracked file; the verification script rejects a different digest rather than reporting a different denominator as the frozen result. Only the verification code uses the fixture paths. Neither miner reads mutant specs, seed files, benchmark outputs on its own, or evaluation code.

### Method and independent checks

1. Baseline: `replay.py` takes a fresh `relate clone`, validates clean check results read-only, then runs all eight §5.3 operators in individual transactions on the clone. Each check returns exactly `v`; its sorted string results (including multiplicity) are compared to clean. A check error counts as a kill, not as a cascade of failures: the mutant is reapplied if the transaction was poisoned.
2. Mine: pass **only the baseline report and clean store/suite** to `synthesize`. It combines guarded and unguarded survivor footprints. For §5.5 ledgers the same evidence comes from `(:Mutant)-[:TOUCHES]->(:Footprint)`. It needs `class`, `op`, and key(s), not mutant IDs, endpoints, changed values, or kill lists. Footprints marked by `EQ_SET_COSMETIC` are excluded as property targets. No denylist of label/type/property names.
3. Replay the identical specs, in order, against the augmented suite. Both runs audit the logical graph (labels, properties, endpoints, types) after **every rollback**. Verification also checks source bytes before/after and pairs original check kills across trials; false alarms are counted over the entire augmented suite. All 100 new rules compiled read-only and returned **zero clean violation rows**.
4. Cross-check: the independent LOTO baseline matched the published report's clean results and all 200 per-mutant `op`, `equivalent`, `touches`, `class`, `killed_by`, and `id` fields. A separate run with the in-development main CLI (`run → ledger → synth → run`) agreed with independent replay on the complete clean and mutant records, **before and after**, on each domain. No `eval.sh` score is attributed to the experiment; the frozen baseline suite is unchanged.

One timed run (Python 3.12, `relate-db==1.5.0`, median per mutant **including rollback audit**): LOTO **1.81 → 5.68 ms**, agent memory **0.76 → 3.94 ms**. Synthesis including cloning and clean validation took 21.2 and 21.5 ms respectively. These are small stores: 43 nodes/63 relationships and 32/48. Large-store replay timings will differ.

## What was synthesized

Full, exact Cypher, IDs, `suite`, `clause` and declared `reads` for **every** proposal: [LOTO: 57 rules](evidence/loto/rules.json) · [agent memory: 37 rules](evidence/agent_memory/rules.json). Corresponding [LOTO metrics](evidence/loto/metrics.json) and [memory metrics](evidence/agent_memory/metrics.json) include operator histograms, transitions and input hashes. The `observed:*` clauses name hypotheses mined from a snapshot, **not** OSHA citations or permission policies.

| Family | LOTO | Memory | Evidence and limitation |
|---|---:|---:|---|
| Degree | 26 | 14 | Min/max incoming or outgoing typed degree across connected members of an endpoint label. Counts use `WITH`. A lightly connected and a heavily connected member need not have the same degree. |
| Edge floor / label floor | 13 / 4 | 7 / 2 | A count below its clean value emits a row. Useful for deletion, including loss of an isolated entity; additions alone cannot breach a floor. These are inventory sentinels, not business rules. |
| Path | 4 | 6 | Each observed edge has an independent typed two-hop witness for the **same endpoints**. Requires ≥2 distinct pairs and contrast pairs; rejects paths that also reach more than half the contrasts. |
| Profile | 5 | 5 | Required presence when complete; scalar type and observed numeric/date bounds; small repeated string categories. A high-cardinality string is not pinned to its contents. |
| Conditional value | 4 | 0 | Repeated role/value agreement among members with a given incoming/outgoing relationship. Does not turn a mixed role assignment into an enum constant. |
| Event order | 1 | 3 | Compare dated relationships to dates on a shared endpoint; at least two clean observations must support an ordering. No system clock. |

The miner can also propose a reference check if multiple string values all resolve to UIDs of one label. No such rule was emitted in these two runs. As an ablation, discarding **all new inventory floors** from the per-check kill lists still gives **145/168 (86.31%)** graph kills on LOTO and **48/56 (85.71%)** on memory, so the lift does not depend on those sentinels.

Two generated rules, formatted for reading:

```cypher
// LOTO: a training record cannot precede the revision at its actual procedure endpoint.
MATCH (a)-[r:`TRAINED_ON`]->(b)
WHERE b:`Procedure` AND r.`date` < b.`revised`
RETURN r.rid AS v

// Memory: one good citation does not excuse a second, unsupported citation.
MATCH (a)-[r:`CITES`]->(b)
WHERE NOT EXISTS {
  MATCH (a)-[:`DERIVED_FROM`]->(m)-[:`CONSULTED`]->(b)
  WHERE a <> b AND a <> m AND m <> b
}
RETURN r.rid AS v
```

The 32 LOTO controls comprise 20 orphan additions and 12 cosmetic edits. The 12 archive controls include 6 orphan drafts **with existing domain labels** and 6 display-only edits on real records. Degree/property queries apply to entities connected by an observed type; unknown scratch additions do not enter these cohorts. Relationship checks see no disconnected addition. A label-wide floor can see the addition but does not treat an increase as a violation. The miner never compares complete property maps in a guard.

### How much transfers to other mutant IDs?

`crosscheck.py` splits by the high bit of SHA-256 of mutant ID. It mines from the opposite fold's `(class, op, touches)` rows only, and pools the two held-out replays. No rule or run threshold is chosen using the holdout scores. This is **not** disjoint plants, unseen seeds, or future production data: both folds share the clean store, and distinct trial IDs may describe the same edit.

| Pooled held-out IDs | Graph kills (before → after) | Unguarded | Equivalent alarms |
|---|---:|---:|---:|
| [LOTO](evidence/loto/holdout.json) | 105 → 142 / 168 (84.52% after) | 10 → 0 | 0/32 |
| [Memory](evidence/agent_memory/holdout.json) | 31 → 39 / 56 (69.64% after) | 11 → 7 | 0/12 |

The 88.1% LOTO figure applies to the **full-report repair**, not either held-out fold, and the held-out number is lower for a structural reason: a rare survivor footprint that appears in only one fold cannot guide mining for that fold. `mutagraph folds --store … --checks … --spec …` reproduces both rows. Reproduce the two-fold measurement with the same environment as above and a clean LOTO `.rl` (e.g. the benchmark source under `eval/out/` in the primary checkout):

```sh
PLANT="$MAIN/eval/out/source.rl"
"$PY" examples/agent_memory/build_store.py --store "$D/archive.rl" --spec "$D/agent.jsonl"
"$PY" "$X/crosscheck.py" --store "$PLANT" --checks eval/frozen/checks.json \
  --spec "$X/evidence/loto/bench_spec.jsonl" --out "$D/loto-folds.json"
"$PY" "$X/crosscheck.py" --store "$D/archive.rl" --checks examples/agent_memory/checks.json \
  --spec "$D/agent.jsonl" --out "$D/memory-folds.json"
cmp "$D/loto-folds.json" "$X/evidence/loto/holdout.json"
cmp "$D/memory-folds.json" "$X/evidence/agent_memory/holdout.json"
```

## Integrating `mutagraph suggest`

**Current checkout, no core changes:** `synth.py --store TARGET --checks INPUT (--report REPORT | --ledger DIR) [--out NEW_FILE]` writes the **entire augmented** §5.2 document, not just suggestions. Omit `--out` for JSON on stdout; existing files are never overwritten. A real core run with the CLI on `PATH`:

```sh
mutagraph run --store "$D/archive.rl" --checks examples/agent_memory/checks.json \
  --spec "$D/agent.jsonl" --ledger "$D/base.ledger" --report "$D/base.json"
"$PY" "$X/synth.py" --store "$D/archive.rl" --checks examples/agent_memory/checks.json \
  --ledger "$D/base.ledger" --out "$D/trial.json"
mutagraph run --store "$D/archive.rl" --checks "$D/trial.json" \
  --spec "$D/agent.jsonl" --ledger "$D/trial.ledger" --report "$D/trial.report.json"
```

**When packaging into `src/mutagraph/`:** vendor `synth.py` and `motifs.py` together as siblings; the relative import already works inside a package. Do **not** package `verify_lift.py`, `replay.py`, evidence files, examples, or tests in the suggestion path. In the new `src/mutagraph/suggest.py` handler:

```python
import json
from .synth import synthesize

# argparse: required --store/--checks, exactly one --report or --ledger, optional --out
checks = json.loads(args.checks.read_text())       # pathlib.Path arguments
report = json.loads(args.report.read_text()) if args.report else None
augmented = synthesize(args.store, checks, report=report, ledger=args.ledger)
proposals = augmented['checks'][len(checks['checks']):]  # for a human preview, if desired
# Serialize augmented (not proposals) for `mutagraph run --checks`.
# Same output policy as synth.main(): stdout or a NEW file outside both input stores.
```

The API accepts `str`/`Path` for paths, parsed dictionaries for `checks` and `report`; it preserves original params, checks, and ordering without modifying its arguments. `suite='graph'` makes each proposal count toward the graph metric. IDs derive from Cypher text, so proposing again against the same suite does not duplicate rules. Use the report/ledger from the **same clean store and suite**; the API does not authenticate this pairing. It does not write to the target or the existing ledger and never promotes proposals automatically.

**Review before enabling in CI.** A valid new inspection next year may exceed an observed maximum date; an intentional deletion can violate an inventory floor. Zero false alarms here describes only the explicit controls. The miner loads the clean graph into memory, limits motifs to 50,000 candidate joins and 3 returned paths per targeted type, and abstains on absent clean types/properties. It cannot infer policy for a new label or tell whether two semantically distinct in-range values are interchangeable. Run against representative approved graph changes, keep only defensible guards, and rerun mutation tests on a private clone.
