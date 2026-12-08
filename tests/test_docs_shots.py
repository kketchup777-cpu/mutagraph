"""The terminal screenshots must show what the commands print today.

The images in ``docs/img/`` are rendered from committed transcripts
(``docs/img/<scene>.txt``) by ``scripts/render_terminal_shots.py``. This test re-runs
each scene and compares the text, ignoring numbers that legitimately differ by machine
(timings, medians). It does not need a browser: only the *text* is checked here, and the
PNG is checked for existence.

The failure it exists to prevent is the one that actually happened: F4/F5 changed
`--verify` to say "blind spots 12 → 9: …" plus a legitimate-change line, and the
committed screenshot kept saying "23 → 20" with no such line for a whole review cycle.
"""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from render_terminal_shots import (  # noqa: E402
    ORDER,
    OUT,
    gather,
    mask_volatile,
    transcript,
)


#: The `eval` scene runs `./eval.sh`, which runs `pytest tests`, which would run this
#: test again: unbounded recursion. Its transcript is therefore compared only against
#: what it must assert structurally (a passing SCORE line), never by re-running it.
RERUNNABLE = [scene for scene in ORDER if scene != "eval"]


@pytest.fixture(scope="module")
def fresh_transcripts():
    """Run the re-runnable scenes once in a clean copy; skip if the toolchain is gone."""
    import shutil

    if shutil.which("relate") is None:
        pytest.skip("the relate CLI is not on PATH")
    return gather(RERUNNABLE)


@pytest.mark.parametrize("scene", RERUNNABLE)
def test_the_committed_transcript_matches_a_fresh_run(scene, fresh_transcripts):
    path = OUT / f"{scene}.txt"
    assert path.is_file(), (
        f"docs/img/{scene}.txt is missing; run "
        f"`python3 scripts/render_terminal_shots.py {scene}`"
    )
    committed = path.read_text(encoding="utf-8")
    fresh = transcript(fresh_transcripts[scene])
    assert mask_volatile(committed) == mask_volatile(fresh), (
        f"docs/img/{scene}.txt is stale; re-render it with "
        f"`python3 scripts/render_terminal_shots.py {scene}`"
    )


@pytest.mark.parametrize("scene", ORDER)
def test_every_scene_has_an_image_and_a_transcript(scene):
    assert (OUT / f"{scene}.png").is_file(), f"missing docs/img/{scene}.png"
    assert (OUT / f"{scene}.txt").is_file(), f"missing docs/img/{scene}.txt"


@pytest.mark.parametrize("scene", ORDER)
def test_a_continuation_line_never_repeats_the_prompt(scene):
    """One prompt per command; a `$ ` on an indented line is the old renderer's bug."""
    lines = (OUT / f"{scene}.txt").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("$ "), lines[0]
    for line in lines[1:]:
        if line.startswith("    "):
            assert not line.lstrip().startswith("$ "), (
                f"{scene}: continuation line repeats the prompt: {line!r}"
            )


@pytest.mark.parametrize("scene", ORDER)
def test_no_blank_line_between_the_command_and_its_output(scene):
    text = (OUT / f"{scene}.txt").read_text(encoding="utf-8")
    first, second = text.splitlines()[:2]
    assert first.startswith("$ ")
    assert second.strip(), f"{scene}: blank line right after the command"


def test_the_suggest_shot_reports_the_current_blind_spot_split():
    """Spot-check the exact strings F4/F5 changed, so a stale image cannot slip back.

    The generic comparison above already covers this; this names the claim, so a
    failure says what the screenshot is supposed to show.
    """
    text = (OUT / "suggest-verify.txt").read_text(encoding="utf-8")
    assert re.search(r"blind spots \d+ → \d+: caught \d+", text), text
    assert "legitimate-change false alarms" in text, text
    # The retired wording must be gone for good.
    assert "blind spots 23 → 20" not in text


def test_the_eval_shot_ends_in_a_passing_score():
    text = (OUT / "eval.txt").read_text(encoding="utf-8")
    assert "SCORE 100.0" in text, text
    assert re.search(r"tests\s+5\.00/5\s+exit=0", text), text
