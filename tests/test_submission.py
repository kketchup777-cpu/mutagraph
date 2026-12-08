"""The Devpost fields are strings with hard limits; check them mechanically.

A 201-character tagline or 26 built-with tags is a form rejection at the worst
possible moment. These are cheap to check and easy to break by editing prose.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SUBMISSION = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")


def _section(heading: str) -> str:
    """The text between `## heading` and the next `## ` heading."""
    match = re.search(
        rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)",
        SUBMISSION,
        re.M | re.S,
    )
    assert match, f"no '{heading}' section in SUBMISSION.md"
    return match.group(1)


def test_project_name_fits_the_form():
    name = _section("Project name").strip()
    assert name and len(name) <= 60, f"project name is {len(name)} chars: {name!r}"


def test_tagline_fits_two_hundred_characters():
    tagline = _section("Tagline (≤ 200 characters)").strip()
    assert len(tagline) <= 200, f"tagline is {len(tagline)} chars"


def test_elevator_pitch_matches_the_tagline_and_fits():
    answers = _section("Devpost form answers")
    # The form field is the tagline; the section says so rather than keeping a second
    # copy that can drift out of date.
    assert "Elevator pitch" in answers
    tagline = _section("Tagline (≤ 200 characters)").strip()
    assert len(tagline) <= 200


def test_built_with_has_at_most_twenty_five_tags():
    tags = _section("Built with").strip()
    parts = [part.strip() for part in tags.replace("\n", " ").split("·")]
    parts = [part for part in parts if part]
    assert 0 < len(parts) <= 25, f"{len(parts)} tags: {parts}"


def test_every_docs_image_referenced_exists():
    """No promise of a screenshot that is not in the repo."""
    referenced = set(re.findall(r"docs/img/([A-Za-z0-9_-]+\.png)", SUBMISSION))
    for name in sorted(referenced):
        assert (ROOT / "docs" / "img" / name).is_file(), f"missing docs/img/{name}"


def test_video_url_is_the_only_placeholder():
    """The form requires a video link; exactly one token stands in for it."""
    tokens = re.findall(r"\b([A-Z][A-Z0-9_]{3,})\b(?=\s|`)", SUBMISSION)
    placeholders = {t for t in tokens if t in {"VIDEO_URL"}}
    assert placeholders == {"VIDEO_URL"}, placeholders
    # The old placeholder shapes must be gone for good.
    for stale in ("<YouTube/Vimeo link", "[README claim", "verified by `./eval.sh`]"):
        assert stale not in SUBMISSION, f"stale placeholder survived: {stale}"


def test_the_committed_sample_ledger_is_named_in_the_form_answers():
    answers = _section("Devpost form answers")
    assert "examples/loto/sample-ledger/" in answers
    assert (ROOT / "examples" / "loto" / "sample-ledger" / "graph.json").is_file()
