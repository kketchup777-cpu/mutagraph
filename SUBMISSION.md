# Devpost submission copy: Mutagraph

Paste-ready fields for relate.devpost.com.

**One placeholder in this file, and only one:** `VIDEO_URL` (the Devpost "Video demo
link" field requires it). Replace every occurrence before pasting:

```
VIDEO_URL = <YouTube or Vimeo link, 1-2 min, viewable without login>
```

Everything else is final text.

---

## Project name
Mutagraph

## Tagline (≤ 200 characters)
Mutation testing for the Cypher rules your agents trust: corrupt a Relate graph hundreds of ways, see which rules notice, and get a queryable map of what nobody is watching.

## Repository
https://github.com/kketchup777-cpu/mutagraph. GitHub topics: `relate`, `relate-neo4j-hackathon`, `mutation-testing`, `cypher`, `neo4j`.

## Demo

Three ways to see it, cheapest first.

**1. Try it out — the report, right now, no login and nothing to install:**
- https://kketchup777-cpu.github.io/mutagraph/ — the landing page: both domains and the
  before → after pair.
- https://kketchup777-cpu.github.io/mutagraph/report.html — the survivor map from the
  quickstart run (seed 7, 120 mutants).
- https://kketchup777-cpu.github.io/mutagraph/report-after.html — the same map after
  `suggest`, so the before → after is visible along with the legitimate-change result.

Static HTML, no JavaScript required, rebuilt by CI on every push.

**2. Run it yourself:**
https://codespaces.new/kketchup777-cpu/mutagraph — opens a ready container with
Python 3.12, the relate CLI and `uv sync` already done. In the Codespace terminal:

```bash
uv run mutagraph run --store examples/loto/plant.rl --checks examples/loto/checks.json \
    --seed 7 --n 120 --ledger .mutagraph/ledger --report out/report.json --html out/report.html
python3 -m http.server 8000 -d out   # then open the forwarded port 8000
```

**3. Video (1–2 min):** `VIDEO_URL`

Screenshots are in `docs/img/`: `report-desktop.png`, `report-phone.png`,
`explain.png`, `ledger-query.png`, `suggest-verify.png`, `mcp-ledger.png`,
`eval.png`. The 390 px phone
render was measured at `scrollWidth == clientWidth == 390`, so nothing is clipped.

---

## Description

### The problem
Graph databases are becoming the place where agents keep facts and where teams put guard rules: "every work order's lock belongs to someone who performed it", "a belief must cite a source the agent actually consulted", "a release can't ship on a revoked waiver". These rules are Cypher queries, and they are trusted the moment they return no rows. Nobody tests whether they would return rows if the graph were wrong.

Software has had an answer to this for decades: **mutation testing**. Break the code on purpose and see whether the tests fail. Graph rule suites have had nothing like it.

### What Mutagraph does
Mutagraph takes a Relate store and a suite of Cypher checks.

**1. Mutate and re-run.** It generates hundreds of small, realistic corruptions using eight operators:
- delete, redirect or invent a relationship;
- change a node or relationship property;
- delete a node;
- two *equivalent controls* that should change nothing.

Each corruption is applied inside a transaction on a private `relate clone`, every check is re-run, and the transaction is rolled back. A mutant takes under a millisecond.

**2. Classify.** Every mutant ends up in one of three classes:
- **killed:** a rule noticed;
- **guarded survivor:** a rule reads that part of the graph but missed this change;
- **unguarded survivor:** *no rule reads that relationship type or property at all*.

**3. Record and explore.** The results go into a **Relate ledger**, a JSON-codec directory store:

```
(:Mutant)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check)
(:Mutant)-[:KILLED_BY]->(:Check)
```

Coverage questions are then graph queries you run in the `relate` CLI, diff in git, or hand to an agent with `relate serve --mcp`:
- which footprints have no reader;
- which rule is the only one standing between you and a class of corruption;
- which rules read a relationship and still let mutants on it through.

**4. Propose fixes.** `mutagraph suggest` mines the survivor evidence in the ledger graph and proposes deterministic Cypher guard checks for the blind spots. It uses no LLM. With `--verify` it replays the same mutants to show the before → after.

### Results
On the frozen benchmark deck (200 mutants, 168 semantic; an OSHA lockout/tagout program linked to the verbatim text of 29 CFR 1910.147):

- **Graph-path rules catch 62.5%.** The nine rules that walk relationships catch 105/168 corruptions. Five naive count rules catch **5.4%**.
- **10 corruptions are caught by nothing.** They all touch inspection evidence (`SATISFIES`) or affected-employee links (`AFFECTED_BY`), which are real gaps against §1910.147(c)(6) and (c)(9).
- **`suggest` lifts the catch rate to 148/168 (88.1%)** with 0/32 false alarms on the equivalent controls. Of the 10 corruptions that were previously invisible, **7 are now caught and 3 are now read but still missed**: `unguarded 10 → 0` means no rule ignores them any more, not that every one is caught. `--verify` prints that split.
- **It works on a second domain.** On a separately written agent-memory graph (agents, tool-permission grants, revocations, beliefs and citations), it raises 31/56 → 50/56 with 0/12 false alarms.

These figures are measured honestly:
- The proposals are mined from the same mutants they are scored on.
- On a two-fold held-out split, the lift is 84.5% (LOTO) and 69.6% (agent memory).
- The full proposal sets are large (57 and 37 rules) and include inventory and degree sentinels that a human should review. No rule only tests for null or type: each pins an observed value, or `suggest` abstains. `--max-rules` keeps a short list.

### Who benefits
- **Teams shipping graph guard rules:** compliance tooling, agent-memory hygiene, CI/release gates, permit and access checks. Mutagraph gives them a number ("our rules catch 62% of realistic corruption") and a to-do list ("nothing reads inspection evidence").
- **Agent builders using Relate as memory,** who need to know whether their consistency checks would catch a bad write before a bad answer reaches a user.
- **Reviewers and auditors,** who can read the ledger as a plain graph, or as a diff in a pull request, instead of trusting a green check mark.

### Why Relate
Mutagraph needs things Relate is good at:
- an embedded engine with no server to start;
- cheap transactions to apply and roll back each mutant;
- `relate clone` for a private working copy;
- persistent stores in two layouts: a `.rl` file for the target, and a JSON directory for a ledger you can diff in git;
- Cypher subqueries (`EXISTS`, `COUNT`) for multi-hop rules;
- a CLI and an MCP server, so people and agents can explore the results.

The coverage classification itself is a relationship pattern: `NOT EXISTS { (m)-[:TOUCHES]->(:Footprint)<-[:READS]-(:Check) }`.

### How we know it works
`./eval.sh` is a frozen benchmark. It compares Mutagraph mutant by mutant against an independent reference implementation, re-judges Mutagraph's *own* generated mutants with that reference, and hashes the source store before and after to prove it was never written. It re-opens the ledger in a separate process and checks it against the report, checks determinism, runs the tests, and **fails the README if its numbers disagree with the reference**. It scores 100/100 on the submitted commit. A separate smoke test proves Relate's persistence on the judge's machine: reopen in a new process, search after reload, crash recovery and writer locking.

### Challenges
- **Equivalent mutants.** A mutation tester that counts harmless changes as catches flatters every suite, so we built equivalent controls into the operator set and report false alarms as a defect.
- **Separating "missed" from "not looking".** That needed rules to declare their footprint, and it is the most useful output of the tool.
- **Cypher dialect differences.** Relate is stricter than Neo4j about mixing aggregates with non-grouped variables, which taught us to write every count through `WITH`.
- **Not overclaiming `suggest`.** We report in-sample and held-out numbers side by side.

### What's next
- Infer footprints from the Cypher plan instead of trusting declarations.
- Multi-edit (coordinated) mutants.
- Run the same suite against Neo4j/Aura through `relate pull`.
- A GitHub Action that comments the survivor map on any pull request that changes a rule file.

---


## Devpost form answers

Copy each field as-is. Character counts are checked in the repo's tests where the form
publishes a limit.

**Project name (≤ 60):** `Mutagraph` — 9 characters.

**Elevator pitch / tagline (≤ 200):** the Tagline above — 173 characters.

**Which Relate mode does your project use?**
*Single file* for the graph under test, *Directory (JSON codec)* for the results ledger.

**Recommendation:** Single file, if you are picking one. It is what the demo's target
store is (`examples/loto/plant.rl`), it is one portable file the quickstart builds in a
second, and it is what a judge can open with a single `relate --database …` call. The
directory store is the better choice for the *ledger* specifically, because a JSON
codec directory is a readable, diffable set of files in git and survives the process
that wrote it.

**Path to the persistent store in this repo:** `examples/loto/sample-ledger/`
(directory store, JSON codec — `graph.json` plus `manifest.json`).

That is a real, committed ledger from the quickstart run (seed 7, 120 mutants, 179
nodes). It is byte-stable: `SOURCE_DATE_EPOCH=1790000000` pins the only two
non-deterministic fields (the run's `created` stamp and its id suffix), and
`tests/test_ledger.py::test_the_committed_sample_ledger_regenerates_byte_for_byte`
rebuilds it and compares the whole tree. To regenerate:

```bash
SOURCE_DATE_EPOCH=1790000000 uv run mutagraph run \
    --store examples/loto/plant.rl --checks examples/loto/checks.json \
    --seed 7 --n 120 --ledger examples/loto/sample-ledger \
    --report /tmp/report.json
```

Open it read-only, with no build step:

```bash
DO_NOT_TRACK=1 relate --database examples/loto/sample-ledger --read-only --markdown "
MATCH (m:Mutant {class: 'SURVIVED_UNGUARDED'})-[:TOUCHES]->(f:Footprint)
WHERE NOT coalesce(f.descriptive, false) AND NOT EXISTS { (:Check)-[:READS]->(f) }
RETURN f.key AS footprint, count(m) AS survivors ORDER BY survivors DESC, footprint"
```

→ five rows summing to the 12 blind spots the run reported.

**Why did you choose this mode?** A single file makes the thing being tested one
portable artefact a judge can open in one command, while a directory store with the
JSON codec makes the *results* readable, diffable and queryable after the process that
wrote them has exited — which is the whole point of a ledger you hand to an agent.

**Built with (≤ 25 tags):** `python`, `relate`, `relate-db`, `cypher`, `neo4j`, `mcp`,
`mutation-testing`, `graph-database`, `uv`, `pytest`, `html`, `css` — 12 tags.

### About the project (Markdown for the Devpost body)

**Inspiration.** Every team building on a graph now writes guard rules: a lock must
belong to whoever did the work, a belief must cite a source the agent consulted. Those
rules are trusted the moment they return no rows. Unit tests have had an answer to that
for decades — mutation testing — and graph rule suites had nothing. The other entries in
this hackathon are checkers; this audits the checkers.

**What it does.** Mutagraph takes a Relate store and a suite of Cypher checks, applies
hundreds of small realistic corruptions to a private clone (a deleted `LOCKED` edge, a
backdated training date, an inspector swapped for the person they inspect), re-runs every
check after each one, and rolls back. Each survivor is classified as a rule that looked
and missed, or a part of the graph no rule reads. The results are a Relate graph, so
"what does nobody watch?" is a Cypher query and an agent can ask it over MCP. `suggest`
then mines the survivors for new guard rules, deterministically and with no model, and
replays the deck to show the before → after.

**How we built it.** The engine drives the embedded Python `relate-db` engine directly:
one transaction per mutant, a clone per campaign, read-only opens for hashing, and a
JSON-codec directory store for the ledger. Every number in the README is enforced by
`eval.sh`, which compares the tool's output against a frozen reference implementation
(agreement 200/200) and a frozen 200-mutant deck. Writing the paper trail was as much
work as the tool: the claim markers in the README are parsed and checked, so a stale
number fails the build.

**Challenges.** Three stand out. Version skew between the `relate` CLI and the pinned
engine made CLI-built stores unreadable, so stores are built in-process by the pinned
engine. "Unguarded" turned out to mean two different things — 12 actionable blind spots
versus 23 including properties the suite declares descriptive — and the HTML, the CLI and
the ledger query disagreed until the declaration itself was stored on `Footprint` nodes.
And the first version of `suggest` scored well by proposing rules that only tested for
null or type, which read a footprint without being able to notice a change; replacing
them with value-pinning rules lowered our headline from 92% to 88% and that is the number
we ship.

**Accomplishments.** Every documented number reproduces from a fresh clone; the tool
says where the blind spots went rather than implying they were caught (12 → 9: three
caught, nine still unread); and it measures its own mined rules against valid growth
(5 of 52 fire on a new employee or a new machine), naming the snapshot families instead
of hiding them.

**What we learned.** Honest measurement is cheaper than defending a bad number. The
equivalent-control idea — mutants that *should* change nothing — was the single most
useful design decision, and it caught real bugs in the check suites themselves.

**What's next.** A GitHub Action so a graph guard suite can be mutation-tested in CI; a
pluggable operator set per domain; and benchmarking beyond tens of nodes, which is the
honest limit today.

**AI disclosure.** Built with AI coding agents under human direction. DeepSeek v4.1 Flash
and GPT-6.2 Astra wrote most of the implementation and tests; Claude Opus 5.5 wrote the
specification, the benchmark design and the documentation. A human chose the problem, set
the acceptance gates, and reviewed every result. The demo video is assembled by our video
tool from real terminal runs, with synthetic narration; it is labelled as such.

## Built with
python · relate · relate-db · cypher · neo4j · mcp · mutation-testing · graph-database · uv · pytest · html · css

## Relate capabilities used
| Capability | Where |
|---|---|
| Embedded Python engine (`relate-db` 1.5.0) | all of `src/mutagraph/` |
| Single-file `.rl` store | the target graph (`examples/loto/plant.rl`) |
| Directory store, JSON codec (`graph.json`) | the ledger: persistent and diffable in git |
| Transactions + rollback | one per mutant |
| `relate clone` | private working copy; the source is never opened for writing |
| Read-only opens | source hashing, ledger exploration, MCP |
| Cypher: multi-hop patterns, `EXISTS {}` / `COUNT {}` subqueries, `UNION`, date arithmetic, parameters | the check suites and ledger queries |
| `relate` CLI (`query --markdown`, `info`, `--read-only`) | build scripts and "Explore the ledger" |
| `relate serve --mcp stdio --read-only` | agents query the ledger (`read_cypher`, `get_schema`) |

## Third-party tools, data and AI disclosure
- **Libraries:** relate / relate-db 1.5.0 (Apache-2.0), pytest (MIT). Tooling: uv.
- **Data:** 29 CFR 1910.147 clause text from eCFR (US government work, public domain), retrieved 2026-12-07. The plant and agent-memory data are synthetic, and so are all people in them.
- **No LLM or paid service at run time.** Mutagraph calls no hosted model and needs no API key. `suggest` is deterministic.
- **AI-assisted development.** The project was built with AI coding agents under human direction:
  - **DeepSeek v4.1 Flash** and **GPT-6.2 Astra**: most of the implementation, the tests, and the rule-synthesis experiment.
  - **Claude Opus 5.5**: specification, benchmark design, documentation and the report design.

  A human chose the problem, set the acceptance gates (the frozen `eval.sh`) and reviewed the results. We are responsible for all of it.
- **Prior work:** the idea of fault-injecting a knowledge graph comes from the author's earlier InsightOn Graph-RAG evaluation (`sabotage.py`). No code was reused.

## Contest-period statement
Mutagraph was started during the contest period. The repository's first commit is dated 2026-12-07, after the 2026-11-11 start date, and all code, data and documentation were created after that date.

## Licence
Apache-2.0.
