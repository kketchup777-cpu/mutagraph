# DESIGN.md: the Mutagraph HTML report

Owner: Opus-Architect-Judge. Implementer: `src/mutagraph/report.py` (one static HTML file; inline CSS; at most ~40 lines of inline JS; no external fonts, scripts or images; works from `file://` with no network).

## 0. Why this page exists

A judge opens `out/report.html` after running the quickstart. In **five seconds** they should understand one sentence: *"this suite catches X% of realistic corruptions, and here are the parts of the graph nobody is watching."* The signature object is the **survivor map**. Everything else on the page supports it.

Audit of the current render (`eaef6fc`, quickstart seed 7, screenshots at 1440 and 390 px):

| Issue | Seen | Fix in this spec |
|---|---|---|
| 390 px: KPI cards and the map overflow the viewport, so the page scrolls sideways | yes | §5 |
| Check column headers are rotated 90°, 200 px tall, and hard to read | yes | §3.3 short ids + legend |
| Blind-spot rows have an empty grid to the right, so the most important rows look like empty space | yes | §3.4 full-width hatched band |
| Red `0` cells (check reads the footprint but missed) look the same as blind spots | yes | §2 colour roles |
| Graph and naive checks are interleaved with no separator | yes | §3.3 groups |
| No before → after view after `suggest --verify` | n/a | §4 (only when data exists) |

## 1. Layout (1440 px desktop)

Single column, `max-width: 1200px`, centred, side padding 32 px. From top to bottom:

1. **Header** (§3.1): title, one-line verdict, run metadata.
2. **KPI strip** (§3.2): exactly 4 tiles.
3. **Survivor map** (§3.3–3.4): the signature object, about 60% of the first two screens.
4. **Blind spots, explained**: one card per unguarded footprint, with an example mutant and the suggested check (§3.5).
5. **All survivors**: the existing `<details>` list, collapsed by default.
6. **Footer**: how to reproduce (the exact `mutagraph run …` command line from the run), relate version, ledger path, plus the line "query this ledger: `relate --database <ledger> --read-only "…"`".

## 2. Colour, type and tokens

Keep the existing dark theme. Every colour has exactly one meaning:

| Token | Hex | Meaning (only this) |
|---|---|---|
| `--bg` | `#0d1117` | page |
| `--panel` | `#141b24` | tiles, cards, map body |
| `--line` | `#243040` | 1 px rules |
| `--ink` | `#e6edf3` | primary text |
| `--muted` | `#8b97a6` | secondary text (≥ 4.5:1 on `--bg`) |
| `--kill` | `#2ea043` | corruption noticed |
| `--leak` | `#d29922` | read but missed (guarded survivor) |
| `--blind` | `#f85149` | nobody reads it (unguarded); also the hatch |
| `--equiv` | `#58a6ff` | equivalent controls only (never a score) |
| `--added` | `#a371f7` | a check proposed by `suggest` (§4) |

Map cell fill is a 5-step ramp **from `--leak` to `--kill`**, by the share of mutants on that footprint that this check killed:

| Share | Fill |
|---|---|
| 0 | `#3a2a10` |
| 1–33% | `#6b4e12` |
| 34–66% | `#9a7a1a` |
| 67–99% | `#4f8a2a` |
| 100% | `#2ea043` |

- Red never appears inside the ramp; red is reserved for blind spots.
- A check that does not read the footprint gets an empty cell (`--panel`, with a 1 px dot `#243040` centred).
- Text on fills: `#0d1117` when fill luminance > 0.35, else `--ink`.

Typography:
- System UI stack for prose: `-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`.
- `ui-monospace, SFMono-Regular, Menlo, monospace` for footprint keys, ids, numbers and Cypher.
- Scale: 32/1.15 title, 18 section heads, 15/1.55 body, 13 table, 11 labels (uppercase, letter-spacing .07em).
- Tabular numerals (`font-variant-numeric: tabular-nums`) everywhere a number appears.

## 3. Components

### 3.1 Header
- `h1`: **"Mutation report"**, followed by a muted check-suite file name (`examples/loto/checks.json`).
- **Verdict line**, 18 px, built from data:
  > "Graph rules caught **55.5%** of 110 realistic corruptions. **23** touched parts of the graph no rule reads."

  The numbers are coloured `--kill` / `--blind`. With zero unguarded survivors the second sentence becomes "No blind spots: every corrupted footprint is read by at least one rule." If `EQUIVALENT_FALSE_ALARM > 0`, append a third sentence in `--blind`: "**N** harmless changes were flagged (false alarms)."
