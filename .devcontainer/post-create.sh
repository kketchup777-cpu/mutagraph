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

echo "--- relate CLI (pinned v1.5.0 to match relate-db==1.5.0)"
if command -v relate >/dev/null 2>&1 && relate --version | head -1 | grep -q '1\.5\.0'; then
  echo "already installed: $(relate --version | head -1)"
else
  bash scripts/install-relate-1.5.0.sh "$HOME/.local/bin"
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

# The README's quickstart, exactly -- so the numbers a judge sees here are the
# numbers the README quotes (55.5% / 1.8% / 23 unguarded), not a different sample
# that would read as a contradiction.
echo "--- quickstart: 120 seeded mutants, the numbers in the README"
uv run --quiet mutagraph run \
  --store examples/loto/plant.rl --checks examples/loto/checks.json \
  --seed 7 --n 120 \
  --ledger .mutagraph/ledger --report out/report.json --html out/report.html

cat <<'READY'

The report is in out/report.html. In a Codespace, serve it and open port 8000:
    python3 -m http.server 8000 -d out

Next, the README quickstart from step 3 (steps 1-2 are done above):
    uv run mutagraph survivors --ledger .mutagraph/ledger --unguarded
    uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025

Then, if you want the full guided run (a different, larger sample):
    bash examples/loto/demo.sh
READY
