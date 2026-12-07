#!/usr/bin/env bash
# Build the quickstart store from examples/loto/plant.cypher.
#
# The store is generated rather than committed so the Cypher file stays the one
# readable source of truth, and so a judge can edit the plant and re-run.
#
# The store is written by `mutagraph build-demo`, i.e. by the *pinned* Python
# engine (relate-db==1.5.0), never by the `relate` CLI. install.sh always
# installs the newest CLI, and Relate stores migrate forward only, so a
# CLI-written store can be unreadable to the engine that has to open it.
#
#   bash examples/loto/build.sh && uv run mutagraph run ...
set -euo pipefail
cd "$(dirname "$0")/../.."

export RELATE_TELEMETRY=off DO_NOT_TRACK=1

command -v uv >/dev/null || {
  echo "uv missing: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
}

uv run --quiet mutagraph build-demo --domain loto --store examples/loto/plant.rl --force