- **Metadata**, mono 12 px, muted: run id · relate version · store hash (first 12 characters) · checks hash · seed/n or spec file · median ms/mutant.

### 3.2 KPI strip
Four tiles in a `grid-template-columns: repeat(4, 1fr)` with a 12 px gap. Each tile holds a big number (28 px, 650) and a label (11 px uppercase).

| Tile | Big number | Label |
|---|---|---|
| 1 | graph kill rate (`--kill`) | caught by graph rules |
| 2 | naive kill rate (`--ink`) | caught by count rules |
| 3 | `SURVIVED_UNGUARDED` (`--blind`) | blind-spot mutants |
| 4 | `EQUIVALENT_OK / equivalent total`, e.g. `10/10` | harmless changes ignored; turns `--blind` if any false alarm |

Mutants/semantic/killed totals move into the metadata line; they are context, not verdicts.

### 3.3 Survivor map (signature object)

The map is a CSS grid, not a `<table>`, for sticky behaviour. Columns:

```
[ footprint 260px | caught 64px | bar 120px | G1 … G9 (28px each) | gap 12px | N1 … N5 (28px each) ]
```

- **Check columns** use the short id only (`G1`, `N3`): horizontal, mono 11 px, never rotated. A group label sits above each group: "GRAPH RULES" / "COUNT RULES", 10 px muted, with a 1 px `--line` bracket. The full name and the cited clause go into `title=` and into the **check legend** under the map: a two-column `dl` (`G5` → `authorized-retrained · 1910.147(c)(8)`).
- **Column hover/focus** highlights the column (`background: rgba(230,237,243,.04)`) and its legend entry.
- **Rows** are one per footprint touched by at least one semantic mutant. Sort order:
  1. Blind spots, by survivors desc.
  2. Guarded rows, by kill share asc (worst first).
  3. Fully killed rows.
  4. Equivalent-only rows, last and muted, labelled "controls only".
- **Footprint cell**: the key in mono, with the prefix muted (`R:`, `P:`, `RP:`, `L:`) and the name in `--ink`. Examples: `R:`**`SATISFIES`**, `RP:TRAINED_ON.`**`date`**.
- **Caught cell**: `killed/total` in mono, right-aligned.
- **Bar cell**: a 120×6 px stacked bar of killed (`--kill`) / guarded survivors (`--leak`) / unguarded (`--blind`). This lets the eye read the column without parsing numbers.
- **Matrix cell**: fill from the §2 ramp, with the number of mutants this check killed, centred, 11 px. Hover/focus shows a tooltip such as "G2 read R:HAS_SOURCE and caught 6 of 15", via `title` plus a CSS `:focus-visible` outline. Cells are `tabindex=0` only when they hold data.
- **Row height** 30 px; zebra off; a 1 px `--line` between rows; the header row is sticky to the top of the map container.

### 3.4 Blind-spot rows
A blind-spot row spans the whole matrix area (`grid-column: 4 / -1`) with one band:
- Background is a 45° hatch: `repeating-linear-gradient(45deg, rgba(248,81,73,.22) 0 6px, transparent 6px 12px)`, with a 1 px `--blind` top and bottom border.
- Centred text in `--blind`, 11 px uppercase: **"NO RULE READS THIS · 3 SURVIVORS"**.
- The footprint cell gets a 3 px `--blind` left border.

This makes the blind spots the loudest object on the page, which is the point.

### 3.5 Blind-spot cards
Below the map is a 2-column grid of cards, one per unguarded footprint (max 12; then "+N more" linking to the survivors list). Each card shows:
- The footprint, in large mono.
- The survivor count.
- One example mutant (`explain`-style: `target` line and op).
- **"Close it"**, the deterministic suggestion text. When a suggest run exists, show its Cypher in a `<pre>` (13 px mono, `--panel` darker `#0a0f15`, max 6 lines, then a fade and "show all").
- One ready-to-paste ledger query, so the reader can see the graph doing the work:
  `MATCH (m:Mutant)-[:TOUCHES]->(:Footprint {key: 'R:SATISFIES'}) RETURN m.id, m.target`

