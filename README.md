# Mutagraph

**Mutation testing for the graph rules your agents trust.**

Teams put Cypher guard rules in front of agents: compliance gates, memory
hygiene, release checks. Nobody measures whether those rules would *notice* if
the graph were wrong. Mutagraph does for graph rule suites what PIT and Stryker
do for unit tests: it corrupts the graph in small, realistic ways, re-runs the
whole suite, and reports which corruptions nobody caught.

```
KILLED               a check noticed
SURVIVED_GUARDED     a check reads that footprint but missed this change
SURVIVED_UNGUARDED   nothing reads that relationship type or property at all
```

That third line is the product. On the bundled OSHA lockout/tagout demo the
graph-path suite catches most realistic corruption, and still leaves real blind
spots that no rule reads.

## Quickstart (three commands, no API keys)

```bash
# 1. build the demo store (needs the relate CLI 1.5.0 on PATH)
bash examples/loto/build.sh

# 2. mutate it: 120 mutants on the fixture, results into JSON + ledger + HTML
uv run mutagraph run --store examples/loto/plant.rl \
    --checks examples/loto/checks.json --seed 7 --n 120 \
    --ledger .mutagraph/ledger --report out/report.json --html out/report.html

# 3. ask what the suite cannot see
uv run mutagraph survivors --ledger .mutagraph/ledger --unguarded
```

`survivors` prints each blind spot with a deterministic suggestion for the
check that would close it. `explain` goes one mutant deep:

```bash
uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025
```

The ledger is a plain Relate directory store (`graph.json`, one document), so an
agent can query it too:

```bash
relate serve --mcp stdio --database .mutagraph/ledger --read-only
```

## What is measured, and where the numbers come from

`./eval.sh` is the frozen benchmark. It builds a fixture, generates 200 mutant
specs from seeds 101–105, scores the product against an independent oracle, then
inspects the persisted ledger from a separate process. The numbers below are
what that command reports on this commit, so a reader can reproduce them:

<!-- claim:kill_rate_graph=0.625 -->
<!-- claim:kill_rate_naive=0.0536 -->
<!-- claim:class_SURVIVED_UNGUARDED=10 -->
<!-- claim:class_KILLED=105 -->
<!-- claim:mutants=200 -->
<!-- claim:semantic=168 -->

Read as: of **168 semantic mutants**, a graph-path suite of nine OSHA checks
kills **62.5%**; a naive count/exists suite kills **5.4%**. Ten corruptions are
noticed by nobody at all — they all touch `SATISFIES` or `AFFECTED_BY`, which no
check reads (missing inspection-evidence and affected-employee-notification
rules). The median cost is under 1 ms per mutant, because each one is applied and
rolled back inside a single transaction on a private clone.

## How it works

```
source store ──relate clone──▶ temp working copy ──▶ per mutant:
                                                       begin
                                                       apply mutation
                                                       run every check
                                                       rollback
                                                     ──▶ ledger (JSON codec)
                                                     ──▶ report.json / report.html
```

- **The source store is never opened for writing.** Every run clones it and
  deletes the clone in a `finally:` block. `canonical_dump` hashes the graph, and
  the tests assert the hash is unchanged after a full batch of mutants.
- **Eight operators**, all from `SPEC.md` §5.3: `DEL_REL`, `REDIRECT_REL`,
  `SET_PROP`, `SET_REL_PROP`, `ADD_REL`, `DEL_NODE`, and two equivalent controls
  (`EQ_ADD_NODE`, `EQ_SET_COSMETIC`) that change nothing a correct suite can
  observe. A suite that "kills" those has a false-alarm problem, not a win.
- **Coverage is a graph query.** The ledger stores
  `Mutant-[:TOUCHES]->Footprint<-[:READS]-Check`, so the unguarded count is
  `MATCH (m:Mutant) WHERE m.class STARTS WITH 'SURVIVED' AND NOT EXISTS {
  (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) } RETURN count(m)` and it has
  to agree with the report. It does, on every run, in a fresh process.
- **Deterministic.** Same seed and store give the same specs; same specs give the
  same report bytes, apart from timings.

## Commands

```
mutagraph run        --store S --checks C (--spec F | --seed N --n M)
                     --ledger DIR --report JSON [--html HTML]
mutagraph survivors  --ledger DIR [--unguarded] [--json]
mutagraph explain    --ledger DIR --mutant ID
```

Exit codes: `0` success, `2` bad usage or invalid spec/checks, `3` store or
ledger unreadable, `4` the check suite errors on the clean graph (a broken suite
is not a strong suite). Telemetry is off (`DO_NOT_TRACK=1`,
`RELATE_TELEMETRY=off`) everywhere.

## What the suite has to look like

A check returns **one column named `v`**. Its result is the sorted list of
`str(v)`, with booleans as `true`/`false` and dates in ISO form. A mutant kills a
check when that list changes, or when the check raises. Each check also declares
the footprints it reads:

```json
{"params": {"asOf": "2026-12-01"},
 "checks": [{"id": "G3-annual-inspection", "suite": "graph", "clause": "CL-c6i",
   "cypher": "MATCH (p:Procedure) WHERE NOT EXISTS { (i:Inspection)-[:OF]->(p) WHERE i.date <= date($asOf) AND i.date > date($asOf) - duration({days: 365}) } RETURN p.uid AS v",
   "reads": ["L:Procedure", "L:Inspection", "R:OF", "P:Inspection.date"]}]}
```

Footprint keys: `L:Label`, `R:TYPE`, `P:Label.prop`, `RP:TYPE.prop`. Honest
declaration matters: it is what separates "your rule looked and missed it" from
"no rule looks here".

Mutant specs are one JSON object per line (`--spec`), or generated with
`--seed`/`--n`. Both paths go through the same runner, so they are judged
identically.

## The HTML report

A single static file. Its signature object is the **survivor map**: one row per
footprint, one column per check, each cell counting the mutants touching that
footprint that this check actually noticed. Blind-spot rows sort to the top and
are called out; footprints touched only by equivalent controls are muted rather
than counted as gaps, because inflating that number would be dishonest.

## Scope

Works on any Relate/Neo4j-shaped store where nodes carry a unique `uid` and
relationships a unique `rid`. The OSHA lockout/tagout domain is only the demo:
the 29 CFR 1910.147 clause text is a US government work (public domain, eCFR,
retrieved 2026-12-07); the plant data is synthetic.

Not in scope: ranking checks by importance, generating production data, or
replacing a human reading the survivor map.

## Development

```bash
uv sync
uv run pytest -q tests        # unit + integration
./eval.sh                     # frozen benchmark (default seeds 101–105)
EVAL_SEEDS="201 202 203" ./eval.sh   # held-out seeds, same code path
```

Requirements: Python 3.12, `relate` CLI 1.5.0, `relate-db==1.5.0`. No network
access at run time.

## AI disclosure

Mutagraph was built during the contest period (first commit Dec 2026) with AI
assistance: Claude Opus for the architecture, contract and documentation, and
DeepSeek/GPT agents for implementation under human review. An earlier internal
`sabotage.py` (InsightOn) inspired the *idea* of fault-injecting a graph; no code
was reused. Libraries: `relate` (Apache-2.0), `pytest`. No LLM sits in the
scoring path, and nothing calls out to a hosted model at run time.
