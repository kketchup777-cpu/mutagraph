"""Report writers: a byte-stable JSON report and a static HTML survivor map.

The JSON report is the interchange format — ``eval.sh`` and any downstream tool
reads it. It is stable across runs: mutants keep spec order, keys are written in
a fixed order, and timings are the only field that moves.

The HTML report is the human artefact. Its signature visual is a **survivor
map**: columns are footprint keys, rows are checks, and each cell shows how the
mutants touching that footprint fared. Unguarded columns are hatched red,
because those are the blind spots the report exists to expose.
"""

from __future__ import annotations

import html
import json
import os
from collections.abc import Iterable

__all__ = ["build_report", "render_html", "write_html_report", "write_json_report"]

CLASS_ORDER = (
    "KILLED",
    "SURVIVED_GUARDED",
    "SURVIVED_UNGUARDED",
    "EQUIVALENT_FALSE_ALARM",
    "EQUIVALENT_OK",
)


def build_report(campaign) -> dict:
    """The §5.4 report object, with ``mutants`` in spec order."""
    mutants = [m.as_report() for m in campaign.mutants]
    summary = campaign.summary
    return {
        "tool": "mutagraph",
        "relate_version": campaign.relate_version,
        "checks_sha256": campaign.checks_sha256,
        "store_hash": campaign.store_hash,
        "run_id": campaign.run_id,
        "clean": {cid: campaign.clean[cid] for cid in campaign.clean},
        "mutants": mutants,
        "summary": summary,
        "timings": {"per_mutant_ms": list(campaign.per_mutant_ms)},
    }


def write_json_report(path: str, report: dict) -> str:
    """Write the report with a stable serialisation (sorted keys, fixed indent)."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1, sort_keys=True, ensure_ascii=False)
        fh.write("\n")
    return path


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_CSS = """
:root{
  --bg:#0d1117;--panel:#141b24;--ink:#e6edf3;--muted:#8b97a6;--line:#243040;
  --kill:#2ea043;--guarded:#d29922;--blind:#f85149;--equiv:#58a6ff;
  --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:48px 28px 96px}
