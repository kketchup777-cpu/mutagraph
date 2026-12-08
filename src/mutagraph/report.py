"""Report writers: a byte-stable JSON report and a static HTML survivor map.

The JSON report is the interchange format — ``eval.sh`` and any downstream tool
reads it. It is stable across runs: mutants keep spec order, keys are written in
a fixed order, and timings are the only field that moves.

The HTML report is the human artefact, built to DESIGN.md. Its signature object
is the **survivor map**: one row per footprint, one column per check, each cell
coloured by the share of mutants on that footprint this check caught. The
deliberate choices, and why:

* The map is a CSS grid, not a table, so the header row can stick and a phone
  layout can reflow it to cards without a second renderer.
* Colour has exactly one meaning per token (DESIGN.md §2). Red is only ever
  "nobody reads this", never "low score", so a reader can trust red at a glance.
* Blind spots get a full-width hatched band with the words in it, because they
  are the point of the page and must be the loudest object on it.
* A footprint the author declared ``descriptive`` is *not* a blind spot and is
  not counted as one. It renders muted, labelled "intentionally unread".
"""

from __future__ import annotations

import html
import json
import os
from typing import Iterable, Sequence

__all__ = [
    "build_report",
    "write_json_report",
    "write_html_report",
    "render_html",
    "CLASS_ORDER",
]

CLASS_ORDER = (
    "KILLED",
    "SURVIVED_GUARDED",
    "SURVIVED_UNGUARDED",
    "EQUIVALENT_FALSE_ALARM",
    "EQUIVALENT_OK",
)

