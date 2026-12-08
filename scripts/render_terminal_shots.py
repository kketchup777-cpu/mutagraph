#!/usr/bin/env python3
"""Render the terminal screenshots in ``docs/img/`` from real command output.

Three things this is designed to guarantee, because the previous ad-hoc script got
each of them wrong:

1. **The text in the image is a real run's output.** Every scene runs its command in a
   clean copy of the repo (``git archive`` into a temp dir), captures stdout+stderr, and
   renders exactly that. Nothing is typed by hand.
2. **The transcript is committed next to the image.** ``docs/img/<scene>.txt`` holds the
   exact text that was rendered. ``--check`` re-runs every scene and compares, so a
   changed output shows up as a failing test rather than a quietly stale picture.
3. **Continuation lines are not commands.** A multi-line command is joined the way a
   shell shows it: one prompt, then ``\\`` continuations indented. The old renderer
   called its ``say`` helper once per line, which produced a second ``$ `` prompt on the
   continuation and a blank line above it.

Usage::

    python3 scripts/render_terminal_shots.py            # render every scene
    python3 scripts/render_terminal_shots.py --check     # compare, do not write
    python3 scripts/render_terminal_shots.py explain suggest-verify

``--check`` needs no browser: it compares text. Rendering needs ego lite
(``ego-browser``), which is the only browser this repo uses for screenshots.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "img"

#: Values that legitimately differ between runs on different machines, and must be
#: masked before comparing a committed transcript with a fresh one.
VOLATILE = (
    (re.compile(r"median [0-9.]+ → [0-9.]+ ms/mutant"), "median <before> → <after> ms/mutant"),
    (re.compile(r"median [0-9.]+ ms/mutant"), "median <n> ms/mutant"),
    (re.compile(r'"elapsed_ms":[0-9.eE+-]+'), '"elapsed_ms":<n>'),
    (re.compile(r'"parse_ms":[0-9.eE+-]+'), '"parse_ms":<n>'),
    (re.compile(r'"plan_ms":[0-9.eE+-]+'), '"plan_ms":<n>'),
    (re.compile(r'"execute_ms":[0-9.eE+-]+'), '"execute_ms":<n>'),
    (re.compile(r'"lex_parse_ms":[0-9.eE+-]+'), '"lex_parse_ms":<n>'),
    (re.compile(r'"rewrite_ms":[0-9.eE+-]+'), '"rewrite_ms":<n>'),
    (re.compile(r'"lower_ms":[0-9.eE+-]+'), '"lower_ms":<n>'),
    (re.compile(r'"result_generation_ms":[0-9.eE+-]+'), '"result_generation_ms":<n>'),
    (re.compile(r"^run-[0-9TZ]+-[0-9a-f]+", re.M), "run-<stamp>-<suffix>"),
)


def mask_volatile(text: str) -> str:
    """Replace numbers that legitimately vary between machines and runs."""
    for pattern, replacement in VOLATILE:
        text = pattern.sub(replacement, text)
    return text


@dataclass
class Scene:
    name: str
    title: str
    #: The command as it should appear on screen, one entry per displayed line.
    #: Multi-line entries are rendered as a single prompt + indented continuations.
    command: list[str]
    #: Populated by running the command.
    output: str = ""
    notes: str = ""
    extra_files: tuple[str, ...] = field(default=())

    def display_command(self) -> str:
        """The command block as a terminal would show it: one prompt, continuations.

        The authored lines keep their trailing backslash, because that is what makes a
        wrapped command readable. The one thing not repeated is the prompt: a real
        shell would print a `>` continuation marker per line, which reads like noise in
        a still image and used to be rendered as a second `$`.
        """
        if len(self.command) == 1:
            return "$ " + self.command[0]
        lines = ["$ " + self.command[0]]
        lines += ["    " + line for line in self.command[1:]]
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# scenes
# ---------------------------------------------------------------------------

SCENES: dict[str, Scene] = {
    "explain": Scene(
        name="explain",
        title="mutagraph explain — one survivor",
        command=["uv run mutagraph explain --ledger .mutagraph/ledger --mutant s7-m025"],
    ),
    "ledger-query": Scene(
        name="ledger-query",
        title="the ledger, queried — blind spots",
        command=[
            "DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only --markdown \\",
            '"MATCH (m:Mutant {class: \'SURVIVED_UNGUARDED\'})-[:TOUCHES]->(f:Footprint) \\',
            "WHERE NOT coalesce(f.descriptive, false) AND NOT EXISTS { (:Check)-[:READS]->(f) } \\",
            'RETURN f.key AS footprint, count(m) AS survivors ORDER BY survivors DESC, footprint"',
        ],
    ),
    "suggest-verify": Scene(
        name="suggest-verify",
        title="mutagraph suggest --verify",
        command=[
            "uv run mutagraph suggest --store examples/loto/plant.rl \\",
            "    --checks examples/loto/checks.json --ledger .mutagraph/ledger \\",
            "    --out out/checks.augmented.json --verify --seed 7 --n 120",
        ],
    ),
    "mcp-ledger": Scene(
        name="mcp-ledger",
        title="MCP — the ledger as read-only agent tools",
        command=["relate serve --mcp stdio --database .mutagraph/ledger --read-only"],
    ),
    "eval": Scene(
        name="eval",
        title="eval.sh — the frozen gate",
        command=["./eval.sh"],
    ),
}

ORDER = ["explain", "ledger-query", "suggest-verify", "mcp-ledger", "eval"]


# ---------------------------------------------------------------------------
# running the scenes in a clean copy
# ---------------------------------------------------------------------------

_ENV = {
    "DO_NOT_TRACK": "1",
    "RELATE_TELEMETRY": "off",
    "PYTHONDONTWRITEBYTECODE": "1",
    # Reuse the developer's venv so the copy needs no sync; the *store* and ledger are
    # in the copy, so nothing it writes touches the real checkout.
    "UV_PROJECT_ENVIRONMENT": str(ROOT / ".venv"),
}


def _run(cmd: str, cwd: Path, env: dict | None = None) -> str:
    """Run one shell command and return its combined output, minus trailing blanks."""
    merged = {**os.environ, **_ENV, **(env or {})}
    result = subprocess.run(
        ["bash", "-lc", cmd],
        cwd=cwd,
        env=merged,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"command failed ({result.returncode}) in {cwd}:\n  {cmd}\n"
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
        )
    return (result.stdout + result.stderr).rstrip("\n")


#: Paths that are generated, ignored, or irrelevant to a scene. Excluded so a scene
#: sees the committed project and not the author's scratch dirs.
_EXCLUDE = shutil.ignore_patterns(
    ".git", ".venv", ".mutagraph", "out", "site", "node_modules",
    "__pycache__", "*.pyc", ".pytest_cache", ".pipi",
)


def make_clean_copy(dest: Path) -> Path:
    """Copy the *working tree* into ``dest``, skipping generated and ignored paths.

    The working tree, not ``git archive HEAD``: re-rendering an image before
    committing the change that alters its output would otherwise photograph the
    previous commit. The copy is still clean -- no ledger, no scratch, no venv -- so a
    scene cannot read anything the author happened to leave lying around.
    """
    shutil.copytree(ROOT, dest, ignore=_EXCLUDE, dirs_exist_ok=True)
    return dest


def prepare(copy: Path) -> Path:
    """Build the demo store and one ledger every scene reads."""
    _run("bash examples/loto/build.sh", copy)
    _run(
        "uv run --quiet mutagraph run --store examples/loto/plant.rl "
        "--checks examples/loto/checks.json --seed 7 --n 120 "
        "--ledger .mutagraph/ledger --report out/report.json --html out/report.html",
        copy,
    )
    return copy / ".mutagraph" / "ledger"


def run_scene(scene: Scene, copy: Path) -> str:
    """Produce the on-screen transcript: the command, then what it printed."""
    if scene.name == "explain":
        out = _run(
            "uv run --quiet mutagraph explain --ledger .mutagraph/ledger "
            "--mutant s7-m025",
            copy,
        )
    elif scene.name == "ledger-query":
        query = (
            "MATCH (m:Mutant {class: 'SURVIVED_UNGUARDED'})-[:TOUCHES]->(f:Footprint) "
            "WHERE NOT coalesce(f.descriptive, false) "
            "AND NOT EXISTS { (:Check)-[:READS]->(f) } "
            "RETURN f.key AS footprint, count(m) AS survivors "
            "ORDER BY survivors DESC, footprint"
        )
        out = _run(
            f'DO_NOT_TRACK=1 relate --database .mutagraph/ledger --read-only '
            f'--markdown "{query}"',
            copy,
        )
        # Per-machine timings are noise for a reader; keep the table only.
        out = out.split("\ntimings:")[0]
    elif scene.name == "suggest-verify":
        out = _run(
            "rm -f out/checks.augmented.json; "
            "uv run --quiet mutagraph suggest --store examples/loto/plant.rl "
            "--checks examples/loto/checks.json --ledger .mutagraph/ledger "
            "--out out/checks.augmented.json --verify --seed 7 --n 120",
            copy,
        )
        # The 38-row rule table sits between the header and the verdict; the shot is
        # about the verdict, and the full table is one `--wide` away.
        out = _drop_rule_table(out)
    elif scene.name == "mcp-ledger":
        out = _run_mcp(copy)
    elif scene.name == "eval":
        full = _run("./eval.sh", copy)
        out = "\n".join(full.splitlines()[-14:])
    else:  # pragma: no cover - guarded by ORDER
        raise SystemExit(f"unknown scene {scene.name}")
    # Absolute paths must never reach an image. Stripping the longest prefix first
    # matters: on macOS the temp dir resolves through /private, so the copy reported by
    # mkdtemp can be a prefix of the path the tools print. Replacing the short form
    # first turned ".../private/var/.../out" into "/privateout".
    for prefix in sorted({copy.resolve(), copy, ROOT.resolve(), ROOT}, key=lambda p: -len(str(p))):
        out = out.replace(str(prefix) + "/", "")
    return out.rstrip("\n")


def _drop_rule_table(text: str) -> str:
    """Remove the `new check id` table rows, keeping the summary and the verdict."""
    lines = text.splitlines()
    kept: list[str] = []
    in_table = False
    for line in lines:
        if line.startswith("new check id"):
            in_table = True
            continue
        if in_table:
            # The table ends at the first blank line or at the verdict block.
            if not line.strip() or line.startswith(("verify", "families")):
                in_table = False
            else:
                continue
        if line.strip():
            kept.append(line)
    return "\n".join(kept)


def _run_mcp(copy: Path) -> str:
    """Drive the real MCP server over JSON-RPC and capture what it answers."""
    ledger = str(copy / ".mutagraph" / "ledger")
    script = r'''
import json, subprocess, sys
ledger = sys.argv[1]
proc = subprocess.Popen(
    ["relate", "serve", "--mcp", "stdio", "--database", ledger, "--read-only"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
)
def send(obj):
    proc.stdin.write(json.dumps(obj) + "\n"); proc.stdin.flush()
    return json.loads(proc.stdout.readline())
init = send({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
    "protocolVersion":"2025-06-18","capabilities":{},
    "clientInfo":{"name":"docs-shot","version":"1"}}})
info = init["result"]["serverInfo"]
print(f"initialize   {info['name']} {info.get('version','')}".rstrip())
tools = send({"jsonrpc":"2.0","id":2,"method":"tools/list"})
print("tools/list   " + ", ".join(sorted(t["name"] for t in tools["result"]["tools"])))
send({"jsonrpc":"2.0","id":3,"method":"notifications/initialized"})
call = send({"jsonrpc":"2.0","id":4,"method":"tools/call","params":{
    "name":"read_cypher","arguments":{"statement":
        "MATCH (f:Footprint)<-[:TOUCHES]-(m:Mutant) "
        "WHERE NOT coalesce(f.descriptive, false) "
        "WITH f WHERE NOT EXISTS { (f)<-[:READS]-(:Check) } "
        "RETURN f.key AS unread, COUNT { (m)-[:TOUCHES]->(f) } AS survivors "
        "ORDER BY survivors DESC, unread"}}})
for block in call["result"].get("content") or []:
    print("read_cypher  " + block.get("text","").strip()[:600])
proc.stdin.close(); proc.wait(timeout=10)
'''
    merged = {**os.environ, **_ENV}
    result = subprocess.run(
        [sys.executable, "-c", script, ledger],
        cwd=copy,
        env=merged,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"MCP scene failed:\n{result.stderr}")
    return result.stdout.rstrip("\n")


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

_ANSI = {
    "0": "</span>", "1": '<span style="font-weight:600">', "2": '<span style="opacity:.65">',
    "31": '<span style="color:#ff7b72">', "32": '<span style="color:#7ee787">',
    "33": '<span style="color:#e3b341">', "36": '<span style="color:#79c0ff">',
    "39": "</span>", "90": '<span style="opacity:.5">',
}


def ansi_to_html(text: str) -> str:
    """Convert the CLI's own SGR colouring into spans; escape everything else."""
    parts: list[str] = []
    open_spans = 0
    i = 0
    while i < len(text):
        if text[i] == "\x1b" and text[i + 1:i + 2] == "[":
            j = text.find("m", i)
            if j != -1:
                for code in text[i + 2:j].split(";"):
                    if code in _ANSI:
                        if code in ("0", "39"):
                            parts.append("</span>" * open_spans)
                            open_spans = 0
                        else:
                            parts.append(_ANSI[code])
                            open_spans += 1
                i = j + 1
                continue
        parts.append(html.escape(text[i]))
        i += 1
    parts.append("</span>" * open_spans)
    return "".join(parts)