h1{font-size:34px;line-height:1.15;margin:0 0 6px;letter-spacing:-.02em}
h2{font-size:19px;margin:44px 0 12px;letter-spacing:-.01em}
.sub{color:var(--muted);margin:0 0 30px}
code,.mono{font-family:var(--mono);font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:14px;margin:0 0 8px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 18px}
.kpi .n{font-size:27px;font-weight:650;letter-spacing:-.02em}
.kpi .k{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}
.kpi.blind .n{color:var(--blind)}
.kpi.kill .n{color:var(--kill)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.07em}
td.num,th.num{text-align:right;font-family:var(--mono)}
.map td.cell{width:24px;text-align:center;font-family:var(--mono);font-size:11px;color:#0d1117}
.map td.fp{white-space:nowrap;padding-right:16px}
.map th.rot{font-size:10px;letter-spacing:.02em;text-transform:none;width:26px;padding:6px 2px;
  vertical-align:bottom;height:172px}
.map th.rot span{display:block;writing-mode:vertical-rl;transform:rotate(180deg);
  white-space:nowrap;font-family:var(--mono);font-size:10.5px}
.map tr.noguard{background:rgba(248,81,73,.07)}
.map tr.noguard td.fp{color:#ff9c94;font-weight:600}
.map tr.equivrow td.fp{color:var(--muted)}
.map tr.equivrow td.cell{opacity:.45}
.gap{color:#f85149;font-size:10px;font-weight:650;text-transform:uppercase;letter-spacing:.06em}
.equiv{color:var(--equiv);font-size:10px;letter-spacing:.04em}
.muted{color:var(--muted);font-size:11px}
.suggested{color:var(--equiv);font-size:10.5px}
.suggested .mono{font-size:10.5px}
.bar{display:inline-block;height:9px;border-radius:2px;vertical-align:middle}
.ung{background:repeating-linear-gradient(45deg,#f85149,#f85149 4px,#7d1d1a 4px,#7d1d1a 8px)}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:10px}
.legend{display:flex;gap:18px;flex-wrap:wrap;color:var(--muted);font-size:12px;margin:10px 0 0}
.legend i{display:inline-block;width:11px;height:11px;border-radius:2px;margin-right:6px;vertical-align:middle}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:600}
.pill.KILLED{background:rgba(46,160,67,.16);color:var(--kill)}
.pill.SURVIVED_GUARDED{background:rgba(210,153,34,.16);color:var(--guarded)}
.pill.SURVIVED_UNGUARDED{background:rgba(248,81,73,.16);color:var(--blind)}
.pill.EQUIVALENT_OK{background:rgba(88,166,255,.16);color:var(--equiv)}
.pill.EQUIVALENT_FALSE_ALARM{background:rgba(248,81,73,.16);color:var(--blind)}
details{border:1px solid var(--line);border-radius:9px;margin:0 0 8px;background:var(--panel)}
summary{cursor:pointer;padding:10px 14px;font-size:13px}
summary::marker{color:var(--muted)}
.inner{padding:2px 14px 14px}
.kv{display:grid;grid-template-columns:130px 1fr;gap:4px 12px;font-size:13px}
.kv dt{color:var(--muted)}
.kv dd{margin:0;font-family:var(--mono);font-size:12px;word-break:break-word}
footer{margin-top:56px;color:var(--muted);font-size:12px}
"""


def _pct(part: int, total: int) -> float:
    return (100.0 * part / total) if total else 0.0


def _cell_colour(killed: int, mutants: int) -> str:
    if mutants == 0:
        return "#1b2430"
    ratio = killed / mutants
    if ratio >= 0.75:
        return "#2ea043"
    if ratio >= 0.5:
        return "#7aa72f"
    if ratio >= 0.25:
        return "#d29922"
    if ratio > 0:
        return "#e3702a"
    return "#7d1d1a"


def _render_survivor_map(campaign, report: dict, suggestions: list[dict] | None = None) -> str:
    """Rows are footprints, columns are checks.

    A check-name header wraps and gets truncated by an ellipse, so an
    orientation with one row per footprint keeps the *footprint* — the thing
    the whole report is about, and the thing that can be unguarded — fully
    readable without horizontal scrolling. Blind-spot rows come first so the
    reader does not have to hunt for them.
    """
    mutants = report["mutants"]
    footprint_counts: dict[str, dict[str, int]] = {}
    for mutant in mutants:
        for key in mutant["touches"]:
            bucket = footprint_counts.setdefault(key, {"killed": 0, "total": 0})
            bucket["total"] += 1
            if mutant["class"] == "KILLED":
                bucket["killed"] += 1
    if not footprint_counts:
        return "<p class='sub'>No footprints were touched — nothing to map.</p>"

    reads = {check.id: set(check.reads) for check in campaign.suite}

    def readers_of(key: str) -> list[str]:
        return [cid for cid, keys in reads.items() if key in keys]

    # A footprint touched only by equivalent controls is not a coverage gap:
    # nothing reads it because nothing *should* read it. Labelling those as
    # blind spots would inflate the headline number, so they get their own
    # muted treatment and sort last.
    equivalent_only = {
        key: all(m["equivalent"] for m in mutants if key in m["touches"])
        for key in footprint_counts
    }

    def bucket_of(key: str) -> int:
        if equivalent_only[key]:
            return 2
        return 0 if not readers_of(key) else 1

    ordered = sorted(
        footprint_counts,
        key=lambda key: (bucket_of(key), -footprint_counts[key]["total"], key),
    )

    check_heads = "".join(
        f"<th class='rot' title='{html.escape(check.id)}'>"
        f"<span>{html.escape(check.id)}</span></th>"
        for check in campaign.suite
    )
    by_footprint: dict[str, list[dict]] = {}
    for proposal in suggestions or []:
        for key in proposal.get("guards") or []:
            by_footprint.setdefault(key, []).append(proposal)

    rows = []
    for key in ordered:
        readers = readers_of(key)
        counts = footprint_counts[key]
        cells = []
        for check in campaign.suite:
            if check.id not in readers:
                cells.append(
                    f"<td class='cell' style='background:#101720;color:#323f4f' "
                    f"title='{html.escape(check.id)} does not read {html.escape(key)}'>·</td>"
                )
                continue
            # Kill fraction for mutants touching this footprint, judged by
            # this one check: does it notice them?
            noticed = sum(
                1
                for m in mutants
                if key in m["touches"] and check.id in m["killed_by"]
            )
            total = counts["total"]
            colour = _cell_colour(noticed, total)
            title = f"{check.id} over {key}: noticed {noticed}/{total} mutants"
            cells.append(
                f"<td class='cell' style='background:{colour}' "
                f"title='{html.escape(title)}'>{noticed}</td>"
            )
        proposed = by_footprint.get(key, [])
        hint = ""
        if proposed:
            ids = ", ".join(sorted(p["id"] for p in proposed)[:3])
            more = "" if len(proposed) <= 3 else f" +{len(proposed) - 3}"
            hint = (
                "<br><span class='suggested' title='mutagraph suggest'>"
                f"→ proposed: <span class='mono'>{html.escape(ids)}{more}</span></span>"
            )
        if equivalent_only[key]:
            state = "<span class='equiv'>equivalent control</span>"
            row_class = "equivrow"
        elif not readers:
            state = f"<span class='gap'>blind spot</span>{hint}"
            row_class = "noguard"
        else:
            state = f"<span class='muted'>{len(readers)} check(s)</span>{hint}"
            row_class = ""
        rows.append(
            f"<tr class='{row_class}'>"
            f"<td class='fp mono'>{html.escape(key)}</td>"
            f"<td class='num'>{counts['killed']}/{counts['total']}</td>"
            f"<td>{state}</td>{''.join(cells)}</tr>"
        )

    return (
        "<div class='scroll'><table class='map'><thead><tr>"
        "<th>footprint</th><th class='num'>killed</th><th>status</th>"
        f"{check_heads}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        "<div class='legend'>"
        "<span><i style='background:#2ea043'></i>every mutant noticed</span>"
        "<span><i style='background:#7aa72f'></i>most</span>"
        "<span><i style='background:#d29922'></i>some</span>"
        "<span><i style='background:#e3702a'></i>few</span>"
        "<span><i style='background:#7d1d1a'></i>reads it, notices nothing</span>"
        "<span><i style='background:#101720;border:1px solid #243040'></i>check does not read it</span>"
        "</div>"
        "<p class='sub' style='margin-top:12px'>Numbers are mutants <em>noticed</em> by that one "
        "check. A footprint marked <span class='gap'>blind spot</span> is disturbed by real "
        "corruptions that no check reads — that is the gap worth closing. A footprint marked "
        "<span class='equiv'>equivalent control</span> is only ever touched by a change no "
        "correct suite should notice.</p>"
    )


def _short(key: str) -> str:
    return key


def _render_survivors(campaign, report: dict, limit: int = 400) -> str:
    by_class: dict[str, list[dict]] = {}
    for mutant in report["mutants"]:
        if mutant["class"].startswith("SURVIVED"):
            by_class.setdefault(mutant["class"], []).append(mutant)
    if not by_class:
        return "<p class='sub'>No survivors: the suite caught every corruption.</p>"

    blocks = []
    for cls in ("SURVIVED_UNGUARDED", "SURVIVED_GUARDED"):
        rows = by_class.get(cls, [])
        if not rows:
            continue
        items = []
        for mutant in rows[:limit]:
            spec = json.dumps(mutant["spec"], sort_keys=True)
            result = next((m for m in campaign.mutants if m.id == mutant["id"]), None)
            target = getattr(result, "target", "") if result else ""
            evidence = getattr(result, "transitions", {}) if result else {}
            items.append(
                "<details><summary>"
                f"<span class='pill {cls}'>{cls}</span> "
                f"<span class='mono'>{html.escape(mutant['id'])}</span> "
                f"<span class='mono' style='color:#8b97a6'>{html.escape(mutant['op'])}</span> "
                f"→ <span class='mono'>{html.escape(', '.join(mutant['touches']) or '—')}</span>"
                "</summary><div class='inner'>"
                "<dl class='kv'>"
                + (f"<dt>target</dt><dd>{html.escape(target)}</dd>" if target else "")
                + f"<dt>spec</dt><dd>{html.escape(spec)}</dd>"
                f"<dt>touches</dt><dd>{html.escape(', '.join(mutant['touches']) or '—')}</dd>"
                f"<dt>readers</dt><dd>{html.escape(', '.join(_readers(campaign, mutant['touches'])) or 'none — blind spot')}</dd>"
                "</dl>"
                + _render_evidence(evidence)
                + "</div></details>"
            )
        blocks.append(
            f"<h2>{cls.replace('_', ' ').title()} ({len(rows)})</h2>" + "".join(items)
        )
    return "".join(blocks)


def _render_evidence(transitions: dict) -> str:
    """Before/after rows for checks that noticed the change."""
    if not transitions:
        return (
            "<p class='sub' style='margin:10px 0 0'>No check result changed — which is "
            "exactly why this mutant survived.</p>"
        )
    rows = []
    for check_id in sorted(transitions):
        before, after = transitions[check_id]
        rows.append(
            "<tr><td class='mono'>"
            f"{html.escape(check_id)}</td>"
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


def _readers(campaign, touches: Iterable[str]) -> list[str]:
    touched = set(touches)
    return sorted({c.id for c in campaign.suite if touched & set(c.reads)})


def render_html(
    campaign, report: dict, suggestions: list[dict] | None = None
) -> str:
    summary = report["summary"]
    classes = summary.get("classes", {})
    total = summary.get("mutants", 0)
    semantic = summary.get("semantic", 0)
    killed = classes.get("KILLED", 0)
    blind = classes.get("SURVIVED_UNGUARDED", 0)
    false_alarms = classes.get("EQUIVALENT_FALSE_ALARM", 0)

    kpis = [
        ("kill rate (graph suite)", f"{summary.get('kill_rate_graph', 0) * 100:.1f}%", "kill"),
        ("kill rate (naive suite)", f"{summary.get('kill_rate_naive', 0) * 100:.1f}%", ""),
        ("mutants", f"{total}", ""),
        ("semantic", f"{semantic}", ""),
        ("killed", f"{killed}", "kill"),
        ("blind spots", f"{blind}", "blind"),
    ]
    kpi_html = "".join(
        f"<div class='kpi {cls}'><div class='n'>{html.escape(value)}</div>"
        f"<div class='k'>{html.escape(label)}</div></div>"
        for label, value, cls in kpis
    )

    class_rows = "".join(
        f"<tr><td>{html.escape(cls)}</td><td class='num'>{classes.get(cls, 0)}</td>"
        f"<td class='num'>{_pct(classes.get(cls, 0), total):.1f}%</td></tr>"
        for cls in CLASS_ORDER
        if cls in classes or cls in ("KILLED", "SURVIVED_UNGUARDED")
    )

    timing = report.get("timings", {}).get("per_mutant_ms") or []
    median = sorted(timing)[len(timing) // 2] if timing else 0.0

    checks_rows = "".join(
        "<tr>"
        f"<td class='mono'>{html.escape(c.id)}</td>"
        f"<td>{html.escape(c.suite)}</td>"
        f"<td class='mono'>{html.escape(c.clause)}</td>"
        f"<td>{len(c.reads)}</td>"
        f"<td class='mono'>{html.escape(', '.join(sorted(c.reads)))}</td>"
        "</tr>"
        for c in campaign.suite
    )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mutagraph survivor map · {html.escape(report['run_id'])}</title>
<style>{_CSS}</style></head><body><div class="wrap">
<h1>Mutation report</h1>
<p class="sub">Run <span class="mono">{html.escape(report['run_id'])}</span> ·
relate <span class="mono">{html.escape(report['relate_version'])}</span> ·
store <span class="mono">{html.escape(report['store_hash'][:16])}</span> ·
checks <span class="mono">{html.escape(report['checks_sha256'][:16])}</span></p>
<div class="kpis">{kpi_html}</div>
<p class="sub" style="margin-top:18px">A mutant is <b>killed</b> when any check's result
changes. A survivor is <b>guarded</b> if some check reads the footprint it disturbed,
and <b>unguarded</b> if nothing reads it at all. {false_alarms} equivalent
control(s) were wrongly killed — those are false alarms, not catches.</p>

<h2>Survivor map</h2>
{_render_survivor_map(campaign, report, suggestions)}

<h2>Outcomes</h2>
<div class="scroll"><table><thead><tr><th>class</th><th class="num">mutants</th>
<th class="num">share</th></tr></thead><tbody>{class_rows}</tbody></table></div>

<h2>Checks and declared footprints</h2>
<div class="scroll"><table><thead><tr><th>check</th><th>suite</th><th>clause</th>
<th class="num">reads</th><th>footprints</th></tr></thead>
<tbody>{checks_rows}</tbody></table></div>

{_render_survivors(campaign, report)}

<footer>median <span class="mono">{median:.2f} ms</span> per mutant ·
{len(timing)} mutants timed ·
generated by mutagraph — the source store was opened read-only, mutants ran on a
private clone, every mutation was rolled back.</footer>
</div></body></html>
"""


def write_html_report(
    path: str,
    campaign,
    report: dict | None = None,
    suggestions: list[dict] | None = None,
) -> str:
    """Write the survivor map. ``suggestions`` (from a ledger) annotate rows."""
    report = report or build_report(campaign)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(render_html(campaign, report, suggestions))
    return path
