#!/usr/bin/env bash
# Build the static demo site: a landing page plus the generated survivor maps.
#
# Everything under site/ is produced by this script from a real run -- nothing is
# hand-written HTML describing what the tool would say. `site/` is gitignored: the
# Pages workflow builds it on every push, so the repository holds the recipe and
# not a stale snapshot.
#
#   bash scripts/build_site.sh          # -> site/index.html + site/*.html
#
# Needs: uv, and (as the rest of the project) the pinned relate-db engine.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd)
SITE="$REPO/site"
export PATH="$HOME/.local/bin:$PATH" DO_NOT_TRACK=1 RELATE_TELEMETRY=off
export PYTHONDONTWRITEBYTECODE=1

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$SITE"
rm -f "$SITE"/*.html

echo "--- building the plant store"
bash examples/loto/build.sh >/dev/null

echo "--- quickstart run (seed 7, 120 mutants)"
uv run --quiet mutagraph run \
  --store examples/loto/plant.rl --checks examples/loto/checks.json \
  --seed 7 --n 120 \
  --ledger "$WORK/ledger" --report "$WORK/report.json" \
  --html "$SITE/report.html" --run-id "pages-quickstart"

echo "--- suggest, annotating the same report with the before -> after view"
uv run --quiet mutagraph suggest \
  --store examples/loto/plant.rl --checks examples/loto/checks.json \
  --ledger "$WORK/ledger" --out "$WORK/checks.augmented.json" --verify \
  --seed 7 --n 120 --html "$SITE/report.html" --html-after "$SITE/report-after.html" \
  --json > "$WORK/suggest.json" 2> "$WORK/suggest.err" || {
    # --verify exits 4 only when a harmless control starts firing, which would be a
    # real bug; surface the log rather than publish a half-built site.
    cat "$WORK/suggest.err" >&2
    exit 1
  }

echo "--- second domain: agent memory"
uv run --quiet python examples/agent_memory/build_store.py \
  --store "$WORK/archive.rl" --spec "$WORK/deck.jsonl" >/dev/null
uv run --quiet mutagraph run \
  --store "$WORK/archive.rl" --checks examples/agent_memory/checks.json \
  --spec "$WORK/deck.jsonl" \
  --ledger "$WORK/ledger-mem" --report "$WORK/report-mem.json" \
  --html "$SITE/report-agent-memory.html" --run-id "pages-agent-memory"

# Pull the headline numbers out of the JSON the run just wrote, so the landing page
# cannot drift from the reports it links to.
python3 - "$WORK" "$SITE" <<'PY'
import html
import json
import pathlib
import sys

work, site = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])


def numbers(report_path, after_path=None):
    report = json.loads(report_path.read_text())
    summary = report["summary"]
    unguarded = summary.get("unguarded_actionable", 0)
    descriptive = summary.get("survived_descriptive", 0)
    out = {
        "mutants": summary.get("mutants", 0),
        "semantic": summary.get("semantic", 0),
        "killed": summary.get("graph_kills", 0),
        "rate": 100.0 * summary.get("kill_rate_graph", 0.0),
        "unguarded": unguarded,
        "descriptive": descriptive,
    }
    if after_path and after_path.exists():
        verify = json.loads(after_path.read_text())["verify"]
        out["after_rate"] = 100.0 * verify["after"]["kill_rate_graph"]
        out["after_killed"] = verify["after"]["graph_killed"]
    return out


loto = numbers(work / "report.json", work / "suggest.json")
mem = numbers(work / "report-mem.json")

page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mutagraph — mutation testing for Cypher guard rules</title>
<style>
  :root {{ color-scheme: light dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 48px 24px 72px; background: #0d1117; color: #e6edf3;
         font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
  main {{ max-width: 760px; margin: 0 auto; }}
  h1 {{ font-size: 30px; line-height: 1.2; margin: 0 0 6px; letter-spacing: -0.01em; }}
  .sub {{ color: #8b949e; margin: 0 0 34px; font-size: 15px; }}
  p {{ margin: 0 0 18px; }}
  a {{ color: #79c0ff; text-decoration: none; border-bottom: 1px solid rgba(121,192,255,.3); }}
  a:hover {{ border-bottom-color: #79c0ff; }}
  .cards {{ display: grid; gap: 14px; margin: 30px 0 34px; }}
  .card {{ display: block; padding: 18px 20px; border: 1px solid #30363d; border-radius: 10px;
           background: #161b22; border-bottom-color: #30363d; }}
  .card:hover {{ border-color: #58a6ff; }}
  .card h2 {{ font-size: 16px; margin: 0 0 6px; color: #e6edf3; font-weight: 600; }}
  .card .num {{ font: 600 26px/1.1 ui-monospace, SFMono-Regular, Menlo, monospace;
                color: #3fb950; letter-spacing: -0.02em; }}
  .card .after {{ color: #8b949e; font-size: 13px; margin-top: 4px; }}
  code {{ font: 13px ui-monospace, SFMono-Regular, Menlo, monospace;
          background: #161b22; border: 1px solid #30363d; padding: 2px 6px; border-radius: 5px; }}
  footer {{ margin-top: 44px; padding-top: 22px; border-top: 1px solid #21262d;
            color: #8b949e; font-size: 13.5px; }}
</style></head>
<body><main>
<h1>Mutagraph</h1>
<p class="sub">Mutation testing for the Cypher rules your agents trust.</p>

<p>Mutagraph corrupts a copy of a Relate graph in hundreds of small, realistic ways,
re-runs every Cypher guard rule after each one, and reports what no rule noticed. No
notice is either a rule that looked and missed the change, or a part of the graph no
rule reads at all.</p>

<p>These pages are the real output of the quickstart in the
<a href="https://github.com/kketchup777-cpu/mutagraph">repository</a>, generated by
<code>scripts/build_site.sh</code> on every push.</p>

<div class="cards">
  <a class="card" href="report.html">
    <h2>Lockout/tagout plant — before</h2>
    <div class="num">{loto['rate']:.1f}%</div>
    <div class="after">{loto['killed']}/{loto['semantic']} semantic corruptions caught ·
      {loto['unguarded']} blind spots</div>
  </a>
  <a class="card" href="report-after.html">
    <h2>Same graph, after <code>mutagraph suggest</code></h2>
    <div class="num">{loto.get('after_rate', 0):.1f}%</div>
    <div class="after">{loto.get('after_killed', 0)}/{loto['semantic']} caught once mined
      guard rules are added — the before → after view</div>
  </a>
  <a class="card" href="report-agent-memory.html">
    <h2>Agent memory and tool permissions</h2>
    <div class="num">{mem['rate']:.1f}%</div>
    <div class="after">{mem['killed']}/{mem['semantic']} caught ·
      {mem['unguarded']} blind spots, on a separately written graph</div>
  </a>
</div>

<p>Each report is one static HTML file: a survivor map of every footprint the suite's
declared <code>reads</code> covers, which rule caught what, and where nothing looks at
all. Read the
<a href="https://github.com/kketchup777-cpu/mutagraph#readme">README</a> for the
commands that produce them, or
<a href="https://codespaces.new/kketchup777-cpu/mutagraph">open a Codespace</a> and run
them yourself.</p>

<footer>
<p>Generated by Mutagraph on the pinned <code>relate-db</code> 1.5.0 engine. The source
store was opened read-only; every mutant ran on a private clone and was rolled back.
The <code>suggest</code> rules on the after page are mined, deterministic, and need
human review — the count and degree families are snapshot rules.</p>
</footer>
</main></body></html>
"""
(site / "index.html").write_text(page, encoding="utf-8")
print(f"wrote {site / 'index.html'}")
print(f"  loto {loto['killed']}/{loto['semantic']} ({loto['rate']:.2f}%) -> "
      f"{loto.get('after_killed', 0)} ({loto.get('after_rate', 0):.2f}%), "
      f"unguarded {loto['unguarded']}")
print(f"  memory {mem['killed']}/{mem['semantic']} ({mem['rate']:.2f}%), "
      f"unguarded {mem['unguarded']}")
PY

# No external assets: fonts, styles and images must all be inline or absent.
if grep -REho 'src="https?://|url\(https?://|@import url\(' "$SITE"/*.html >/dev/null 2>&1; then
  echo "site references a remote asset; refusing to publish" >&2
  exit 1
fi

echo
echo "site/ contains:"
ls -l "$SITE"