def build_html(scene: Scene) -> str:
    """One self-contained page: title bar, the command, then the real output."""
    command = html.escape(scene.display_command())
    body = ansi_to_html(scene.output)
    return f"""<!doctype html><meta charset=utf-8>
<title>{html.escape(scene.title)}</title>
<style>
  html,body {{ margin:0; background:#0d1117; }}
  .frame {{ padding:18px 22px 26px; }}
  .bar {{ display:flex; align-items:center; gap:8px; margin-bottom:14px; }}
  .dot {{ width:12px; height:12px; border-radius:50%; }}
  .title {{ margin-left:8px; font:500 13px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
             color:#8b949e; letter-spacing:.01em; }}
  pre {{ margin:0; font:14px/1.55 ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace;
         color:#e6edf3; white-space:pre-wrap; word-break:break-word; }}
  .prompt {{ color:#8b949e; }}
</style>
<div class=frame>
  <div class=bar>
    <span class=dot style="background:#ff5f57"></span>
    <span class=dot style="background:#febc2e"></span>
    <span class=dot style="background:#28c840"></span>
    <span class=title>{html.escape(scene.title)}</span>
  </div>
  <pre><span class=prompt>{command}</span>
{body}</pre>
</div>
"""


#: Rendered at this CSS width; the 2x surface then gives 2240 px, matching the
#: images already in docs/img/.
CANVAS_WIDTH = 1120


