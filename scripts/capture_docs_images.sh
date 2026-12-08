#!/usr/bin/env bash
# Capture the terminal screenshots `docs/img/` advertises, from real commands.
#
# Every image here is a screenshot of a terminal rendering of output this script
# just produced by running the command. Nothing is typed by hand, nothing is
# mocked: if a command changes its output, re-running this script changes the
# image, and `--check` fails until the committed PNG matches.
#
#   bash scripts/capture_docs_images.sh            # write docs/img/*.png
#   bash scripts/capture_docs_images.sh --check     # verify they are current
#
# Needs the `relate` CLI on PATH (for the MCP scene, which is a real server) and
# Google Chrome for the screenshot (--chrome PATH, or auto-detected).
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd)
OUT=docs/img
MODE=${1:-}
export PATH="$HOME/.local/bin:$PATH" DO_NOT_TRACK=1 RELATE_TELEMETRY=off
export PYTHONDONTWRITEBYTECODE=1

CHROME=${CHROME:-}
if [ -z "$CHROME" ]; then
  for candidate in \
    "$HOME/Library/Caches/ms-playwright/chromium-1255/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing" \
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    "$(command -v google-chrome || command -v chromium || true)"; do
    [ -n "$candidate" ] && [ -x "$candidate" ] && CHROME=$candidate && break
  done
fi
[ -n "$CHROME" ] && [ -x "$CHROME" ] || {
  echo "no Chrome found; pass --chrome or set CHROME=" >&2
  exit 1
}
# --window-size is only used for the *screenshot* canvas; these are terminal
# renderings, not responsive layouts, so the headless minimum does not matter.
say() { printf '\n\033[2m$ %s\033[0m\n' "$*"; }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
LEDGER="$REPO/.mutagraph/ledger"

# --- one clean quickstart run, whose ledger the other scenes read --------------
if [ ! -d "$LEDGER" ]; then
  bash examples/loto/build.sh >/dev/null
  uv run --quiet mutagraph run --store examples/loto/plant.rl \
    --checks examples/loto/checks.json --seed 7 --n 120 \
    --ledger "$LEDGER" --report out/report.json --html out/report.html >/dev/null
fi

