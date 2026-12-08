# Demo video script: Mutagraph (≤ 2:00)

The video is a screen recording: a terminal (left, about 60% of the width) and a browser (right). It has a voice-over and no face on camera. Record at 1920×1080.

Terminal settings:
- font 20 pt or larger, dark theme;
- prompt shortened to `$`;
- `export PATH="$HOME/.local/bin:$PATH" DO_NOT_TRACK=1` already run;
- `clear` before each scene.

## 1. Prep (off camera)

```bash
cd mutagraph && uv sync
bash examples/loto/build.sh
rm -rf .mutagraph out
# Warm the uv cache so the first `uv run` isn't slow on camera:
uv run mutagraph --version
# Pre-build the agent-memory demo so scene 6 is instant:
bash examples/agent_memory/demo.sh >/dev/null
```

- Open `examples/loto/checks.json` in an editor tab, scrolled to `G6-lock-accountability`.
- Have the MCP client ready (Claude Code with `relate serve --mcp stdio --database .mutagraph/ledger --read-only` registered as server `mutagraph-ledger`).
- Do one full rehearsal run and confirm the numbers below. If any number differs, update the voice-over, not the footage.

## 2. Script

| Time | On screen | Command / action | Voice-over (≈ 150 wpm) |
|---|---|---|---|
| 0:00–0:12 | Editor: `checks.json`, `G6-lock-accountability` Cypher visible | (none) | "Agents now trust Cypher rules like this one: every lock on a work order must belong to someone who did the work. Rules like this get written once and trusted forever. Would they notice if the graph were wrong?" |
| 0:12–0:20 | Terminal | `bash examples/loto/build.sh` → `built examples/loto/plant.rl — 36 nodes, 57 relationships` | "Here's a plant's OSHA lockout/tagout program in one Relate file, linked to the regulation's actual text." |
| 0:20–0:38 | Terminal | `uv run mutagraph run --store examples/loto/plant.rl --checks examples/loto/checks.json --seed 7 --n 120 --ledger .mutagraph/ledger --report out/report.json --html out/report.html` → summary line `graph kill 55.5% · naive kill 1.8% · 23 unguarded (12 blind · 11 descriptive) · median 0.7 ms` | "Mutagraph corrupts a private clone 120 ways: deleted locks, backdated training, swapped inspectors. Each change goes in a transaction, every rule re-runs, and the change rolls back, in under a millisecond. The graph rules catch 55%. The simple count rules catch under 2%." |
| 0:38–0:55 | Browser: `out/report.html`, scroll slowly from the verdict to the survivor map; pause on the hatched rows | open file | "This is the survivor map. Rows are parts of the graph, columns are rules. The hatched rows are the blind spots — no rule even reads them. Lock serials. Energy-source kind and magnitude. Which employees a machine affects, and whether an inspection satisfies the clause it cites." |
| 0:55–1:10 | Terminal | `uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025` | "Here's one. Deleting the link between this employee and the press changes no rule's result. OSHA requires affected employees to be notified, and nothing checks it." |
| 1:10–1:28 | Terminal | the **Blind spots** query from README "Explore the ledger", then the **Load-bearing checks** query | "The results aren't a log file. They're a Relate graph: mutants touch footprints, and checks read footprints. 'What does nobody watch?' is one Cypher query, and so is 'which rule is the only thing between us and disaster?'" |
| 1:28–1:40 | Claude Code pane, MCP server `mutagraph-ledger` | prompt: *"Using the mutagraph-ledger tools, which footprints have no reader, and which check should I write first?"*; show the `read_cypher` call and the answer | "Serve it over MCP and your agent can ask the same questions, read-only." |
| 1:40–1:55 | Terminal | `uv run mutagraph suggest --store examples/loto/plant.rl --checks examples/loto/checks.json --ledger .mutagraph/ledger --out out/checks.augmented.json --verify --seed 7 --n 120` → `graph kill 61/110 (55.45%) → 90/110 (81.82%)`, then `blind spots 23 → 20: caught 3 · 20 still unread`, then `0/10` false alarms | "Then suggest mines the survivors for new guard rules — no LLM — and replays the same corruptions. On this seed the catch rate goes from 55 to 82 percent, with zero false alarms. Read the middle line carefully: only three of the twenty-three blind spots are actually caught. Twenty are still unread — the mined rules cover a different part of the graph. So the count falls from 23 to 20, not to zero. It works on an agent-memory graph too." |
| 1:55–2:00 | Title card: `Mutagraph — mutation testing for graph rules · github.com/kketchup777-cpu/mutagraph · built on Relate` | (none) | "Mutagraph. Who checks the checks? Now you can." |