_CSS = """
:root{
  --bg:#0d1117;--panel:#141b24;--deep:#0a0f15;--line:#243040;
  --ink:#e6edf3;--muted:#8b97a6;
  --kill:#2ea043;--leak:#d29922;--blind:#f85149;--equiv:#58a6ff;--added:#a371f7;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,monospace;
  --sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 var(--sans);
  -webkit-text-size-adjust:100%}
.wrap{max-width:1200px;margin:0 auto;padding:44px 32px 80px;overflow-wrap:break-word}
h1{font-size:32px;line-height:1.15;margin:0 0 4px;letter-spacing:-.02em;font-weight:650}
h2{font-size:18px;margin:40px 0 12px;letter-spacing:-.01em;font-weight:640}
.suite{color:var(--muted);font-size:14px;font-family:var(--mono);margin:0 0 18px}
.verdict{font-size:18px;line-height:1.5;margin:0 0 14px;max-width:70ch}
.verdict b{font-weight:650}
.v-kill{color:var(--kill)}.v-blind{color:var(--blind)}.v-muted{color:var(--muted)}
.meta{font:12px/1.7 var(--mono);color:var(--muted);margin:0;word-break:break-word}
.meta span+span::before{content:" · ";color:var(--line)}

.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:22px 0 6px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi .n{font-size:28px;font-weight:650;letter-spacing:-.02em;line-height:1.1;
  font-variant-numeric:tabular-nums}
.kpi .k{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.07em;
  margin-top:6px}
.kpi .arrow{color:var(--muted);font-weight:400;padding:0 4px}
.n.kill{color:var(--kill)}.n.blind{color:var(--blind)}.n.equiv{color:var(--equiv)}
.n.plain{color:var(--ink)}

/* ---------- survivor map (DESIGN.md §3.3) ---------- */
.mapbox{margin-top:10px;border:1px solid var(--line);border-radius:10px;overflow:hidden}
.mapbox.desk{overflow-x:auto}
.map{display:grid;font-variant-numeric:tabular-nums}
.mhead{position:sticky;top:0;background:var(--panel);z-index:3;
  border-bottom:1px solid var(--line)}
.mrow{display:grid;border-bottom:1px solid var(--line);min-height:30px;align-items:stretch}
.mrow:last-child{border-bottom:0}
.mrow.blind{background:rgba(248,81,73,.05)}
.mrow.blind .fp{box-shadow:inset 3px 0 0 var(--blind)}
.mrow.equiv{opacity:.72}
.mrow.desc .fp{box-shadow:inset 3px 0 0 var(--muted);opacity:.72}
.fp{padding:6px 10px;font:12.5px/1.35 var(--mono);overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;position:sticky;left:0;background:var(--bg);z-index:2}
.mrow.blind .fp{background:#170f12}
.mrow.equiv .fp,.mrow.desc .fp{background:var(--bg)}
.fp .pre{color:var(--muted)}
.caught{padding:6px 8px;text-align:right;font:12px/1.35 var(--mono);color:var(--ink);
  white-space:nowrap}
.barwrap{padding:11px 10px 11px 0}
.bar{height:6px;border-radius:3px;display:flex;overflow:hidden;background:#1b2430}
.bar i{display:block;height:100%}
.bar i.k{background:var(--kill)}.bar i.g{background:var(--leak)}
.bar i.u{background:var(--blind)}
.bar.muted i.k{background:#4a5563}
.bar.muted i.g{background:#6b6459}
.bar.muted i.u{background:#5a6572}
.chead{font:11px/1 var(--mono);color:var(--muted);text-align:center;padding:8px 0 6px;
  writing-mode:horizontal-tb;white-space:nowrap}
.chead.on{color:var(--ink)}
.group{font-size:10px;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);
  padding:4px 0 0;border-bottom:1px solid var(--line)}
.group.prop{border-bottom-color:var(--added)}
.cell{display:flex;align-items:center;justify-content:center;font:11px/1 var(--mono);
  min-height:30px;margin:1px;border-radius:3px}
.cell.empty{background:var(--panel);color:#3a4757}
.cell.nodata{background:transparent;color:#2b3644}
.cell[tabindex]{cursor:default}
.cell:focus-visible{outline:2px solid var(--ink);outline-offset:1px}
.band{grid-column:1/-1;margin:4px 6px;border-radius:4px;border-top:1px solid var(--blind);
  border-bottom:1px solid var(--blind);
  background:repeating-linear-gradient(45deg,rgba(248,81,73,.22) 0 6px,transparent 6px 12px);
  color:var(--blind);font-size:11px;letter-spacing:.06em;text-transform:uppercase;
  padding:4px 10px;font-weight:600}
.band.desc{color:var(--muted);border-color:var(--line);
  background:repeating-linear-gradient(45deg,rgba(139,151,166,.14) 0 6px,transparent 6px 12px)}
.legend{margin-top:10px;color:var(--muted);font-size:12px;display:flex;gap:16px;flex-wrap:wrap}
.legend i{display:inline-block;width:11px;height:11px;border-radius:2px;margin-right:6px;
  vertical-align:middle}

/* ---------- tables & cards ---------- */
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:10px}
table{width:100%;border-collapse:collapse;font-size:13px;
  font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}
th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;
  letter-spacing:.07em}
td.num,th.num{text-align:right;font-family:var(--mono)}
.mono{font-family:var(--mono);font-size:12px;word-break:break-word}
.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card.blindcard{border-left:3px solid var(--blind)}
.card .key{font:14px/1.3 var(--mono);font-weight:600;margin-bottom:6px;word-break:break-word}
.card .sub{color:var(--muted);font-size:12px;margin-bottom:8px}
.card{min-width:0}
.card pre{background:var(--deep);border:1px solid var(--line);border-radius:6px;
  padding:9px 10px;font:12px/1.5 var(--mono);overflow-x:auto;margin:8px 0 0;max-height:9em;
  white-space:pre-wrap;word-break:break-word}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:600}
.pill.KILLED{background:rgba(46,160,67,.16);color:var(--kill)}
.pill.SURVIVED_GUARDED{background:rgba(210,153,34,.16);color:var(--leak)}
.pill.SURVIVED_UNGUARDED{background:rgba(248,81,73,.16);color:var(--blind)}
.pill.EQUIVALENT_OK{background:rgba(88,166,255,.16);color:var(--equiv)}
.pill.EQUIVALENT_FALSE_ALARM{background:rgba(248,81,73,.16);color:var(--blind)}
details{border:1px solid var(--line);border-radius:9px;margin:0 0 8px;background:var(--panel)}
summary{cursor:pointer;padding:10px 14px;font-size:13px}
summary::marker{color:var(--muted)}
.inner{padding:2px 14px 14px}
.kv{display:grid;grid-template-columns:110px 1fr;gap:4px 12px;font-size:13px}
.kv dt{color:var(--muted)}
.kv dd{margin:0;font-family:var(--mono);font-size:12px;word-break:break-word}
.legend-dl{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;font-size:12px;
  margin:12px 0 0;color:var(--muted)}
.legend-dl dt{font-family:var(--mono);color:var(--ink);white-space:nowrap}
.legend-dl dd{margin:0}
footer{margin-top:52px;color:var(--muted);font-size:12px;line-height:1.7}
footer code{font-family:var(--mono);background:var(--panel);border:1px solid var(--line);
  border-radius:5px;padding:1px 5px;word-break:break-all}
.warn{background:rgba(248,81,73,.1);border:1px solid var(--blind);border-radius:10px;
  padding:12px 16px;margin:16px 0}
.warn h2{margin:0 0 8px;color:var(--blind);font-size:15px}
.note{color:var(--muted);font-size:12px;margin-top:10px}
.proposed{color:var(--added);font-size:10.5px;margin-top:3px;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.proposed .mono{font-size:10.5px}
.disclose{border:0;border-top:1px solid var(--line);margin:34px 0 0}

@media (max-width:720px){
  .wrap{padding:26px 16px 60px}
  h1{font-size:24px}
  .verdict{font-size:16px}
.kpis{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  .kpi .n{font-size:22px}
  .cards{grid-template-columns:minmax(0,1fr)}
  .card,.card pre{min-width:0}
  .verdict,.meta{overflow-wrap:anywhere}
  .mapbox{border:0;border-radius:0;overflow:visible}
  .map{display:block}
  .desk{display:none}
  .phone{display:block}
  .pcard{border:1px solid var(--line);border-radius:9px;padding:10px 12px;margin-bottom:9px;
    background:var(--panel);min-height:44px}
  .pcard.blind{border-left:3px solid var(--blind);background:#170f12}
  .pcard.desc{opacity:.75}
  .pcard .row1{display:flex;justify-content:space-between;gap:8px;align-items:baseline;
    font-family:var(--mono);font-size:12.5px}
  .pcard .pbar{height:6px;border-radius:3px;display:flex;overflow:hidden;margin:7px 0 6px;
    background:#1b2430}
  .pcard .pmsg{font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;font-weight:600;
    color:var(--muted)}
  .pcard.blind .pmsg{color:var(--blind)}
  .chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:7px}
  .chip{font:11px/1 var(--mono);padding:4px 6px;border-radius:6px;color:#0d1117;
    min-height:22px;display:inline-flex;align-items:center}
}
@media (min-width:721px){.phone{display:none}}
@media print{
  body{background:#fff;color:#000}
  .wrap{max-width:none;padding:0}
  .mapbox,.kpi,.card,details,.scroll{border-color:#d0d7de}
  .kpi,.card,details,.mapbox{background:#f6f8fa}
  .fp{background:#f6f8fa}
  .meta,.suite,.legend,.note,footer{color:#57606a}
}
"""