def capture_with_ego(page_path: Path, png_path: Path) -> None:
    """Screenshot a local HTML file at 2x with ego lite, sized to the content."""
    got = shutil.which("ego-browser")
    if not got:
        raise SystemExit(
            "ego-browser is not on PATH. It is the only browser this repo uses for "
            "screenshots; install it or run with --check (which needs no browser)."
        )
    script = f'''
const {{ writeFile }} = await import("node:fs/promises");
const task = await taskSpace("mutagraph terminal shots");
const page = task.page("p1");
// Emulation first, then navigate: measuring before the override reports the default
// viewport and the capture would be clipped to it.
await page.cdp("Emulation.setDeviceMetricsOverride",
  {{ width: {CANVAS_WIDTH}, height: 800, deviceScaleFactor: 2, mobile: false }});
await page.goto({json.dumps(page_path.as_uri())});
await page.waitForLoadState();
const m = await page.evaluate(() => ({{
  // `documentElement.scrollHeight` is clamped to the viewport height, so it reports
  // 800 for a 4-line shot and every image comes out the same size. The body's
  // scrollHeight is the real content height.
  sw: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
  sh: Math.max(document.body.scrollHeight, document.body.offsetHeight),
  dpr: window.devicePixelRatio,
}}));
// clip.scale stays 1: the device pixel ratio already doubles the raster, and a
// scale of 2 would multiply again (1560 px wide instead of 1120).
const shot = await page.cdp("Page.captureScreenshot", {{
  format: "png", captureBeyondViewport: true,
  clip: {{ x: 0, y: 0, width: m.sw, height: m.sh, scale: 1 }},
}});
await writeFile({json.dumps(str(png_path))}, Buffer.from(shot.data, "base64"));
console.log(JSON.stringify(m));
await task.finish({{ keep: [] }});
'''
    result = subprocess.run(
        [got, "nodejs"],
        input=script,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"ego-browser failed for {page_path.name}:\n{result.stdout}\n{result.stderr}"
        )
    if not png_path.is_file() or png_path.stat().st_size == 0:
        raise SystemExit(f"ego-browser produced no image for {page_path.name}")


