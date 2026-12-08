# Video script: Mutagraph (1:55, hard stop before 2:00)

The video is auto-assembled by our video tool: real terminal output, recorded by
running the commands below, with synthetic narration. Every number on screen comes
from the command in the same shot — the tool runs them for real, and the
`docs/img/` screenshots of the same runs are committed, so the footage and the
repository can be checked against each other.

Structure: 8 scenes, ~14 s each. Terminal left (60% of frame), the report right.
1920×1080, dark terminal, font ≥ 20 pt, prompt short (`$`), `clear` between scenes.

## Prep (off camera)

```bash
cd mutagraph && uv sync
bash examples/loto/build.sh
rm -rf .mutagraph out
uv run mutagraph --version          # warm the uv cache so the first shot isn't slow
```

Rehearse once and confirm each number below. If one differs, the script is wrong —
re-run and update the script, never the footage.

## Script

| Time | On screen | Command actually run | Narration |
|---|---|---|---|
| 0:00–0:12 | `checks.json`, the `G6-lock-accountability` Cypher | (none) | "Agents now trust rules like this one: every lock on a work order must belong to someone who did the work. Written once, trusted forever. Would it notice if the graph were wrong?" |
| 0:12–0:26 | Terminal | `bash examples/loto/build.sh` → `built examples/loto/plant.rl — 36 nodes, 57 relationships` | "Here is a plant's OSHA lockout/tagout program in one Relate file, linked to the regulation's text." |
| 0:26–0:46 | Terminal | `uv run mutagraph run --store examples/loto/plant.rl --checks examples/loto/checks.json --seed 7 --n 120 --ledger .mutagraph/ledger --report out/report.json --html out/report.html` → `120 mutants · 110 semantic · graph kill 55.5% · naive kill 1.8% · 23 unguarded (12 blind · 11 descriptive) · median 0.8 ms/mutant` | "Mutagraph corrupts a private clone a hundred and twenty ways: a deleted lock, a backdated training date, an inspector swapped for the person they inspect. Each change goes in a transaction, every rule re-runs, the change rolls back, under a millisecond. The graph rules catch fifty-five percent. The count rules catch under two." |
| 0:46–1:02 | Browser: `out/report.html`, scroll verdict → survivor map, pause on the hatched rows | open the generated file | "This is the survivor map. Rows are parts of the graph, columns are rules. The hatched rows are blind spots: twelve corruptions no rule even reads. Lock serials. Energy-source kind. Which employees a machine affects." |
| 1:02–1:18 | Terminal | `uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025` → `target (E2)-[:AFFECTED_BY {rid: r37}]->(M1)`, `readers none` | "Here is one. Deleting the link between this employee and the press changes no rule's result. OSHA requires affected employees be notified, and nothing checks it." |
| 1:18–1:34 | Terminal | `uv run mutagraph survivors --ledger .mutagraph/ledger --unguarded` → `12 survivor(s) · 12 blind spot(s) · 11 descriptive · 23 unguarded in total` | "And this is not a log file. It is a Relate graph: mutants touch footprints, checks read footprints. 'What does nobody watch?' is one Cypher query. So is 'which rule is the only thing standing between us and disaster?'" |
| 1:34–1:52 | Terminal | `uv run mutagraph suggest --store examples/loto/plant.rl --checks examples/loto/checks.json --ledger .mutagraph/ledger --out out/checks.augmented.json --verify --seed 7 --n 120` → `graph kill 61/110 (55.45%) → 90/110 (81.82%)`, then `blind spots 12 → 9: caught 3 · 9 still unread (plus 11 descriptive, intentionally unread, not targeted)`, then `legitimate-change false alarms 5/52 ... (families that fired: degree)` | "Suggest mines the survivors for new guard rules, with no model, and replays the same corruptions: fifty-five to eighty-two percent, zero false alarms on the cosmetic controls. But read the next two lines. Only three of the twelve blind spots are actually caught; nine are still unread. And five of the new rules fire on a day when nothing is wrong — a new employee, a new machine. Those are snapshot rules, and it says so." |
| 1:52–1:55 | Title card: `Mutagraph — mutation testing for graph rules · github.com/kketchup777-cpu/mutagraph` | (none) | "Mutagraph. Who checks the checks?" |

