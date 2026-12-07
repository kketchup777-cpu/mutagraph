#!/usr/bin/env bash
# Build the quickstart store from examples/loto/plant.cypher.
#
# The store is generated rather than committed so the Cypher file stays the one
# readable source of truth, and so a judge can edit the plant and re-run.
#
#   bash examples/loto/build.sh && uv run mutagraph run ...
set -euo pipefail
cd "$(dirname "$0")"

export PATH="$HOME/.local/bin:$PATH"
export RELATE_TELEMETRY=off DO_NOT_TRACK=1

command -v relate >/dev/null || {
  echo "relate CLI missing: curl -sSfL https://relatedb.ai/install.sh | bash" >&2
  exit 1
}

rm -f plant.rl
relate query --database plant.rl --mode envelope < plant.cypher >/dev/null

nodes=$(relate --database plant.rl --read-only --mode envelope \
  "MATCH (n) RETURN count(n) AS n" | sed -n 's/.*"rows":\[{"n":\([0-9]*\)}.*/\1/p')
rels=$(relate --database plant.rl --read-only --mode envelope \
  "MATCH ()-[r]->() RETURN count(r) AS n" | sed -n 's/.*"rows":\[{"n":\([0-9]*\)}.*/\1/p')
echo "built examples/loto/plant.rl — ${nodes:-?} nodes, ${rels:-?} relationships"