def quantize_png(path: Path, colours: int = 128) -> None:
    """Palette-quantize so a tall terminal shot stays a reasonable size."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - optional
        return
    with Image.open(path) as im:
        im.convert("RGB").quantize(colors=colours, method=Image.MEDIANCUT,
                                   dither=Image.FLOYDSTEINBERG).save(path, optimize=True)


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------

def transcript(scene: Scene) -> str:
    """The committed transcript: the command block plus the output, plain text."""
    return scene.display_command() + "\n" + scene.output + "\n"


def gather(names: list[str]) -> dict[str, Scene]:
    """Run the named scenes in one clean copy and return them populated."""
    workdir = Path(tempfile.mkdtemp(prefix="mutagraph-shots-"))
    try:
        copy = make_clean_copy(workdir)
        prepare(copy)
        scenes: dict[str, Scene] = {}
        for name in names:
            scene = Scene(**{**SCENES[name].__dict__})
            scene.output = run_scene(scene, copy)
            scenes[name] = scene
        return scenes
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def cmd_check(names: list[str]) -> int:
    """Compare committed transcripts with a fresh run; no browser needed."""
    scenes = gather(names)
    failures: list[str] = []
    for name in names:
        path = OUT / f"{name}.txt"
        if not path.is_file():
            failures.append(f"{name}: no committed transcript at {path.relative_to(ROOT)}")
            continue
        committed = path.read_text(encoding="utf-8")
        fresh = transcript(scenes[name])
        if mask_volatile(committed) != mask_volatile(fresh):
            import difflib

            diff = "".join(
                difflib.unified_diff(
                    mask_volatile(committed).splitlines(keepends=True),
                    mask_volatile(fresh).splitlines(keepends=True),
                    fromfile=f"{name}.txt (committed)",
                    tofile=f"{name}.txt (fresh run)",
                )
            )
            failures.append(f"{name}: transcript is stale\n{diff}")
        if not (OUT / f"{name}.png").is_file():
            failures.append(f"{name}: no image at docs/img/{name}.png")
    if failures:
        print("\n".join(failures), file=sys.stderr)
        print(
            "\nre-run: python3 scripts/render_terminal_shots.py " + " ".join(names),
            file=sys.stderr,
        )
        return 1
    print(f"ok: {len(names)} transcript(s) match a fresh run")
    return 0


def cmd_render(names: list[str]) -> int:
    scenes = gather(names)
    OUT.mkdir(parents=True, exist_ok=True)
    pages = Path(tempfile.mkdtemp(prefix="mutagraph-pages-"))
    try:
        for name in names:
            scene = scenes[name]
            text = transcript(scene)
            (OUT / f"{name}.txt").write_text(text, encoding="utf-8")
            page = pages / f"{name}.html"
            page.write_text(build_html(scene), encoding="utf-8")
            png = OUT / f"{name}.png"
            capture_with_ego(page, png)
            quantize_png(png)
            print(f"rendered {png.relative_to(ROOT)} from {len(text.splitlines())} lines")
    finally:
        shutil.rmtree(pages, ignore_errors=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "scenes", nargs="*", choices=[*ORDER, []], metavar="scene",
        help=f"scenes to act on (default all): {', '.join(ORDER)}",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="compare committed transcripts with a fresh run instead of rendering",
    )
    args = parser.parse_args(argv)
    names = args.scenes or ORDER
    return cmd_check(names) if args.check else cmd_render(names)


if __name__ == "__main__":
    sys.exit(main())