def build_report(campaign) -> dict:
    """The §5.4 report object, with ``mutants`` in spec order."""
    mutants = [m.as_report() for m in campaign.mutants]
    return {
        "tool": "mutagraph",
        "relate_version": campaign.relate_version,
        "checks_sha256": campaign.checks_sha256,
        "store_hash": campaign.store_hash,
        "run_id": campaign.run_id,
        "clean": {cid: campaign.clean[cid] for cid in campaign.clean},
        "mutants": mutants,
        "summary": campaign.summary,
        "timings": {"per_mutant_ms": list(campaign.per_mutant_ms)},
    }


def write_json_report(path: str, report: dict) -> str:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    return path


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _pct(part: int, total: int) -> float:
    return (100.0 * part / total) if total else 0.0


#: DESIGN.md §2 ramp: --leak to --kill, five steps by kill share.
_RAMP = (
    (0.0, "#3a2a10"),
    (0.34, "#6b4e12"),
    (0.67, "#9a7a1a"),
    (0.99, "#4f8a2a"),
    (1.0, "#2ea043"),
)


def _ramp(share: float) -> str:
    if share <= 0:
        return _RAMP[0][1]
    for bound, colour in _RAMP[1:]:
        if share <= bound:
            return colour
    return _RAMP[-1][1]


def _text_on(fill: str) -> str:
    """Dark text on the two light fills, ink on the dark ones (DESIGN.md §2)."""
    return "#0d1117" if fill in ("#9a7a1a", "#4f8a2a", "#2ea043") else "#e6edf3"


def _short_id(check_id: str) -> str:
    """``G5-authorized-retrained`` -> ``G5``; ``N1-procedure-count`` -> ``N1``."""
    head = check_id.split("-", 1)[0]
    return head or check_id


def _split_key(key: str) -> tuple[str, str]:
    """``R:SATISFIES`` -> ``('R:', 'SATISFIES')``; ``P:Inspection.date`` likewise."""
    if ":" in key:
        prefix, rest = key.split(":", 1)
        return f"{prefix}:", rest
    return "", key


def _footprint_html(key: str) -> str:
    prefix, rest = _split_key(key)
    return (
        f"<span class='pre'>{html.escape(prefix)}</span>"
        f"{html.escape(rest)}"
    )


def _grp(checks: Sequence) -> tuple[list, list]:
    graph = [c for c in checks if c.suite == "graph"]
    naive = [c for c in checks if c.suite == "naive"]
    other = [c for c in checks if c.suite not in ("graph", "naive")]
    return graph, naive + other


# ---------------------------------------------------------------------------
# survivor map
# ---------------------------------------------------------------------------


def _footprint_stats(mutants: list[dict], descriptive: set[str]) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for mutant in mutants:
        if mutant["equivalent"]:
            continue
        for key in mutant["touches"]:
            bucket = stats.setdefault(
                key,
                {"killed": 0, "guarded": 0, "unguarded": 0, "total": 0, "ids": []},
            )
            bucket["total"] += 1
            bucket["ids"].append(mutant["id"])
            if mutant["class"] == "KILLED":
                bucket["killed"] += 1
            elif mutant["class"] == "SURVIVED_GUARDED":
                bucket["guarded"] += 1
            else:
                bucket["unguarded"] += 1
    for key, bucket in stats.items():
        bucket["descriptive"] = key in descriptive
        bucket["readers"] = []
    return stats


def _row_order(stats: dict[str, dict]) -> list[str]:
    """DESIGN.md §3.3 order: blind, then guarded worst-first, killed, controls."""

    def bucket(key: str) -> int:
        row = stats[key]
        if row["descriptive"]:
            return 4
        if row["unguarded"]:
            return 0
        if row["guarded"]:
            return 1
        return 2 if row["killed"] else 3

    def sort_key(key: str):
        row = stats[key]
        share = row["killed"] / row["total"] if row["total"] else 0.0
        return (bucket(key), -(row["unguarded"] or 0), share, -row["total"], key)

    return sorted(stats, key=sort_key)


