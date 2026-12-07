#!/usr/bin/env bash
# Relate persistent-disk smoke test. Each phase is a separate process.
# Usage: smoke_test/run_smoke.sh   (exit 0 = every check passed)
set -uo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
export RELATE_TELEMETRY=off DO_NOT_TRACK=1

PY=.venv/bin/python
if [ ! -x "$PY" ]; then
  uv venv -q .venv --python 3.12 && uv pip install -q --python "$PY" "relate-db==1.5.0" || exit 1
fi
command -v relate >/dev/null || { echo "FAIL relate CLI missing (curl -sSfL https://relatedb.ai/install.sh | bash)"; exit 1; }

rm -rf data && mkdir -p data
fail=0
step() { echo "== $*"; "$@" || fail=1; }

echo "relate CLI: $(relate --version | head -1) | python client: $($PY -c 'import relate;print(relate.__version__)')"
step $PY smoke.py write
step $PY smoke.py reload
step $PY smoke.py crash
step $PY smoke.py lock
step $PY smoke.py reload   # still clean after crash + lock phases

echo "== CLI cross-check (separate binary, read-only)"
out=$(relate --database data/smoke.rl --read-only --mode envelope \
  "MATCH (c:Claim)-[:SUPPORTED_BY]->(:Chunk)-[:PART_OF]->(d:Document) RETURN c.id AS claim, d.id AS doc")
echo "$out"
echo "$out" | grep -q '"doc":"doc-osha-1910-147"' && echo "PASS cli:read .rl written by python" || { echo "FAIL cli:read"; fail=1; }

relate --database data/smoke.rl --read-only "CREATE (:X)" >/dev/null 2>&1; rc=$?
[ "$rc" = 6 ] && echo "PASS cli:read-only write -> exit 6" || { echo "FAIL cli:read-only write exit=$rc"; fail=1; }

relate info --database data/smoke.rl | head -8

echo "== clone .rl -> json directory store + reopen"
relate clone --to-snapshot-format json data/smoke.rl data/smoke_clone >/dev/null 2>&1 || { echo "FAIL clone"; fail=1; }
n=$(relate --database data/smoke_clone --read-only --mode envelope "MATCH (n) RETURN count(n) AS n" | grep -o '"n":[0-9]*')
[ "$n" = '"n":8' ] && echo "PASS clone:reopened with 8 nodes" || { echo "FAIL clone count $n"; fail=1; }

echo "== on-disk artefacts"
ls -la data/smoke.rl; ls data/smoke_dir; du -sh data/*

[ $fail = 0 ] && echo "SMOKE: ALL PASS" || echo "SMOKE: FAILURES"
exit $fail
