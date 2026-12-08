"""The legitimate-change control: valid growth must be distinguishable from alarms.

The equivalent controls in the mutant deck prove a rule is not fooled by noise. They
say nothing about the failure that actually bites an adopter: a mined rule that
encodes today's counts, and fires the first time a real record is added. These tests
pin the control's own honesty rules, because a false-alarm measurement that lies is
worse than none.
"""

from __future__ import annotations

import json

import pytest

from mutagraph.growth import (
    SNAPSHOT_FAMILIES,
    growth_edits,
    run_growth_control,
)

# The unit fixtures use a small synthetic suite whose rule ids do not match the real
# domains, and the growth scenarios are written against the real ones. These tests
# therefore use the shipped quickstart suite: it is the suite the scenarios describe,
# and it is the one the docs quote.
ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
LOTO_CHECKS = ROOT / "examples" / "loto" / "checks.json"


@pytest.fixture(scope="module")
def loto_store(tmp_path_factory):
    from mutagraph.store import build_store

    out = tmp_path_factory.mktemp("growth") / "plant.rl"
    build_store(str(out), (ROOT / "examples" / "loto" / "plant.cypher").read_text())
    return str(out)


@pytest.fixture(scope="module")
def loto_augmented(loto_store, tmp_path_factory):
    """The shipped suite plus mined proposals, built once."""
    from mutagraph.runner import execute_campaign
    from mutagraph.synth import synthesize_proposals

    from mutagraph import store as store_mod
    from mutagraph.generate import generate_specs
    from mutagraph.ops import graph_index

    tmp = tmp_path_factory.mktemp("growth-aug")
    with store_mod.open_read_only(loto_store) as conn:
        index = graph_index(conn)
    campaign = execute_campaign(
        store_path=loto_store,
        checks_path=str(LOTO_CHECKS),
        specs=generate_specs(index, seed=7, n=60),
        run_id="growth-fixture",
    )
    from mutagraph.ledger import write_ledger

    ledger = tmp / "ledger"
    write_ledger(ledger, campaign)
    augmented, _ = synthesize_proposals(
        loto_store, json.loads(LOTO_CHECKS.read_text()), ledger=ledger
    )
    out = tmp / "augmented.json"
    out.write_text(json.dumps(augmented), encoding="utf-8")
    return str(out)


def test_growth_edits_exist_for_the_documented_domains_only():
    assert growth_edits("loto")
    assert growth_edits("agent_memory")
    # An unknown domain must be an empty list, not an exception: --verify calls this
    # on whatever store the user pointed at.
    assert growth_edits("something-else") == []


def test_growth_control_counts_only_new_rows_and_never_blames_the_original_suite(
    loto_store, loto_augmented
):
    """The two properties that make the number meaningful.

    * ``checks`` is the augmented suite size, so "5/52" is interpretable.
    * A check that already reported rows on the clean graph is not charged for its
      pre-existing rows -- only rows the growth added count.
    """
    result = run_growth_control(loto_store, loto_augmented, "loto")

    assert result["valid"] is True
    assert result["checks"] > len(json.loads(LOTO_CHECKS.read_text())["checks"])
    assert result["scenarios"] == len(growth_edits("loto"))
    assert 0 <= result["false_alarms"] <= result["checks"]

    # Every reported offender must be a *mined* check (S- …); an original rule firing
    # on valid growth would mean the scenario is bad data, which run_growth_control
    # raises on rather than reporting.
    for row in result["fired"]:
        assert row["check"].startswith("S-"), row
        assert row["scenario"]


def test_snapshot_families_are_named_not_hidden(loto_store, loto_augmented):
    """If a family of mined rules fires, the result must say which family.

    The whole point of the control is to answer "will this page me on a good day?".
    A count with no attribution cannot be acted on.
    """
    result = run_growth_control(loto_store, loto_augmented, "loto")
    for family in result["snapshot_families"]:
        assert family in SNAPSHOT_FAMILIES, (
            f"{family} fired but is not declared a snapshot family; either it is a "
            "new family that must be labelled, or the attribution is wrong"
        )
    if result["false_alarms"]:
        assert result["snapshot_families"], (
            "checks fired but no family was attributed, so the number cannot be acted on"
        )


def test_a_valid_edit_that_breaks_an_original_rule_is_an_error_not_a_false_alarm(
    loto_store, loto_augmented, monkeypatch
):
    """Guard the guard: bad 'valid' data must fail loudly, not inflate the number."""
    import mutagraph.growth as growth_module

    # A scenario that deletes everything is not growth; it must be rejected.
    monkeypatch.setattr(
        growth_module,
        "growth_edits",
        lambda domain: [
            (
                "a new machine with no procedure covering it",
                "CREATE (:Machine {uid: 'BREAK-M1', name: 'orphan', cordAndPlug: false})",
            )
        ],
    )
    with pytest.raises(RuntimeError, match="not valid growth"):
        run_growth_control(loto_store, loto_augmented, "loto")


def test_growth_control_is_reported_by_verify(loto_store, loto_augmented):
    """`suggest --verify` must carry the control, or the docs cannot cite it."""
    from mutagraph import store as store_mod
    from mutagraph.generate import generate_specs
    from mutagraph.ops import graph_index
    from mutagraph.suggest import verify_lift

    document = json.loads(open(loto_augmented, encoding="utf-8").read())
    with store_mod.open_read_only(loto_store) as conn:
        index = graph_index(conn)
    specs = generate_specs(index, seed=7, n=10)
    result = verify_lift(loto_store, str(LOTO_CHECKS), document, specs)
    growth = result["growth"]
    assert {"false_alarms", "checks", "scenarios"} <= set(growth)
    assert growth["scenarios"] > 0
    # The number reported must be internally consistent with the offenders it lists.
    assert growth["false_alarms"] == len(growth["fired"])