def _render_map(campaign, report: dict, suggestions: list[dict] | None) -> str:
    mutants = report["mutants"]
    descriptive = set(campaign.suite.descriptive)
    stats = _footprint_stats(mutants, descriptive)
    if not stats:
        return "<p class='note'>No footprint was touched by a semantic mutant.</p>"

    reads = {c.id: set(c.reads) for c in campaign.suite}
    for key, row in stats.items():
        row["readers"] = sorted(cid for cid, keys in reads.items() if key in keys)

    for proposal in suggestions or []:
        for key in proposal.get("guards") or []:
            if key in stats:
                stats[key].setdefault("proposed", []).append(proposal["id"])

    order = _row_order(stats)
    # Design caps the map at 40 rows and hides the rest behind a disclosure.
    shown, hidden = order[:40], order[40:]
    graph_checks, other_checks = _grp(campaign.suite)

    tracks = ["260px", "64px", "120px"]
    tracks += ["28px"] * len(graph_checks)
    if graph_checks and other_checks:
        tracks.append("12px")
    tracks += ["28px"] * len(other_checks)
    columns = " ".join(tracks)

    head_cells = [
        "<div class='chead'>footprint</div>",
        "<div class='chead'>caught</div>",
        "<div class='chead'></div>",
    ]
    for check in campaign.suite:
        title = f"{check.id}"
        if check.clause:
            title += f" · {check.clause}"
        if check not in graph_checks and other_checks and check is other_checks[0]:
            head_cells.append("<div class='chead'></div>")
        head_cells.append(
            f"<div class='chead on' title='{html.escape(title)}'>"
            f"{html.escape(_short_id(check.id))}</div>"
        )
    header = (
        f"<div class='mhead mrow' style='grid-template-columns:{columns}'>"
        + "".join(head_cells)
        + "</div>"
    )
    # Group labels ride above the ids inside the sticky header.
    group = (
        f"<div class='mhead mrow' style='grid-template-columns:{columns};top:0'>"
        "<div class='group' style='grid-column:1/4'>rules</div>"
        + (
            f"<div class='group' style='grid-column:4/span {len(graph_checks)}'>graph rules</div>"
            if graph_checks
            else ""
        )
        + (
            f"<div class='group' style='grid-column:{4 + len(graph_checks) + (1 if graph_checks else 0)}"
            f"/span {len(other_checks)}'>count rules</div>"
            if other_checks
            else ""
        )
        + "</div>"
    )

    rows: list[str] = []
    for key in shown:
        row = stats[key]
        kills, total = row["killed"], row["total"]
        cells = []
        for check in campaign.suite:
            if check not in graph_checks and other_checks and check is other_checks[0]:
                cells.append("<div class='cell nodata'></div>")
            if key not in reads.get(check.id, set()):
                cells.append("<div class='cell empty' title='this rule does not read "
                             f"{html.escape(key)}'>·</div>")
                continue
            noticed = sum(
                1
                for m in mutants
                if key in m["touches"] and check.id in m["killed_by"]
            )
            fill = _ramp(noticed / total if total else 0.0)
            title = f"{check.id} read {key} and caught {noticed} of {total}"
            cells.append(
                f"<div class='cell' tabindex='0' style='background:{fill};"
                f"color:{_text_on(fill)}' title='{html.escape(title)}'>{noticed}</div>"
            )

        # DESIGN.md §3.4: a blind row does not print empty cells next to a
        # band underneath — the band *is* the matrix area of that row, so the
        # row reads as one statement, not an empty grid with a caption.
        proposals = row.get("proposed") or []
        hint = ""
        if proposals:
            ids = ", ".join(sorted(proposals)[:3])
            more_ids = "" if len(proposals) <= 3 else f" +{len(proposals) - 3}"
            hint = (
                "<div class='proposed'>&rarr; proposed: <span class='mono'>"
                f"{html.escape(ids)}{more_ids}</span></div>"
            )

        muted = row["descriptive"] or bool(row["unguarded"])
        bar = (
            "<div class='barwrap'><div class='bar"
            + (" muted" if muted else "")
            + "' aria-label='"
            f"{kills} caught, {row['guarded']} read but missed, "
            f"{row['unguarded']} unguarded'>"
            f"<i class='k' style='width:{_pct(kills, total):.2f}%'></i>"
            f"<i class='g' style='width:{_pct(row['guarded'], total):.2f}%'></i>"
            f"<i class='u' style='width:{_pct(row['unguarded'], total):.2f}%'></i>"
            "</div></div>"
        )

        if row["descriptive"]:
            body = (
                "<div class='band desc' style='grid-column:4/-1'>"
                f"{kills}/{total} caught &middot; intentionally unread"
                "</div>"
            )
            klass = "mrow desc"
        elif row["unguarded"]:
            plural = "s" if row["unguarded"] != 1 else ""
            note = "no rule reads this"
            if proposals:
                note = f"{len(proposals)} proposed rule{'s' if len(proposals) != 1 else ''} would read it"
            body = (
                f"<div class='band' style='grid-column:4/-1'>{note}"
                f" &middot; {row['unguarded']} survivor{plural}</div>"
            )
            klass = "mrow blind"
        else:
            body = "".join(cells)
            klass = "mrow"

        row_html = (
            f"<div class='{klass}' style='grid-template-columns:{columns}'>"
            f"<div class='fp' title='{html.escape(key)}'>{_footprint_html(key)}{hint}</div>"
            f"<div class='caught'>{kills}/{total}</div>"
            f"{bar}{body}</div>"
        )
        rows.append(row_html)

    desktop = (
        f"<div class='mapbox desk'><div class='map'>{group}{header}{''.join(rows)}</div></div>"
    )

    # ---- phone: one card per footprint (DESIGN.md §5) ----
    cards = []
    for key in shown:
        row = stats[key]
        kills, total = row["killed"], row["total"]
        if row["descriptive"]:
            klass, msg = "pcard desc", "intentionally unread"
        elif row["unguarded"]:
            klass, msg = "pcard blind", "no rule reads this"
        elif row["guarded"]:
            klass, msg = "pcard", "read, but missed some"
        else:
            klass, msg = "pcard", "every corruption caught"
        chips = []
        for check in campaign.suite:
            if key not in reads.get(check.id, set()):
                continue
            noticed = sum(
                1 for m in mutants if key in m["touches"] and check.id in m["killed_by"]
            )
            fill = _ramp(noticed / total if total else 0.0)
            chips.append(
                f"<span class='chip' style='background:{fill};color:{_text_on(fill)}'>"
                f"{html.escape(_short_id(check.id))} {noticed}/{total}</span>"
            )
        cards.append(
            f"<div class='{klass}'>"
            "<div class='row1'><span>"
            f"{_footprint_html(key)}</span><span>{kills}/{total}</span></div>"
            "<div class='pbar'>"
            f"<i class='k' style='width:{_pct(kills, total):.2f}%;background:var(--kill)'></i>"
            f"<i class='g' style='width:{_pct(row['guarded'], total):.2f}%;background:var(--leak)'></i>"
            f"<i class='u' style='width:{_pct(row['unguarded'], total):.2f}%;background:var(--blind)'></i>"
            "</div>"
            f"<div class='pmsg'>{msg}</div>"
            + (f"<div class='chips'>{''.join(chips)}</div>" if chips else "")
            + "</div>"
        )
    phone = f"<div class='mapbox phone'>{''.join(cards)}</div>"

    more = ""
    if hidden:
        extra = "".join(
            f"<div class='mrow' style='grid-template-columns:260px 64px 1fr'>"
            f"<div class='fp'>{_footprint_html(key)}</div>"
            f"<div class='caught'>{stats[key]['killed']}/{stats[key]['total']}</div>"
            "<div class='caught' style='text-align:left;color:#8b97a6'>"
            f"{stats[key]['unguarded']} unguarded</div></div>"
            for key in hidden
        )
        more = (
            f"<details><summary>Show all {len(order)} footprints "
            f"({len(hidden)} more)</summary><div class='inner'>{extra}</div></details>"
        )

    legend_rows = "".join(
        f"<dt>{html.escape(_short_id(c.id))}</dt><dd>{html.escape(c.id.split('-', 1)[-1])}"
        f" · {html.escape(c.clause or 'no clause')}</dd>"
        for c in campaign.suite
    )
    return (
        desktop
        + phone
        + "<div class='legend'>"
        "<span><i style='background:#2ea043'></i>caught</span>"
        "<span><i style='background:#4f8a2a'></i>most caught</span>"
        "<span><i style='background:#9a7a1a'></i>mixed</span>"
        "<span><i style='background:#6b4e12'></i>few caught</span>"
        "<span><i style='background:#3a2a10'></i>read, caught none</span>"
        "<span><i style='background:#141b24;border:1px solid #243040'></i>not read</span>"
        "<span><i style='background:repeating-linear-gradient(45deg,#f85149 0 3px,"
        "#7d1d1a 3px 6px)'></i>blind spot</span>"
        "</div>"
        + f"<dl class='legend-dl'>{legend_rows}</dl>"
        + more
    )


