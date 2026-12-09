#!/usr/bin/env bash
# Mutagraph objective benchmark. Frozen contract: SPEC.md §7.
#   ./eval.sh            -> human log on stderr, final line on stdout: SCORE <0-100> + JSON breakdown
#   EVAL_SEEDS="201 202" ./eval.sh   -> held-out seeds for blind judging (default 101..105)
# Exit 0 when the run completed (score may be low); exit 3 when frozen files were tampered with.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
export PATH="$PATH:$HOME/.local/bin" DO_NOT_TRACK=1 RELATE_TELEMETRY=off
log() { echo "$*" >&2; }

# 0. tamper gate -----------------------------------------------------------------------
if ! (cd eval/frozen && shasum -a 256 -c SHA256SUMS >/dev/null 2>&1); then
  log "TAMPER: eval/frozen does not match eval/frozen/SHA256SUMS"; echo 'SCORE 0 {"error":"frozen files modified"}'; exit 3
fi

# 1. toolchain ------------------------------------------------------------------------
command -v relate >/dev/null || { log "relate CLI missing: bash scripts/install-relate-1.5.0.sh"; echo 'SCORE 0 {"error":"no relate"}'; exit 1; }
RELATE_VER="$(relate --version | head -1)"
case "$RELATE_VER" in
  *" 1.5."* | *" v1.5."*) ;;
  *)
    log "VERSION MISMATCH: found '${RELATE_VER}', but eval/frozen pins relate-db==1.5.0 (snapshot format v8)."
    log "Newer Relate CLIs (e.g. v1.6.0) write snapshot v9 during 'relate clone', which relate-db 1.5.0 cannot open."
    log "Install the pinned v1.5.0 CLI (SHA-256 verified) with: bash scripts/install-relate-1.5.0.sh"
    echo 'SCORE 0 {"error":"relate CLI version mismatch; need 1.5.x (run bash scripts/install-relate-1.5.0.sh)"}'
    exit 1
    ;;
esac
EPY=eval/.venv/bin/python
if [ ! -x "$EPY" ]; then
  uv venv -q eval/.venv --python 3.12 && uv pip install -q --python "$EPY" "relate-db==1.5.0" >&2 || { echo 'SCORE 0 {"error":"eval venv"}'; exit 1; }
fi
if [ -z "${MUTAGRAPH_CMD:-}" ]; then
  if [ -f pyproject.toml ]; then uv sync -q >&2 2>&1 || true; MUTAGRAPH_CMD="uv run --quiet mutagraph"; else MUTAGRAPH_CMD="false"; fi
fi
export MUTAGRAPH_CMD
log "relate: $(relate --version | head -1) | product cmd: $MUTAGRAPH_CMD"

# 2. smoke (10) + oracle selftest (5) --------------------------------------------------
smoke=0; smoke_test/run_smoke.sh >eval/smoke.log 2>&1 && smoke=10
log "smoke: $smoke/10 (eval/smoke.log)"
selftest=0; "$EPY" eval/frozen/oracle.py selftest >eval/selftest.log 2>&1 && selftest=5
log "oracle selftest: $selftest/5"

# 3. bench fixture + oracle ground truth ------------------------------------------------
rm -rf eval/out && mkdir -p eval/out
"$EPY" eval/frozen/oracle.py build --out eval/out/source.rl || { echo 'SCORE 0 {"error":"fixture build"}'; exit 1; }
for s in ${EVAL_SEEDS:-101 102 103 104 105}; do
  "$EPY" eval/frozen/oracle.py gen --store eval/out/source.rl --seed "$s" --n 40
done > eval/out/bench_spec.jsonl
"$EPY" eval/frozen/oracle.py eval --store eval/out/source.rl --spec eval/out/bench_spec.jsonl --report eval/out/oracle_bench.json
log "bench: $(wc -l < eval/out/bench_spec.jsonl | tr -d ' ') mutants | oracle: $("$EPY" -c 'import json;print(json.load(open("eval/out/oracle_bench.json"))["summary"])')"

# 4. product score (85) -----------------------------------------------------------------
prod=$("$EPY" eval/frozen/score.py) || prod='{"score_product":0,"error":"scorer crashed"}'
echo "$prod" > eval/out/score.json
"$EPY" - "$smoke" "$selftest" <<'EOF'
import json, sys
smoke, st = float(sys.argv[1]), float(sys.argv[2])
p = json.load(open("eval/out/score.json"))
for k, v in p.get("parts", {}).items():
    print(f"  {k:22s} {v['pts']:6.2f}/{v['max']:<3} {v['note']}", file=sys.stderr)
total = round(smoke + st + p.get("score_product", 0), 2)
out = {"score": total, "smoke": smoke, "oracle_selftest": st, **p}
json.dump(out, open("eval/out/score.json", "w"), indent=1)
print(f"SCORE {total} " + json.dumps({k: v["pts"] for k, v in p.get("parts", {}).items()} | {"smoke": smoke, "oracle_selftest": st}))
EOF