### 3.6 States
| State | Rendering |
|---|---|
| Zero survivors | Map still renders; verdict "Every semantic mutant was caught." Blind-spot cards section replaced by one muted line |
| Zero unguarded | No hatched rows; tile 3 shows `0` in `--kill` |
| False alarms > 0 | Tile 4 `--blind`. A dedicated "False alarms" card section *above* the map, listing each equivalent mutant and the check that fired. This is a suite defect and must not be buried |
| Clean-graph check error (exit 4 path) | Report is not produced; nothing to design |
| > 40 footprints | Show the first 40 rows plus a "show all N footprints" `<details>` |
| > 20 checks | Matrix scrolls horizontally inside its container (§5), with sticky first three columns |

## 4. Before → after (only when `suggest --verify` data is passed to the renderer)

`report.py` gets an optional `after` report. When present:
- **Header verdict** becomes "Graph rules caught **62.5% → 92.3%**. Blind-spot mutants **10 → 0**. False alarms **0 → 0**."
- **KPI tiles** show `before → after` with the arrow in `--muted` and the after value coloured.
- **Map:** proposed checks appear as an extra column group "PROPOSED" (ids `S01…`), with a 1 px `--added` header underline. Their cells use the same ramp. Rows that were blind spots and are now caught keep a thin hatched left edge (6 px) so the reader can see what was fixed.
- **Collapse rule:** if more than 20 proposed checks are added, the group collapses to one aggregate column "S×60" (the kills of any proposed check), with an expand toggle. This keeps the map readable with the 60-rule LOTO set.

## 5. 390 px (phone) behaviour

The hard rule is **no page-level horizontal scroll** (`html, body { overflow-x: hidden }` must *not* be the fix; the layout has to fit).

- Side padding 16 px. h1 24 px. The verdict line is 16 px.
- KPI strip: `grid-template-columns: repeat(2, 1fr)`, gap 8 px, big number 22 px.
- **Survivor map becomes a list.** Below 720 px, each footprint is a card row instead of a matrix row:
  ```
  R:SATISFIES                              0/3
  [██████████████ hatched red bar ███████]
  NO RULE READS THIS
  ```
  ```
  R:HAS_SOURCE                             6/15
  [▇▇▇▇▇▇ green|amber ▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇]
  G1 0/15 · G2 6/15                 ← chips, ramp-coloured
  ```
  Chips are 11 px mono, 6 px radius, wrap onto lines, and are only shown for checks that read the footprint.
- The full matrix stays available behind "Show matrix" (`<details>`), inside a container with `overflow-x: auto` and the footprint column `position: sticky; left: 0` on `--panel`.
- Blind-spot cards stack to one column; `<pre>` blocks scroll horizontally inside themselves.
- Tap targets are ≥ 40 px tall.

## 6. Accessibility and print
- **Colour is never the only signal.** Blind spots carry the hatch plus the text; cells carry numbers; bars have an `aria-label` ("6 caught, 9 missed, 0 unguarded").
- **Contrast:** body ≥ 4.5:1; cell numbers ≥ 4.5:1 against their fill (use the text-colour rule in §2).
- `prefers-reduced-motion`: no transitions. There are no animations anyway.
- `@media print`: white background, `--panel` → `#f6f8fa`, hatch kept, and the map is allowed to break across pages by row.

## 7. Acceptance (DeepSeek: check before claiming done)
1. Render the quickstart run. Screenshot at 1440×1800 and 390×2400 with headless Chrome:
   `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --window-size=390,2400 --screenshot=out/m.png file://$PWD/out/report.html`
2. At 390 px, `document.documentElement.scrollWidth <= 390` (check with `--dump-dom` plus a tiny inline script, or by eye on the screenshot: nothing clipped at the right edge).
3. The first 900 px at 1440 show: verdict line, 4 tiles, the map header, and at least the first 3 blind-spot rows hatched.
4. No check header is rotated. Every check id has a legend entry with full name and clause.
5. The file is self-contained: `grep -E "https?://" out/report.html` returns only links in the footer prose.
6. `./eval.sh` stays at 100. The report JSON is unchanged by any of this; only the HTML changes.