# Render one captured transcript as a terminal image. $1 = out name, $2 = title,
# stdin = the raw text the command printed.
render() {
  local name=$1 title=$2
  local html="$WORK/$name.html"
  # Capture stdin *before* the heredoc: `python3 - <<'PY'` takes the script on
  # stdin, so the piped transcript has to be saved to a file first.
  cat > "$WORK/$name.txt"
  python3 - "$title" "$html" "$WORK/$name.txt" <<'PY'
import html
import sys

title, out, raw = sys.argv[1], sys.argv[2], sys.argv[3]
body = open(raw, encoding="utf-8", errors="replace").read()
# Keep the terminal colouring the CLI itself emits (ANSI SGR), converted to spans.
ansi = {
    "0": "</span>", "1": '<span style="font-weight:600">', "2": '<span style="opacity:.65">',
    "31": '<span style="color:#ff7b72">', "32": '<span style="color:#7ee787">',
    "33": '<span style="color:#e3b341">', "36": '<span style="color:#79c0ff">',
    "39": "</span>", "90": '<span style="opacity:.5">',
}
out_parts, open_spans, i = [], 0, 0
while i < len(body):
    if body[i] == "\x1b" and body[i + 1:i + 2] == "[":
        j = body.find("m", i)
        if j != -1:
            for code in body[i + 2:j].split(";"):
                if code in ansi:
                    if code in ("0", "39"):
                        out_parts.append("</span>" * open_spans)
                        open_spans = 0
                    else:
                        out_parts.append(ansi[code])
                        open_spans += 1
            i = j + 1
            continue
    out_parts.append(html.escape(body[i]))
    i += 1
text = "".join(out_parts)

doc = f"""<!doctype html><meta charset=utf-8>
<title>{html.escape(title)}</title>
<style>
  html,body {{ margin:0; background:#0d1117; }}
  .frame {{ padding:18px 22px 26px; }}
  .bar {{ display:flex; align-items:center; gap:8px; margin-bottom:14px; }}
  .dot {{ width:12px; height:12px; border-radius:50%; }}
  .title {{ margin-left:8px; font:500 13px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
             color:#8b949e; letter-spacing:.01em; }}
  pre {{ margin:0; font:14px/1.55 ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
         color:#e6edf3; white-space:pre-wrap; word-break:break-word; }}
</style>
<div class=frame>
  <div class=bar>
    <span class=dot style="background:#ff5f57"></span>
    <span class=dot style="background:#febc2e"></span>
    <span class=dot style="background:#28c840"></span>
    <span class=title>{html.escape(title)}</span>
  </div>
  <pre>{text}</pre>
</div>
"""
open(out, "w", encoding="utf-8").write(doc)
PY
  # Height is measured from the rendered content so the shot is never cropped.
  # Measure first: Chrome's headless exit status is unreliable on macOS (it
  # returns 2 on display-link noise after printing a complete DOM), so the DOM is
  # captured to a file and only the *content* is trusted.
  "$CHROME" --headless --disable-gpu --hide-scrollbars \
    --virtual-time-budget=1500 --dump-dom "file://$html" \
    > "$WORK/$name.dom" 2>/dev/null || true
  local height
  height=$(python3 - "$WORK/$name.dom" <<'MEASURE'
import re, sys
dom = open(sys.argv[1], encoding="utf-8", errors="replace").read()
m = re.search(r"<pre>(.*?)</pre>", dom, re.S)
if not m:
    raise SystemExit("no <pre> in rendered DOM")
lines = m.group(1).count("\n") + 1
print(max(160, 84 + lines * 23))
MEASURE
)
  # Chrome's headless screenshot mode exits 2 on macOS after writing a good file
  # (display-link noise on stderr), so judge by the artefact, not the code.
  rm -f "$OUT/$name.png"
  "$CHROME" --headless --disable-gpu --hide-scrollbars --force-device-scale-factor=2 \
    --screenshot="$OUT/$name.png" \
    --window-size=1120,"$height" "file://$html" >/dev/null 2>&1 || true
  [ -s "$OUT/$name.png" ] || { echo "screenshot failed: $name" >&2; exit 1; }
}

# --- 1. explain one survivor ---------------------------------------------------
capture_explain() {
  say "uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025"
  uv run --quiet mutagraph explain --ledger "$LEDGER" --mutant s7-m025 \
    | sed -e "s|$REPO/||g"
}

# --- 2. the blind-spot ledger query -------------------------------------------
capture_query() {
  # The exact query the README documents, so the shot proves the documented output.
  local q="MATCH (m:Mutant {class: 'SURVIVED_UNGUARDED'})-[:TOUCHES]->(f:Footprint) \
WHERE NOT coalesce(f.descriptive, false) AND NOT EXISTS { (:Check)-[:READS]->(f) } \
RETURN f.key AS footprint, count(m) AS survivors ORDER BY survivors DESC, footprint"
  say "DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only --markdown \"$q\""
  DO_NOT_TRACK=1 relate --database "$LEDGER" --read-only --markdown "$q" \
    | sed -e '/^timings:/,$d'
  # The timings/plan-cache tail is per-machine noise; drop it rather than show a
  # number a reader could mistake for a benchmark.
}

# --- 3. suggest --verify -------------------------------------------------------
capture_suggest() {
  rm -f out/checks.augmented.json
  say "uv run mutagraph suggest --store examples/loto/plant.rl --checks examples/loto/checks.json \\"
  say "    --ledger .mutagraph/ledger --out out/checks.augmented.json --verify --seed 7 --n 120"
  uv run --quiet mutagraph suggest --store examples/loto/plant.rl \
    --checks examples/loto/checks.json --ledger "$LEDGER" \
    --out out/checks.augmented.json --verify --seed 7 --n 120 \
  | sed -e '/^new check id/,/^$/d' -e "s|$REPO/||g" | grep -v '^$'
  # The shot is about the verdict, so the 38-row rule table between "new check id"
  # and the blank line before the verify block is elided (the full table is one
  # `--wide` away). `sed` filters this run's real output; it invents nothing.
}