# ---------------------------------------------------------------------------
# blind-spot cards
# ---------------------------------------------------------------------------


def _render_blind_cards(campaign, report: dict, suggestions: list[dict] | None) -> str:
    descriptive = set(campaign.suite.descriptive)
    mutants = [m for m in report["mutants"] if not m["equivalent"]]
    by_key: dict[str, list[dict]] = {}
    for mutant in mutants:
        if mutant["class"] != "SURVIVED_UNGUARDED":
            continue
        for key in mutant["touches"]:
            if key in descriptive:
                continue
            by_key.setdefault(key, []).append(mutant)
    if not by_key:
        return "<p class='note'>No blind spots: every corrupted footprint is read by a rule.</p>"

    proposed: dict[str, dict] = {}
    for proposal in suggestions or []:
        for key in proposal.get("guards") or []:
            proposed.setdefault(key, proposal)

    targets = {m.id: m for m in campaign.mutants}
    ordered = sorted(by_key, key=lambda k: (-len(by_key[k]), k))
    cards = []
    for key in ordered[:12]:
        example = by_key[key][0]
        detail = targets.get(example["id"])
        target = getattr(detail, "target", "") if detail else ""
        suggestion = proposed.get(key)
        cypher = (
            f"<pre>{html.escape(suggestion['cypher'])}</pre>" if suggestion else ""
        )
        close = (
            "A proposed rule guards this footprint (see below)."
            if suggestion
            else "Add a check that reads this footprint and returns the offending uid."
        )
        cards.append(
            "<div class='card blindcard'>"
            f"<div class='key'>{_footprint_html(key)}</div>"
            f"<div class='sub'>{len(by_key[key])} survivor"
            f"{'s' if len(by_key[key]) != 1 else ''}</div>"
            + (f"<div class='mono'>{html.escape(target)}</div>" if target else "")
            + f"<div class='note'>{html.escape(example['op'])} · {html.escape(close)}</div>"
            + cypher
            + "<pre>MATCH (m:Mutant)-[:TOUCHES]->(:Footprint {key: '"
            + html.escape(key)
            + "'}) RETURN m.id, m.target</pre></div>"
        )
    more = ""
    if len(ordered) > 12:
        more = (
            f"<p class='note'>+{len(ordered) - 12} more unguarded footprints — "
            "see the survival list below.</p>"
        )
    return f"<div class='cards'>{''.join(cards)}</div>{more}"