## Number provenance

Every figure spoken appears on screen in the same shot. Nothing is quoted from a
benchmark in the narration, so nothing has to be taken on trust.

- Scene 3: `55.5% / 1.8% / 23 unguarded (12 blind · 11 descriptive)` — quickstart, seed 7, n 120.
- Scene 6: `12 survivor(s) · 12 blind spot(s) · 11 descriptive · 23 unguarded in total`.
- Scene 7: `55.45% → 81.82%`, `blind spots 12 → 9`, `legitimate-change false alarms 5/52 (degree)`.

"Blind spot" means one thing throughout the video: 12, the actionable unguarded
count. 23 is "unguarded", which includes the 11 descriptive footprints, and the
narration says "twelve" only when the screen says twelve.

The frozen-deck benchmark (62.5% → 88.1%, 0/32) is deliberately **not** in the video.
It needs `./eval.sh` and a different suite; putting it beside a quickstart terminal
is how the earlier cut ended up with footage and narration that disagreed.

## Screenshots for the Devpost gallery

All seven images in `docs/img/` exist and are committed. The two report renders are
taken from the published page (`https://kketchup777-cpu.github.io/mutagraph/report.html`)
with ego lite on a real 1440 px viewport and a real 390 px mobile emulation — not
`--window-size`, which headless Chrome clamps to a 500 px minimum and so produces a
clipped phone shot:

- `docs/img/report-desktop.png` — 1440×900, viewport: verdict, four tiles, the top of
  the survivor map with its hatched blind-spot rows.
- `docs/img/report-phone.png` — full page at 390 CSS px. At that width
  `document.documentElement.scrollWidth == clientWidth == 390`, so nothing is clipped
  and the page does not scroll sideways; the map becomes one card per footprint.
  Rendered at device pixel ratio 2 (780 px wide) and palette-quantized to 128 colours
  (0.5 MB). ego lite writes PNGs at CSS size, so the 2× surface is captured through
  `Page.captureScreenshot` with `clip.scale = 1`: the device pixel ratio supplies the
  pixels and the clip stays in CSS units.

The terminal scenes are rendered by `scripts/render_terminal_shots.py`, which runs each
command in a clean copy of the tree, captures what it printed, and writes two files:

- `docs/img/<scene>.png` — the terminal image;
- `docs/img/<scene>.txt` — the exact transcript that was rendered.

The `.txt` is committed so the image can be checked rather than trusted:
`tests/test_docs_shots.py` re-runs every scene and compares the text (masking timings
and medians, which differ per machine). A stale screenshot therefore fails the suite.

1. `explain.png` — `mutagraph explain --mutant s7-m025`.
2. `ledger-query.png` — the README's blind-spot Cypher, returning the five rows that
   sum to the 12 blind spots `run` reports.
3. `suggest-verify.png` — the `suggest --verify` block, including the blind-spot split
   and the legitimate-change line.
4. `mcp-ledger.png` — the real `relate serve --mcp` server answering `read_cypher`.
5. `eval.png` — the last lines of `./eval.sh`, ending in `SCORE 100.0`.

```bash
python3 scripts/render_terminal_shots.py            # render all five
python3 scripts/render_terminal_shots.py --check    # compare only, no browser needed
python3 scripts/render_terminal_shots.py explain    # one scene
```

A multi-line command is drawn with one prompt and indented continuations, keeping the
authored backslashes — a shell would print a `>` marker per line, which reads as noise
in a still image.

## Upload checklist

- Video 1–2 minutes, public or unlisted, playable without login. No copyrighted music.
- The repository is public with the `relate` topic before the link goes on Devpost.
- The README quickstart re-run from a fresh clone with `rm -rf .venv .mutagraph out`.