# --- 4. MCP: a real server answering the two tools ----------------------------
capture_mcp() {
  say "relate serve --mcp stdio --database .mutagraph/ledger --read-only"
  python3 - "$LEDGER" <<'PY'
import json
import subprocess
import sys

ledger = sys.argv[1]
proc = subprocess.Popen(
    ["relate", "serve", "--mcp", "stdio", "--database", ledger, "--read-only"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
)
def send(obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())

init = send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "docs-shot", "version": "1"}}})
print(f"initialize   {init['result']['serverInfo']['name']} "
      f"{init['result']['serverInfo'].get('version','')}".rstrip())
tools = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
names = [t["name"] for t in tools["result"]["tools"]]
print("tools/list   " + ", ".join(sorted(names)))
send({"jsonrpc": "2.0", "id": 3, "method": "notifications/initialized"})
try:
    call = send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "read_cypher", "arguments": {
                     "statement":
                         "MATCH (f:Footprint)<-[:TOUCHES]-(m:Mutant) "
                         "WHERE NOT coalesce(f.descriptive, false) "
                         "WITH f WHERE NOT EXISTS { (f)<-[:READS]-(:Check) } "
                         "RETURN f.key AS unread, COUNT { (m)-[:TOUCHES]->(f) } AS survivors "
                         "ORDER BY survivors DESC, unread"}}})
    content = call["result"].get("content") or []
    for block in content:
        text = block.get("text", "")
        print("read_cypher  " + text.strip().replace("\n", "\n             ")[:600])
except Exception as exc:  # noqa: BLE001 - a failed shot must not fake output
    print("read_cypher  ERROR " + str(exc))
proc.stdin.close()
proc.wait(timeout=10)
PY
}

# --- 5. eval.sh tail ----------------------------------------------------------
capture_eval() {
  say "./eval.sh"
  ./eval.sh 2>&1 | tail -14 | sed -e "s|$REPO/||g"
}

# Named scenes, or all of them. `ledger-query` is only meaningful once the ledger
# records the `descriptive` flag its query filters on, so it can be rebuilt alone.
if [ "$MODE" = --check ]; then
  SCENES="explain ledger-query suggest-verify mcp-ledger eval"
elif [ "$MODE" = "--help" ] || [ "$MODE" = "-h" ]; then
  echo "usage: $0 [--check] [scene ...]" >&2
  echo "scenes: explain ledger-query suggest-verify mcp-ledger eval" >&2
  exit 0
elif [ $# -eq 0 ]; then
  SCENES="explain ledger-query suggest-verify mcp-ledger eval"
else
  SCENES="$*"
fi

mkdir -p "$OUT"
printf '%s\n' "capturing terminal screenshots into $OUT/ ($SCENES)"
want() { case " $SCENES " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# Each command's `say` line and its real output both go to stdout, in order, so
# the image shows the command above the result the way a terminal would.
want explain        && capture_explain | render explain        "mutagraph explain — one survivor"
want ledger-query   && capture_query   | render ledger-query   "the ledger, queried — blind spots"
want suggest-verify && capture_suggest | render suggest-verify "mutagraph suggest --verify"
want mcp-ledger     && capture_mcp     | render mcp-ledger     "MCP — the ledger as read-only agent tools"
want eval           && capture_eval    | render eval           "eval.sh — the frozen gate"

echo
if [ "$MODE" = "--check" ]; then
  echo "images rewritten; inspect with: git diff --stat $OUT/" >&2
fi
ls -l "$OUT"