def _render_survivors(campaign, report: dict, limit: int = 400) -> str:
    by_class: dict[str, list[dict]] = {}
    for mutant in report["mutants"]:
        if mutant["class"].startswith("SURVIVED"):
            by_class.setdefault(mutant["class"], []).append(mutant)
    if not by_class:
        return "<p class='note'>No survivors: the suite caught every corruption.</p>"

    targets = {m.id: m for m in campaign.mutants}
    blocks = []
    for cls in ("SURVIVED_UNGUARDED", "SURVIVED_GUARDED"):
        rows = by_class.get(cls, [])
        if not rows:
            continue
        items = []
        for mutant in rows[:limit]:
            spec = json.dumps(mutant["spec"], sort_keys=True)
            detail = targets.get(mutant["id"])
            target = getattr(detail, "target", "") if detail else ""
            evidence = getattr(detail, "transitions", {}) if detail else {}
            items.append(
                "<details><summary>"
                f"<span class='pill {cls}'>{cls}</span> "
                f"<span class='mono'>{html.escape(mutant['id'])}</span> "
                f"<span class='mono' style='color:#8b97a6'>{html.escape(mutant['op'])}</span>"
                f" → <span class='mono'>{html.escape(', '.join(mutant['touches']) or '—')}</span>"
                "</summary><div class='inner'><dl class='kv'>"
                + (f"<dt>target</dt><dd>{html.escape(target)}</dd>" if target else "")
                + f"<dt>spec</dt><dd>{html.escape(spec)}</dd>"
                f"<dt>touches</dt><dd>{html.escape(', '.join(mutant['touches']) or '—')}</dd>"
                f"<dt>readers</dt><dd>{html.escape(', '.join(_readers(campaign, mutant['touches'])) or 'none — blind spot')}</dd>"
                "</dl>" + _render_evidence(evidence) + "</div></details>"
            )
        label = cls.replace("_", " ").title()
        if cls == "SURVIVED_UNGUARDED":
            # The heading must agree with the CLI and the KPI tile, which lead
            # with the actionable count. Say the split here too rather than
            # leaving a bare 23 next to a tile that says 12.
            descriptive = sum(
                1 for m in rows if _only_descriptive(campaign, m["touches"])
            )
            blind = len(rows) - descriptive
            if descriptive:
                label += f" ({blind} blind spot, {descriptive} descriptive)"
            else:
                label += f" ({blind})"
        else:
            label += f" ({len(rows)})"
        blocks.append(f"<h2>{label}</h2>" + "".join(items))
    return "".join(blocks)


