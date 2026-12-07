"""``mutagraph lint-checks``: the ``reads`` declaration must match the Cypher.

The guarded/unguarded split rests entirely on hand-written ``reads`` lists. A
check that touches ``R:OF`` without saying so makes a real blind spot invisible;
that is the single cheapest way to get a wrong answer out of this tool, so the
linter exists and the shipped suites must lint clean.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mutagraph.cli import main
from mutagraph.lint import lint_checks_file, lint_suite

REPO_ROOT = Path(__file__).resolve().parents[1]
SHIPPED = (
    REPO_ROOT / "eval/frozen/checks.json",
    REPO_ROOT / "examples/loto/checks.json",
    REPO_ROOT / "examples/agent_memory/checks.json",
)


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.name)
def test_the_shipped_suites_lint_clean(path):
    """A linter that cries wolf on the project's own files gets switched off."""
    assert path.is_file(), path
    issues = lint_checks_file(str(path))
    assert issues == [], "\n".join(issue.line() for issue in issues)


def test_dropping_a_relationship_type_is_reported_by_id():
    """The acceptance case from the review: G3 stops declaring R:OF."""
    document = json.loads((REPO_ROOT / "examples/loto/checks.json").read_text())
    for check in document["checks"]:
        if check["id"] == "G3-annual-inspection":
            check["reads"] = [r for r in check["reads"] if r != "R:OF"]

    issues = lint_suite(document["checks"], descriptive=set(document.get("descriptive") or ()))
    assert [(i.check_id, i.kind, i.footprint) for i in issues] == [
        ("G3-annual-inspection", "missing", "R:OF")
    ]


def test_a_missing_label_and_property_are_both_found():
    checks = [
        {
            "id": "C1",
            "cypher": "MATCH (p:Procedure) WHERE p.revised < date('2026-01-01') "
            "RETURN p.uid AS v",
            "reads": [],
        }
    ]
    kinds = {(i.kind, i.footprint) for i in lint_suite(checks)}
    assert ("missing", "L:Procedure") in kinds
    assert ("missing", "P:Procedure.revised") in kinds
    # The identity key is deliberately never reported: every rule names rows by it.
    assert not any(footprint.endswith(".uid") for _, footprint in kinds)


def test_inline_map_literal_properties_are_seen():
    checks = [
        {
            "id": "C2",
            "cypher": "MATCH (m:Machine {cordAndPlug: false}) RETURN m.uid AS v",
            "reads": ["L:Machine"],
        }
    ]
    assert [(i.kind, i.footprint) for i in lint_suite(checks)] == [
        ("missing", "P:Machine.cordAndPlug")
    ]


def test_relationship_alternation_inside_exists_is_seen():
    checks = [
        {
            "id": "C3",
            "cypher": "MATCH (x:Machine) WHERE EXISTS { (x)-[:COVERS|ON]-() } "
            "RETURN x.uid AS v",
            "reads": ["L:Machine"],
        }
    ]
    found = {i.footprint for i in lint_suite(checks) if i.kind == "missing"}
    assert {"R:COVERS", "R:ON"} <= found


def test_an_ambiguous_binding_is_not_guessed():
    """`(x:A:B)` cannot be attributed to one label, so say nothing about its props."""
    checks = [
        {
            "id": "C4",
            "cypher": "MATCH (x:Machine:Legacy) WHERE x.name = 'a' RETURN x.uid AS v",
            "reads": ["R:COVERS"],
        }
    ]
    reported = {i.footprint for i in lint_suite(checks)}
    assert not any(footprint.startswith("P:") for footprint in reported)


def test_a_store_key_the_store_lacks_is_reported(tmp_path):
    """A declared footprint the store has no such thing for can never fire."""
    store = REPO_ROOT / "examples/loto/plant.rl"
    if not store.is_file():
        pytest.skip("quickstart store not built")
    document = json.loads((REPO_ROOT / "examples/loto/checks.json").read_text())
    for check in document["checks"]:
        if check["id"] == "G3-annual-inspection":
            check["reads"].append("R:NOT_A_TYPE")
    custom = tmp_path / "c.json"
    custom.write_text(json.dumps(document))

    from mutagraph.store import open_read_only
    from mutagraph.synth import Graph

    from mutagraph.cli import _store_footprints

    with open_read_only(str(store)) as conn:
        keys = _store_footprints(Graph(conn))
    issues = lint_suite(document["checks"], store_keys=keys)
    unknown = [(i.kind, i.footprint) for i in issues if i.kind == "unknown-store-key"]
    assert ("unknown-store-key", "R:NOT_A_TYPE") in unknown


def test_cli_exit_codes(tmp_path, capsys):
    clean = str(REPO_ROOT / "examples/loto/checks.json")
    assert main(["lint-checks", clean]) == 0

    document = json.loads(Path(clean).read_text())
    for check in document["checks"]:
        if check["id"] == "G3-annual-inspection":
            check["reads"] = [r for r in check["reads"] if r != "R:OF"]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(document))
    assert main(["lint-checks", str(bad)]) == 4
    out = capsys.readouterr()
    assert "G3-annual-inspection" in out.out and "R:OF" in out.out

    # --json is one parseable document, and still reports the mismatch.
    assert main(["lint-checks", str(bad), "--json"]) == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["issues"][0]["footprint"] == "R:OF"

    assert main(["lint-checks", str(tmp_path / "nope.json")]) == 3
