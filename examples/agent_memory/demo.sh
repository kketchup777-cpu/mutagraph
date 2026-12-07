#!/usr/bin/env bash
# Mutagraph demo — agent memory and tool permissions (archive desk).
#
# The second domain, and the more interesting one for agents: three assistants
# share one catalogue tool, and the guard rules have to notice a revoked
# permission or a belief cited to the wrong source.
#
# build store -> run the fixed replay deck -> read the survivors -> propose
# guards -> prove the lift
#
# Needs only `uv`: the store is built by the pinned Python engine
# (relate-db==1.5.0), so no `relate` CLI is required. No network, no keys.
# Writes under .mutagraph/demo/agent_memory/ (gitignored).
#
#   bash examples/agent_memory/demo.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

export PATH="$HOME/.local/bin:$PATH" DO_NOT_TRACK=1 RELATE_TELEMETRY=off

OUT=.mutagraph/demo/agent_memory

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
need() { command -v "$1" >/dev/null || { echo "missing: $1 ($2)" >&2; exit 1; }; }
need uv "curl -LsSf https://astral.sh/uv/install.sh | sh"

rm -rf "$OUT"
mkdir -p "$OUT"

say "1/4  build the archive store and its replay deck"
# The deck is authored alongside the scenario, so this demo has a fixed 68
# mutants (56 semantic + 12 equivalent controls) rather than a seeded draw.
uv run --quiet python examples/agent_memory/build_store.py \
  --store "$OUT/archive.rl" --spec "$OUT/deck.jsonl"

say "2/4  mutate it with the fixed replay deck"
uv run --quiet mutagraph run --store "$OUT/archive.rl" \
  --checks examples/agent_memory/checks.json --spec "$OUT/deck.jsonl" \
  --ledger "$OUT/ledger" --report "$OUT/report.json" --html "$OUT/report.html"

say "3/4  what does the access-control suite miss?"
uv run --quiet mutagraph survivors --ledger "$OUT/ledger" --unguarded

say "4/4  propose guards, then prove the lift on the same deck"
rm -f "$OUT/checks.augmented.json"
uv run --quiet mutagraph suggest --store "$OUT/archive.rl" \
  --checks examples/agent_memory/checks.json --ledger "$OUT/ledger" \
  --out "$OUT/checks.augmented.json" --verify --spec "$OUT/deck.jsonl" \
  --html "$OUT/report.html"

cat <<'EOF'

------------------------------------------------------------
Artefacts (all under $OUT/):
  archive.rl              the synthetic archive graph
  deck.jsonl              the 68-mutant replay deck
  ledger/                 the run, as a queryable Relate graph
  report.html             survivor map, annotated with the proposals
  checks.augmented.json   the 5 original checks + the mined guards

The same two commands work on any Relate store whose nodes carry `uid` and
whose relationships carry `rid` — this domain is just the second proof.
------------------------------------------------------------
EOF