def _render_evidence(transitions: dict) -> str:
    if not transitions:
        return (
            "<p class='note' style='margin:10px 0 0'>No check result changed — which is "
            "exactly why this mutant survived.</p>"
        )
    rows = []
    for check_id in sorted(transitions):
        before, after = transitions[check_id]
        rows.append(
            f"<tr><td class='mono'>{html.escape(check_id)}</td>"
            f"<td class='mono'>{html.escape(_values(before))}</td>"
            f"<td class='mono'>{html.escape(_values(after))}</td></tr>"
        )
    return (
        "<table style='margin-top:12px'><thead><tr><th>check</th>"
        "<th>clean result</th><th>mutated result</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _values(values: list[str], limit: int = 6) -> str:
    if not values:
        return "[]"
    shown = ", ".join(values[:limit])
    return f"[{shown}{' …' if len(values) > limit else ''}]"


def _only_descriptive(campaign, touches: Iterable[str]) -> bool:
    """True when every footprint touched is one the suite declares descriptive."""
    declared = set(campaign.suite.descriptive)
    keys = list(touches)
    return bool(keys) and all(key in declared for key in keys)


def _readers(campaign, touches: Iterable[str]) -> list[str]:
    touched = set(touches)
    return sorted({c.id for c in campaign.suite if touched & set(c.reads)})


# ---------------------------------------------------------------------------
# page
# ---------------------------------------------------------------------------


def _verdict(summary: dict, after: dict | None) -> str:
    semantic = summary.get("semantic", 0)
    classes = summary.get("classes", {})
    unguarded = summary.get("survived_unguarded", classes.get("SURVIVED_UNGUARDED", 0))
    actionable = summary.get("unguarded_actionable", unguarded)
    descriptive = summary.get("survived_descriptive", 0)
    rate = summary.get("kill_rate_graph", 0.0)

    if after:
        after_rate = after.get("kill_rate_graph", 0.0)
        after_unguarded = after.get(
            "unguarded_actionable",
            after.get("classes", {}).get("SURVIVED_UNGUARDED", 0),
        )
        before_alarms = classes.get("EQUIVALENT_FALSE_ALARM", 0)
        after_alarms = after.get("classes", {}).get("EQUIVALENT_FALSE_ALARM", 0)
        text = (
            f"Graph rules caught <b class='v-kill'>{rate * 100:.1f}%</b>"
            f"<span class='v-muted'> → </span>"
            f"<b class='v-kill'>{after_rate * 100:.1f}%</b> of {semantic} realistic "
            f"corruptions. Blind spots "
            # `actionable`, not raw `unguarded`: "blind spot" excludes footprints the
            # suite declares descriptive, and this sentence is the one a reader quotes
            # next to the CLI's "blind spots 12 → 9".
            f"<b class='v-blind'>{actionable}</b><span class='v-muted'> → </span>"
            f"<b class='v-blind'>{after_unguarded}</b>. False alarms "
            f"<b>{before_alarms}</b><span class='v-muted'> → </span><b>{after_alarms}</b>."
        )
        if descriptive:
            text += (
                f" <span class='v-muted'>({descriptive} more touched properties the "
                "suite declares descriptive, not counted here.)</span>"
            )
    else:
        text = (
            f"Graph rules caught <b class='v-kill'>{rate * 100:.1f}%</b> of "
            f"{semantic} realistic corruptions. "
        )
        if actionable:
            text += (
                f"<b class='v-blind'>{actionable}</b> touched parts of the graph "
                "no rule reads."
            )
        else:
            text += (
                "<span class='v-kill'>No blind spots: every corrupted footprint is read "
                "by at least one rule.</span>"
            )
        if descriptive:
            text += (
                f" <span class='v-muted'>({descriptive} more touched properties the "
                "suite declares descriptive.)</span>"
            )
    if classes.get("EQUIVALENT_FALSE_ALARM", 0) and not after:
        text += (
            f" <b class='v-blind'>{classes['EQUIVALENT_FALSE_ALARM']} harmless changes "
            "were flagged (false alarms).</b>"
        )
    return f"<p class='verdict'>{text}</p>"


def _kpi_tiles(summary: dict, after: dict | None) -> str:
    classes = summary.get("classes", {})
    unguarded = summary.get("survived_unguarded", classes.get("SURVIVED_UNGUARDED", 0))
    actionable = summary.get("unguarded_actionable", unguarded)
    alarms = classes.get("EQUIVALENT_FALSE_ALARM", 0)
    equivalent_ok = classes.get("EQUIVALENT_OK", 0)
    controls = equivalent_ok + alarms

    def tile(value: str, label: str, cls: str) -> str:
        return (
            f"<div class='kpi'><div class='n {cls}'>{value}</div>"
            f"<div class='k'>{html.escape(label)}</div></div>"
        )

    def pair(before: str, after_value: str, label: str, cls: str) -> str:
        return (
            f"<div class='kpi'><div class='n {cls}'>{before}"
            f"<span class='arrow'>→</span>{after_value}</div>"
            f"<div class='k'>{html.escape(label)}</div></div>"
        )

    if after:
        after_classes = after.get("classes", {})
        return "".join(
            [
                pair(
                    f"{summary.get('kill_rate_graph', 0) * 100:.1f}%",
                    f"{after.get('kill_rate_graph', 0) * 100:.1f}%",
                    "caught by graph rules",
                    "kill",
                ),
                pair(
                    f"{summary.get('kill_rate_naive', 0) * 100:.1f}%",
                    f"{after.get('kill_rate_naive', 0) * 100:.1f}%",
                    "caught by count rules",
                    "plain",
                ),
                pair(
                    # Same definition as everywhere else: actionable, not raw.
                    str(actionable),
                    str(
                        after.get(
                            "unguarded_actionable",
                            after_classes.get("SURVIVED_UNGUARDED", 0),
                        )
                    ),
                    "blind spots",
                    "blind",
                ),
                pair(
                    f"{equivalent_ok}/{controls}",
                    f"{after_classes.get('EQUIVALENT_OK', 0)}/"
                    f"{after_classes.get('EQUIVALENT_OK', 0) + after_classes.get('EQUIVALENT_FALSE_ALARM', 0)}",
                    "harmless changes ignored",
                    "blind" if after_classes.get("EQUIVALENT_FALSE_ALARM") else "equiv",
                ),
            ]
        )
    return "".join(
        [
            tile(f"{summary.get('kill_rate_graph', 0) * 100:.1f}%", "caught by graph rules", "kill"),
            tile(f"{summary.get('kill_rate_naive', 0) * 100:.1f}%", "caught by count rules", "plain"),
            tile(str(actionable), "blind-spot mutants", "blind" if actionable else "kill"),
            tile(
                f"{equivalent_ok}/{controls}",
                "harmless changes ignored",
                "blind" if alarms else "equiv",
            ),
        ]
    )


def _false_alarm_section(campaign, report: dict) -> str:
    alarms = [m for m in report["mutants"] if m["class"] == "EQUIVALENT_FALSE_ALARM"]
    if not alarms:
        return ""
    rows = "".join(
        f"<tr><td class='mono'>{html.escape(m['id'])}</td>"
        f"<td class='mono'>{html.escape(m['op'])}</td>"
        f"<td class='mono'>{html.escape(', '.join(m['killed_by']))}</td></tr>"
        for m in alarms
    )
    return (
        "<div class='warn'><h2>False alarms</h2>"
        "<p class='note' style='margin-top:0'>These mutants change nothing a correct "
        "rule can observe, yet a check's result changed. That is a defect in the "
        "suite, not a catch.</p>"
        "<div class='scroll'><table><thead><tr><th>mutant</th><th>op</th>"
        f"<th>fired</th></tr></thead><tbody>{rows}</tbody></table></div></div>"
    )


def render_html(
    campaign,
    report: dict,
    suggestions: list[dict] | None = None,
    after: dict | None = None,
    checks_path: str | None = None,
    ledger_path: str | None = None,
    command: str | None = None,
) -> str:
    summary = report["summary"]
    timing = report.get("timings", {}).get("per_mutant_ms") or []
    median = sorted(timing)[len(timing) // 2] if timing else 0.0
    suite_name = os.path.basename(checks_path) if checks_path else "checks.json"

    meta_bits = [
        f"run <strong>{html.escape(report['run_id'])}</strong>",
        f"relate {html.escape(report['relate_version'])}",
        f"store {html.escape(report['store_hash'][:12])}",
        f"checks {html.escape(report['checks_sha256'][:12])}",
        f"{summary.get('mutants', 0)} mutants · {summary.get('semantic', 0)} semantic",
        (
            f"median {median:.2f} ms/mutant"
            if timing
            else "timings not recorded in the ledger"
        ),
    ]
    meta = "<p class='meta'>" + "".join(f"<span>{b}</span>" for b in meta_bits) + "</p>"

    ledger_hint = ledger_path or ".mutagraph/ledger"
    reproduce = command or (
        "mutagraph run --store <store> --checks " + html.escape(suite_name)
    )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mutation report · {html.escape(report['run_id'])}</title>
<style>{_CSS}</style></head><body><div class="wrap">
<h1>Mutation report</h1>
<p class="suite">{html.escape(suite_name)}</p>
{_verdict(summary, after)}
{meta}
<div class="kpis">{_kpi_tiles(summary, after)}</div>
{_false_alarm_section(campaign, report)}
<h2>Survivor map</h2>
{_render_map(campaign, report, suggestions)}
<h2>Blind spots</h2>
{_render_blind_cards(campaign, report, suggestions)}
<h2>All survivors</h2>
{_render_survivors(campaign, report)}
<footer><hr class="disclose">
<p>Reproduce: <code>{reproduce}</code></p>
<p>Query this ledger: <code>relate --database {html.escape(ledger_hint)} --read-only
"MATCH (m:Mutant)-[:TOUCHES]->(:Footprint) RETURN m.id, m.target"</code></p>
<p>Why a footprint is unguarded: it is read by no check's declared
<code>reads</code> list. A footprint the suite declares <code>descriptive</code>
(free text, labels, titles) is reported as intentionally unread and is not counted
as a blind spot.</p>
<p>Generated by Mutagraph. The source store was opened read-only, every mutant ran
on a private clone and was rolled back.</p>
</footer>
</div></body></html>
"""


def write_html_report(
    path: str,
    campaign,
    report: dict | None = None,
    suggestions: list[dict] | None = None,
    after: dict | None = None,
    checks_path: str | None = None,
    ledger_path: str | None = None,
    command: str | None = None,
) -> str:
    """Write the survivor map. ``suggestions``/``after`` (from a ledger) annotate it."""
    report = report or build_report(campaign)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(
            render_html(
                campaign,
                report,
                suggestions,
                after,
                checks_path=checks_path,
                ledger_path=ledger_path,
                command=command,
            )
        )
    return path