**Numbers in the voice-over.** Every number spoken in this table appears on screen in the same shot, from the same command; there are no benchmark figures in the voice-over, so nothing has to be taken on trust.

- Scene 2 (0:20): `55.5% / 1.8% / 23 unguarded (12 blind · 11 descriptive)` — quickstart, seed 7, n 120.
- Scene 6 (1:40): `55.45% → 81.82%`, `blind spots 23 → 20: caught 3 · 20 still unread`, `0/10` — the same seed and n, so the two scenes are comparable. Note this is the *weaker* of the two results and the voice-over says so; the frozen deck (`10 → 0: caught 7 · 3 now read but still missed`) is the stronger one and is not voiced, because it needs `./eval.sh` and a different suite.
- The frozen-deck figures (62.5% → 88.1%, 0/32, and the 7-caught/3-still-missed split) belong to `./eval.sh` and `SUBMISSION.md`. They are deliberately *not* voiced here: they come from a different suite (`eval/frozen/checks.json`) and putting them next to a quickstart terminal would be the mismatch this scene used to have.
- Re-record this scene if a number changes; do not overdub one set of values over another.

**Cut list if over time:** drop the MCP scene (1:28–1:40) first and keep the CLI ledger queries. The Relate graph doing the work is worth more points than the agent shot.

## 3. Screenshots for Devpost

All seven images in `docs/img/` exist and are committed. The two report renders
come from Playwright with a real device profile (not `--window-size`, which
headless Chrome clamps to a 500 px minimum and so produces a clipped phone shot):

- `docs/img/report-desktop.png` — 1440×900, viewport only: verdict, four tiles and
  the top of the survivor map with its hatched blind-spot rows.
- `docs/img/report-phone.png` — iPhone 12 profile at 390 CSS px, full page. At that
  width `document.documentElement.scrollWidth == clientWidth == 390`, so nothing is
  clipped and the page does not scroll sideways; the map becomes one card per
  footprint. Saved at device pixel ratio 2 (780 px wide) and palette-quantized to
  128 colours, which is why it is 0.5 MB rather than 1.5 MB.

To regenerate them (needs Node and `npx playwright`):

```bash
uv run mutagraph run --store examples/loto/plant.rl --checks examples/loto/checks.json \
    --seed 7 --n 120 --ledger .mutagraph/ledger --report out/report.json --html out/report.html
node --input-type=module -e '
import { chromium, devices } from "playwright";
const url = "file://" + process.cwd() + "/out/report.html";
const b = await chromium.launch();
for (const [name, opts, full] of [
  ["report-phone.png", { ...devices["iPhone 12"], viewport: { width: 390, height: 844 },
                         deviceScaleFactor: 2 }, true],
  ["report-desktop.png", { viewport: { width: 1440, height: 900 } }, false],
]) {
  const ctx = await b.newContext(opts);
  const p = await ctx.newPage();
  await p.goto(url);
  await p.screenshot({ path: "docs/img/" + name, fullPage: full });
  await ctx.close();
}
await b.close();'
```

The terminal scenes below are captured by `scripts/capture_docs_images.sh`, which
runs each command and screenshots the output it just produced — the images are
transcripts, not mock-ups. Re-run it after changing any command's output:

```bash
bash scripts/capture_docs_images.sh                          # all scenes
bash scripts/capture_docs_images.sh explain suggest-verify   # just these
```

1. `explain.png` — `mutagraph explain --mutant s7-m025`.
2. `ledger-query.png` — the README's blind-spot Cypher, returning exactly the five
   rows that sum to the 12 blind spots `run` reports.
3. `suggest-verify.png` — the `suggest --verify` before → after block, including the
   blind-spot split line.
4. `mcp-ledger.png` — the real `relate serve --mcp` server answering `read_cypher`
   with the read-only notice visible.
5. `eval.png` — the last lines of `./eval.sh`, ending in `SCORE 100.0`.

## 4. Upload checklist
- Video ≤ 2:00, public or unlisted on YouTube or Vimeo, playable without login. No copyrighted music.
- The repository is public and has the `relate` topic before the video link goes on Devpost.
- The README quickstart has been re-run from a fresh clone on a second machine, or in a fresh directory, with `rm -rf .venv .mutagraph out`.
