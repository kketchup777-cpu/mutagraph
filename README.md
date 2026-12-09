# Mutagraph

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/kketchup777-cpu/mutagraph)
**[See a generated survivor map →](https://kketchup777-cpu.github.io/mutagraph/)** · **[Watch the 1:50 demo video →](https://youtu.be/cqCzqs_QV_4)**

**Mutation testing for the Cypher rules your agents trust.**

Teams now put graph checks in front of agents: compliance gates, agent-memory hygiene, release and permit checks. Those checks are written once and then trusted. Nobody tests whether they would notice if the graph underneath were wrong. Mutagraph is that test. It makes hundreds of small, realistic corruptions to a copy of your [Relate](https://relatedb.ai) store (a deleted `LOCKED` edge, a backdated training date, an inspector swapped for the person they inspect), re-runs every check after each one, and tells you which corruptions no rule caught and *why*: the rule looked and missed it, or no rule looks there at all. It is for the engineer who owns a graph guard suite and wants a number for how good it is, plus a list of what to fix.

It does for graph rule suites what [PIT](https://pitest.org) and [Stryker](https://stryker-mutator.io) do for unit tests. The results live in a Relate graph you can query, diff and hand to an agent over MCP.

```
KILLED               a check's result changed: the corruption was noticed
SURVIVED_GUARDED     some check reads that part of the graph, but missed this change
SURVIVED_UNGUARDED   no check reads that relationship type or property at all: a blind spot
```

## Install (macOS or Linux, about 2 minutes)

```bash
git clone https://github.com/kketchup777-cpu/mutagraph && cd mutagraph
bash scripts/install-relate-1.5.0.sh                     # pinned relate CLI v1.5.0 (SHA-256 verified) -> ~/.local/bin
curl -LsSf https://astral.sh/uv/install.sh | sh          # uv (skip if you have it); it fetches Python 3.12 for you
uv sync                                                  # installs relate-db==1.5.0 (the embedded engine) + mutagraph
```

If `relate` is not found afterwards, run `export PATH="$HOME/.local/bin:$PATH"`. Both the CLI and embedded `relate-db` engine are pinned to **1.5.0** (snapshot format v8; upstream Relate CLI 1.6.0 writes snapshot v9, which `relate-db==1.5.0` cannot reopen after `relate clone`). No API keys, no server, no network at run time.

Every script here and every `relate` command in the examples below sets `DO_NOT_TRACK=1`, which suppresses the CLI's first-run notice (`relate collects anonymous usage metrics; disable anytime: relate telemetry off`) and the reporting it warns about. If you invoke `relate` without it, that notice is expected; `relate telemetry off` makes it permanent for your user.

### In a Codespace (no local install)

The badge at the top opens a container with Python 3.12, `uv`, the signed relate CLI,
`uv sync` already run, and the quickstart below already executed once — so
`out/report.html` exists when the editor opens. To view it, serve the folder and open
the forwarded port:

```bash
python3 -m http.server 8000 -d out
# then open http://localhost:8000/report.html (Codespaces forwards port 8000 for you)
```

`.devcontainer/` pins `python:3.12-trixie` because the CLI links against glibc 2.39;
the bookworm image installs the binary and then fails to run it.

The published page is the real output of the quickstart below (seed 7, 120 mutants),
rebuilt by CI on every push — so you can read the result before deciding whether to
install anything.

## Quickstart (3 commands)

The demo store is a small plant's OSHA lockout/tagout program (29 CFR 1910.147): machines, energy sources, isolation devices, procedures, inspections, training, locks and work orders, linked to the regulation's verbatim clauses. `examples/loto/checks.json` holds 9 graph-path rules and 5 naive count rules.

```bash
# 1. build the demo store from plain Cypher into one .rl file
bash examples/loto/build.sh

# 2. 120 seeded mutants -> JSON report, persistent ledger, HTML survivor map  (< 1 s)
uv run mutagraph run --store examples/loto/plant.rl --checks examples/loto/checks.json \
    --seed 7 --n 120 --ledger .mutagraph/ledger --report out/report.json --html out/report.html

# 3. what can this suite not see?
uv run mutagraph survivors --ledger .mutagraph/ledger --unguarded
```

Step 2 prints `120 mutants · 110 semantic · graph kill 55.5% · naive kill 1.8% · 23 unguarded (12 blind · 11 descriptive)`. Open `out/report.html` to see the survivor map — every footprint the suite's `reads` declarations cover, which rule caught what, and a hatched full-width band in place of the check columns wherever no rule reads the footprint at all:

![The survivor map at 1440×900: five blind-spot footprints as hatched bands, then guarded footprints with per-check kill counts](docs/img/report-desktop.png)

On a phone the per-check grid becomes one card per footprint, so the same map is readable at 390 px without horizontal scrolling ([full tall screenshot](docs/img/report-phone.png)).

Then look at one blind spot in detail:

```bash
uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025
# target   (E2)-[:AFFECTED_BY {rid: r37}]->(M1)
# readers  none — no check reads this footprint
```

Deleting the link that records which employee is affected by the press changes no rule's result. §1910.147 requires affected employees to be notified, and no check in the suite reads that relationship.

## Explore the ledger with Relate

The ledger is a Relate **directory store** written with the JSON codec (`.mutagraph/ledger/graph.json`), so it survives the process, opens in the `relate` CLI, and shows up as a readable diff in git. Its shape:

```
(:Run)<-[:IN_RUN]-(:Mutant {id, op, class, target, spec_json})-[:KILLED_BY]->(:Check {id, suite, clause, cypher})
                  (:Mutant)-[:TOUCHES]->(:Footprint {key, descriptive?})<-[:READS]-(:Check)
```

A **footprint** is a key such as `R:LOCKED`, `P:Inspection.date` or `RP:TRAINED_ON.date`. Mutants record what they touched, checks declare what they read, and coverage questions become graph questions.

A real ledger is committed at `examples/loto/sample-ledger/` (179 nodes, from the
quickstart run). It is byte-stable — `SOURCE_DATE_EPOCH=1790000000` pins the run's
timestamp and id, and a test rebuilds the tree and compares it — so you can query it
without building anything, and the queries below run against it verbatim if you swap
the path.

Try these on the quickstart ledger (or on `examples/loto/sample-ledger/`):

**Blind spots:** the footprints that surviving mutants touched, no check reads, and
the suite did not declare `descriptive`. This is the same 12 the `run` summary calls
"12 blind".
```bash
DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only --markdown "
MATCH (m:Mutant {class: 'SURVIVED_UNGUARDED'})-[:TOUCHES]->(f:Footprint)
WHERE NOT coalesce(f.descriptive, false) AND NOT EXISTS { (:Check)-[:READS]->(f) }
RETURN f.key AS footprint, count(m) AS survivors ORDER BY survivors DESC, footprint"
```
→ exactly five rows, summing to 12:

| footprint | survivors |
|---|---|
| `P:Lock.serial` | 4 |
| `P:EnergySource.magnitude` | 3 |
| `P:EnergySource.kind` | 2 |
| `R:SATISFIES` | 2 |
| `R:AFFECTED_BY` | 1 |

Drop the `coalesce` clause and you get 23 instead — the same mutants counted as
unguarded by `run`, but 11 of them only touch properties the suite calls
`descriptive`. Both numbers are real; "blind spot" is the first one.

**Weak checks:** rules that read a footprint and still let mutants on it through.
```bash
DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only --markdown "
MATCH (c:Check)-[:READS]->(f:Footprint)<-[:TOUCHES]-(m:Mutant {class: 'SURVIVED_GUARDED'})
RETURN c.id AS check, count(DISTINCT m) AS missed, collect(DISTINCT f.key)[..3] AS via
ORDER BY missed DESC, check LIMIT 5"
```
→ `G2-isolation` missed 12 via `R:ISOLATED_BY`, `R:HAS_SOURCE`, …

**Load-bearing checks:** rules that are the *only* one to catch some mutant. Delete one of these and real corruption goes unnoticed.
```bash
DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only --markdown "
MATCH (m:Mutant)-[:KILLED_BY]->(c:Check)
WHERE COUNT { (m)-[:KILLED_BY]->(:Check) } = 1
RETURN c.id AS check, count(m) AS sole_kills ORDER BY sole_kills DESC, check"
```
→ `G5-authorized-retrained` 18, `G2-isolation` 15, `G6-lock-accountability` 9, …

**Naive rules vs graph rules.**
```bash
DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only --markdown "
MATCH (c:Check) RETURN c.suite AS suite, count(c) AS checks,
       sum(COUNT { (c)<-[:KILLED_BY]-(:Mutant) }) AS kills ORDER BY suite"
```
The nine graph-path rules record 72 kills. The five count-based rules record 2, and passing a headcount says little about whether the graph is right.

**Hand the ledger to an agent.** Relate serves any store over MCP. Read-only, the agent gets `read_cypher` and `get_schema` and cannot change anything:
```bash
relate serve --mcp stdio --database .mutagraph/ledger --read-only
```
Add that command as an MCP server in Claude Code, Codex or Cursor ([Relate's MCP guide](https://relatedb.ai/docs/guides/agents/connect-over-mcp/)) and ask "which footprints have no reader, and which check should I write first?". The agent answers by running the queries above.

## Close the gaps: `mutagraph suggest`

`suggest` reads only the survivor evidence in the ledger graph (`(:Mutant)-[:TOUCHES]->(:Footprint)`, plus each mutant's class and operator). It proposes Cypher guard checks for the footprints that leaked. It is deterministic and uses no LLM and no network.

```bash
uv run mutagraph suggest --store examples/loto/plant.rl --checks examples/loto/checks.json \
    --ledger .mutagraph/ledger --out out/checks.augmented.json --verify --seed 7 --n 120
```

- It writes the full augmented check suite to `--out`. It never overwrites an existing file (exit 2).
- It prints each new check, the footprint it guards and its Cypher (truncated to fit a table; `--wide` prints one block per rule with the full Cypher, and `--json` has everything).
- It records each proposal in the ledger as `(:Suggestion)-[:GUARDS]->(:Footprint)`.
- `--verify` replays the same mutants against the old and the augmented suite on clones. It prints the graph kill rate before → after, then what became of each blind spot, then the equivalent-control false alarms. It exits 4 if any harmless control starts firing. The middle clause is the honest part, and it names the outcome each mutant actually reached:

  ```
  blind spots 12 → 9: caught 3 · 9 still unread (plus 11 descriptive, intentionally unread, not targeted)
  blind spots 10 → 0: caught 7 · 3 now read but still missed
  ```

  ("Blind spot" means the same thing here as in `run` and the HTML report: a survivor
  no check reads, excluding footprints the suite declares `descriptive`. The first
  line is the quickstart at seed 7; the second is the frozen deck.)

  A blind spot that becomes *read but still missed* gained a rule that looks at it and does not notice the change — not a catch. One that is *still unread* gained nothing at all. Neither is counted in the headline as killed, and the counts always add up to the number before the arrow.
- `--max-rules K` keeps the K proposals that cover the most distinct footprints.
- `--html-after PATH` writes the annotated copy of the report to a new file and leaves
  the `--html` page as `run` wrote it, so a before → after pair is two real files.
- `--verify` also prints `legitimate-change false alarms X/N`: how many augmented checks
  fire on valid growth. Named families in that line are snapshot rules — review them.

On the frozen 200-mutant benchmark deck (below), the augmented LOTO suite kills **148/168** semantic mutants instead of 105/168 (62.5% → 88.1%), with **0/32** false alarms. Of the 10 corruptions nothing originally read, **7 are now caught** and **3 are now read but still missed**: the new rule looks at those three properties and does not notice the specific change, so `unguarded 10 → 0` here means "no longer invisible", not "all caught". The quickstart deck is a weaker result and is reported as such: of its 12 blind spots, 3 are caught and **9 are still unread** — the mined rules cover a different part of the graph. (It has 23 unguarded mutants in total; the other 11 sit on descriptive footprints and are not targetable.) A second, separately written domain (`examples/agent_memory`: AI agents, tool-permission grants, revocations and cited beliefs) goes from **31/56 to 50/56** with 0/12 false alarms.

To reproduce the LOTO figure, run `./eval.sh` once (it writes the fixture, the mutant deck and the frozen suite into `eval/out/`), then:

```bash
# 1. score the frozen deck against the frozen suite
uv run mutagraph run --store eval/out/source.rl --checks eval/frozen/checks.json \
    --spec eval/out/bench_spec.jsonl --ledger /tmp/bench/ledger --report /tmp/bench/report.json

# 2. mine guards from those survivors and replay the same deck against both suites
uv run mutagraph suggest --store eval/out/source.rl --checks eval/frozen/checks.json \
    --ledger /tmp/bench/ledger --out /tmp/bench/checks.augmented.json \
    --verify --spec eval/out/bench_spec.jsonl
```

The second command prints `graph kill 105/168 (62.50%) → 148/168 (88.10%)`, `blind spots 10 → 0: caught 7 · 3 now read but still missed` and `equivalent false alarms 0/32`.

**The frozen suite is not `examples/loto/checks.json`.** The benchmark uses its own fixture (`eval/out/source.rl`, three machines with an `EXEMPT_UNDER` clause) and its own 15-check suite, which differs from the quickstart's 14 in two ways: `G1-coverage` also honours `(m)-[:EXEMPT_UNDER]->(:Clause)`, and there is a sixth naive rule, `N6-has-authorized-staff`. That is why the numbers here say 105/168 and 10 unguarded, while the same deck scored against the quickstart suite gives 103/168 and 12. Both suites are shipped; they are just different suites for different jobs.

**Read these numbers carefully.**
- The proposals are mined from the same mutants they are scored on.
- With a two-fold split (mine from half the mutant IDs, score on the other half), the result is **84.5%** on LOTO and **69.6%** on agent memory. One command each, after `./eval.sh`:

  ```bash
  uv run mutagraph folds --store eval/out/source.rl --checks eval/frozen/checks.json \
      --spec eval/out/bench_spec.jsonl
  # the agent-memory store and deck come from `bash examples/agent_memory/demo.sh`
  uv run mutagraph folds --store .mutagraph/demo/agent_memory/archive.rl \
      --checks examples/agent_memory/checks.json \
      --spec .mutagraph/demo/agent_memory/deck.jsonl
  ```

  The first prints `pooled held-out: 105 → 142 of 168 semantic (62.50% → 84.52%)`. Both print the scope, which matters: the two folds share the clean graph and two ids can describe the same edit, so this is weaker than held-out seeds and much weaker than a second graph.
- The full set is large: 57 proposed rules for LOTO and 37 for agent memory. Many are degree, inventory or value-range sentinels. Review them as hypotheses before adopting them; they are not OSHA citations or permission policies.
- No proposed rule only tests for null or type. An earlier build emitted such rules, and they read a footprint without being able to catch a drift (`'RED-0001' -> 'drift-836'` passes a type test), which turned 20 blind spots into "read but missed" and killed none of them. A rule now pins a value: an observed range, an allowed set, or an exact boolean. Where no honest pin exists, `suggest` abstains instead of emitting a rule that cannot work.
- `--max-rules` keeps a short list.

Both domains have a one-command walkthrough: `bash examples/loto/demo.sh`, `bash examples/agent_memory/demo.sh`.

## How it works

```
source store ──relate clone──▶ private working copy ──▶ for each mutant:
 (never opened for writing)                              begin · apply · run every check · rollback
                                                       ──▶ ledger (Relate dir store, JSON codec)
                                                       ──▶ report.json · report.html
```

- **Eight mutation operators:** `DEL_REL`, `REDIRECT_REL`, `SET_PROP`, `SET_REL_PROP`, `ADD_REL`, `DEL_NODE`, plus two *equivalent controls* (`EQ_ADD_NODE`, `EQ_SET_COSMETIC`) that change nothing a correct rule should see. A suite that "catches" those has a false-alarm problem.
- **Kill rule:** a check returns one column `v`. A mutant kills it when the sorted list of values changes, or when the check errors.
- **Classification is a graph query:** a survivor is unguarded exactly when `NOT EXISTS { (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) }`. The benchmark re-runs that query in a fresh process and requires it to match the report.
- **Safe by construction:** each mutant is rolled back, the source store is hashed before and after every run, and the same seed always gives the same report bytes, apart from timings.
- **Fast:** about 0.7 ms per mutant on the demo store, because nothing is rebuilt between mutants.

Relate capabilities this uses: the embedded Python engine (`relate-db`), single-file `.rl` and JSON-codec directory stores, transactions with rollback, `relate clone`, `EXISTS`/`COUNT` subqueries and multi-hop patterns in the checks, read-only opens, the `relate` CLI for exploration and `relate serve --mcp` for agents.

## Use it on your own graph

You need two things:

1. A Relate store where every node has a unique `uid` property and every relationship a unique `rid`. These are how mutants name their targets. Most real graphs have neither, so there is a one-command helper to add them on a copy (the original is never modified):

   ```bash
   uv run mutagraph annotate --store my-graph.rl --out my-graph.annotated.rl
   # annotated my-graph.annotated.rl — 812 nodes (+812 uid), 1403 relationships (+1403 rid)
   ```

   It assigns `n1…`/`r1…` in insertion order, leaves any existing values alone so it is safe to re-run, and exits non-zero if anything is still duplicated (which is a real problem, not something to paper over). Point `mutagraph run` at the annotated file.
2. A `checks.json`:

```json
{"params": {"asOf": "2026-12-01"},
 "checks": [{"id": "G3-annual-inspection", "suite": "graph", "clause": "CL-c6i",
   "cypher": "MATCH (p:Procedure) WHERE NOT EXISTS { (i:Inspection)-[:OF]->(p) WHERE i.date <= date($asOf) AND i.date > date($asOf) - duration({days: 365}) } RETURN p.uid AS v",
   "reads": ["L:Procedure", "L:Inspection", "R:OF", "P:Inspection.date"]}]}
```

Each check returns violation rows as one column `v`, and declares the footprints it reads: `L:Label`, `R:TYPE`, `P:Label.prop`, `RP:TYPE.prop`. The declaration is what separates "your rule looked and missed it" from "no rule looks here", so keep it honest. Mutants can be generated (`--seed/--n`) or supplied as JSON lines (`--spec`); the full formats are in the [technical specification](docs/spec.md) §5.

**Properties you do not want guarded.** Some properties are wording, not facts: a clause's text, a person's display name, a work order's description. No compliance rule should ever fail because someone reworded a title, but a mutation test will still corrupt it and report the corruption as a blind spot. Say so, and those footprints are reported as *descriptive* instead — still counted, never added to the blind-spot number:

```json
{"params": {"asOf": "2026-12-01"},
 "descriptive": ["P:Clause.text", "P:Machine.name"],
 "checks": [ ... ]}
```

The example suite uses this. Its quickstart run prints `23 unguarded (12 blind · 11 descriptive)`: 12 real gaps, plus 11 corruptions of titles, names and clause text that the suite deliberately does not read. Leaving `descriptive` out is not wrong — every unguarded mutant is then a blind spot — it just makes the number larger than the set of things worth fixing.

Commands and exit codes:

```
mutagraph run        --store S --checks C (--spec F | --seed N --n M) --ledger DIR --report JSON [--html HTML]
mutagraph survivors  --ledger DIR [--unguarded] [--json]
mutagraph explain    --ledger DIR --mutant ID
mutagraph suggest    --store S --checks C --ledger DIR --out NEW.json [--max-rules K] [--verify (--spec F | --seed N --n M)] [--json]
mutagraph lint-checks CHECKS.json [--store S.rl] [--json]
mutagraph annotate   --store S.rl --out S2.rl
mutagraph folds      --store S.rl --checks C.json --spec DECK.jsonl [--json]
```

`0` ok · `2` bad usage, invalid spec or checks, or refusing to overwrite · `3` store or ledger unreadable · `4` the suite errors on the clean graph, `--verify` found a new false alarm, or `lint-checks` found a mismatch.

### Check your own `reads` before trusting the numbers

The whole guarded/unguarded split rests on those declared footprints. A check that walks `R:OF` but does not list it makes a real blind spot invisible, and that is the cheapest way to get a wrong answer out of this tool — so lint the suite first:

```bash
uv run mutagraph lint-checks examples/loto/checks.json --store examples/loto/plant.rl
```

It reads each check's Cypher for `(x:Label)`, `[:TYPE]` and `x.prop` (including inline `{key: value}` maps and `[:A|B]` alternation), and reports any footprint the Cypher touches that `reads` omits. With `--store` it also reports a declared key the store has no such thing for, which is almost always a typo and a check that can never fire. It stays quiet when a binding is ambiguous — `(x:A:B)` is not attributed to either label — because a linter that cries wolf gets switched off. Exit `4` on a real mismatch, so it can gate a CI step. The three shipped suites lint clean:

```bash
uv run mutagraph lint-checks eval/frozen/checks.json
uv run mutagraph lint-checks examples/agent_memory/checks.json
```

## Benchmark: every number here is checked

`./eval.sh` is a frozen benchmark ([spec §7](docs/spec.md#7-benchmark-evalsh)). It builds a fixed LOTO fixture, generates 200 mutants from seeds 101–105, and compares Mutagraph's results with an independent reference implementation, mutant by mutant. It also checks that the source store is untouched, that the ledger re-opens in a separate process and agrees with the report, that runs are deterministic, and that the tests pass. It then reads the markers below and fails the README if any of them disagree with the reference:

<!-- claim:kill_rate_graph=0.625 -->
<!-- claim:kill_rate_naive=0.0536 -->
<!-- claim:class_SURVIVED_UNGUARDED=10 -->
<!-- claim:class_KILLED=105 -->
<!-- claim:mutants=200 -->
<!-- claim:semantic=168 -->

On that deck (**200 mutants, 168 semantic**):
- The nine graph-path rules kill **62.5%** (**105** mutants).
- The five naive count rules kill **5.4%**.
- **10** corruptions are noticed by nothing. All of them touch `SATISFIES` (inspection evidence) or `AFFECTED_BY` (affected-employee notification), which no rule reads.

```bash
./eval.sh                            # prints SCORE 100.0 on this commit
EVAL_SEEDS="201 202 203" ./eval.sh   # held-out seeds, same code path
uv run pytest -q tests
```

The held-out run scores **95**, not 100, and that is by design. `readme_claims` compares the six `<!-- claim:... -->` markers above against the summary of *whatever run just happened*. The markers record seeds 101–105; a held-out run produces different numbers (0.7113 / 0.0722 / 5 / 69 / 120 / 97 for 201–203), so that one component scores 0 and everything else stays full marks. Held-out agreement is still 120/120 kills and 120/120 classes, and the graph kill rate on those seeds is *higher* (71.1%), so the headline 62.5% is not cherry-picked.

`smoke_test/run_smoke.sh` separately proves that Relate's persistence works on your machine: a `.rl` file and a directory store are written, reopened in a fresh process, searched after reload, recovered after a hard crash, and protected by the writer lock.

## Troubleshooting

- **`relate: command not found`:** run `export PATH="$HOME/.local/bin:$PATH"`.
- **`storage locked`:** another process (often a `relate serve` you left running) holds the store. Stop it, or open read-only.
- **Relate version.** Both the embedded engine (`relate-db==1.5.0`) and `eval/frozen/` target Relate **1.5.0** (snapshot format v8). Upstream `https://relatedb.ai/install.sh` installs newer releases (such as v1.6.0, snapshot format v9), which causes `eval.sh`'s `relate clone` step to fail with `unsupported snapshot version 9`. Run `bash scripts/install-relate-1.5.0.sh` (or open in GitHub Codespaces, which pins v1.5.0 automatically) to install the SHA-256-verified v1.5.0 CLI.

## Limits

- **Demo-sized graphs.** The stores have tens of nodes. The per-mutant cost is about one transaction plus one run of every check, so it grows with check cost × mutant count. We have not benchmarked large graphs.
- **`reads` is declared by the author, and only linted.** If a check's `reads` list is wrong, the blind-spot classification is wrong too. `mutagraph lint-checks` reads each check's Cypher and reports any footprint it touches that `reads` omits, so a missing declaration is caught rather than trusted — but the linter is conservative and not a Cypher parser: it matches label, type and property patterns, does not attribute an ambiguous binding like `(x:A:B)` to either label, and never infers that a declared key is unused. A check whose Cypher is generated or deeply nested can still under-declare.
- **Mutants are single, local edits.** Coordinated multi-edit corruption, and changes to the *meaning* of free text, are out of scope. The generator does mutate descriptive strings (names, clause text), and those show up as unguarded. That is accurate (no rule watches the regulation text) but may not matter to you.
- **`suggest` proposes; you decide — and the snapshot families are measured, not assumed.** Its rules encode what the clean graph looks like today, so the count-based families (`degree`, `edge-floor`, `label-floor`) and the shape-based ones (`profile`, `path`, `role-value`) will fire on data that legitimately changes. `--verify` measures that instead of hoping: it applies valid growth (a newly trained employee, a second affected employee, a properly filed inspection, a fully wired new machine with its own procedure and locked-out device) to a clone of the augmented suite and reports how many rules fire. On the quickstart that is **5 of 52 augmented checks over 5 scenarios, all in the `degree` family**; on agent memory it is **7 of 42 over 3 scenarios** (`degree`, `path`, `profile`). Those rules are snapshot rules: keep them only after checking they describe policy rather than the current row count.
- **Needs `uid`/`rid` properties** on every node and relationship of the target store.

## Data, licence and disclosure

- **Licence:** Apache-2.0 (see [LICENSE](LICENSE)), the same as Relate.
- **Data:** the 29 CFR 1910.147 clause text is a US government work (public domain), quoted from [eCFR](https://www.ecfr.gov/current/title-29/section-1910.147) on 2026-12-07. The plant, the agent-memory archive and all people in them are synthetic.
- **Libraries and tools:** `relate` / `relate-db` 1.5.0 (Apache-2.0), `pytest`, `uv`.
- **Contest period:** written during the Relate by Neo4j Hackathon. The first commit is 2026-12-07, after the 2026-11-11 start.
- **AI tools:** built with AI coding agents under human direction. DeepSeek v4.1 Flash and GPT-6.2 Astra wrote most of the implementation and tests. Claude Opus 5.5 wrote the specification, benchmark and documentation. A human chose the problem, set the acceptance gates and reviewed the results.
- **Prior idea:** the idea of fault-injecting a knowledge graph comes from the author's earlier InsightOn Graph-RAG `sabotage.py`. No code was reused.
- **No LLM at run time:** Mutagraph calls no hosted model and needs no API key.
