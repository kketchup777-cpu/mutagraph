#!/usr/bin/env bash
# Mutagraph demo — OSHA lockout/tagout (29 CFR 1910.147).
#
# build store -> run mutants -> read the survivors -> propose guards -> prove the lift
#
# Needs only `uv`: the store is built and copied by the pinned Python engine
# (relate-db==1.5.0), so no `relate` CLI is required anywhere in this script.
# The CLI is still useful for exploring the ledger and for `relate serve --mcp`.
# No API keys, no network. Everything is written under .mutagraph/demo/loto/
# inside the repo, which is gitignored; re-running rebuilds it from scratch.
#
#   bash examples/loto/demo.sh [N]     # N = mutants to run (default 200)
set -euo pipefail
cd "$(dirname "$0")/../.."

export PATH="$HOME/.local/bin:$PATH" DO_NOT_TRACK=1 RELATE_TELEMETRY=off

N="${1:-200}"
OUT=.mutagraph/demo/loto

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
need() { command -v "$1" >/dev/null || { echo "missing: $1 ($2)" >&2; exit 1; }; }
need uv "curl -LsSf https://astral.sh/uv/install.sh | sh"

rm -rf "$OUT"
mkdir -p "$OUT"

say "1/4  build the plant store"
bash examples/loto/build.sh

say "2/4  mutate it: $N mutants over the quickstart suite"
# --seed makes the deck reproducible, so the demo prints the same numbers twice.
uv run --quiet mutagraph run --store examples/loto/plant.rl \
  --checks examples/loto/checks.json --seed 7 --n "$N" \
  --ledger "$OUT/ledger" --report "$OUT/report.json" --html "$OUT/report.html"

say "3/4  what does the suite miss?"
uv run --quiet mutagraph survivors --ledger "$OUT/ledger" --unguarded

say "4/4  propose guards from those survivors, then prove the lift"
rm -f "$OUT/checks.augmented.json"
uv run --quiet mutagraph suggest --store examples/loto/plant.rl \
  --checks examples/loto/checks.json --ledger "$OUT/ledger" \
  --out "$OUT/checks.augmented.json" --verify --seed 7 --n "$N" --html "$OUT/report.html"

cat <<'EOF'

------------------------------------------------------------
Artefacts (all under $OUT/):
  ledger/                 the run, as a queryable Relate graph
  report.json             machine-readable §5.4 report
  report.html             survivor map, annotated with the proposals
  checks.augmented.json   original suite + mined guards

Ask the ledger directly (needs the relate CLI, for exploration only):
  DO_NOT_TRACK=1 relate --database $OUT/ledger --read-only \\
    "MATCH (s:Suggestion)-[:GUARDS]->(f:Footprint) RETURN s.id AS id, f.key AS footprint"

Re-run the augmented suite:
  uv run mutagraph run --store examples/loto/plant.rl \\
    --checks $OUT/checks.augmented.json --seed 7 --n $N \\
    --ledger $OUT/ledger2 --report $OUT/report2.json
------------------------------------------------------------
EOF
