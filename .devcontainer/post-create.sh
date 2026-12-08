#!/usr/bin/env bash
# Everything `README.md` installs, in the order it installs it.
#
# Run by `postCreateCommand`, so a Codespace is ready the moment it opens: the
# engine, the package and the demo store are all in place and the 3-command
# quickstart works with no further setup.
set -euo pipefail
cd "$(dirname "$0")/.."

export PATH="$HOME/.local/bin:$PATH"
export DO_NOT_TRACK=1 RELATE_TELEMETRY=off

echo "--- relate CLI"
if command -v relate >/dev/null 2>&1; then
  echo "already installed: $(relate --version | head -1)"
else
  curl -sSfL https://relatedb.ai/install.sh | bash
fi
relate --version | head -1

echo "--- uv"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
uv --version

echo "--- uv sync"
uv sync --quiet

echo "--- demo store"
# Written by the pinned Python engine (relate-db==1.5.0), never by the CLI, so
# a newer CLI cannot leave a store the engine cannot open.
uv run --quiet mutagraph build-demo --domain loto --store examples/loto/plant.rl --force

echo "--- smoke: one mutation run"
uv run --quiet mutagraph run \
  --store examples/loto/plant.rl --checks examples/loto/checks.json \
  --seed 7 --n 20 --ledger .mutagraph/ledger --report out/report.json --quiet

echo "ready: try \`bash examples/loto/demo.sh\`"
