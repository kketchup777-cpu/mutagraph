"""Check loading, result normalisation, and the §5.4 classification rule."""

from __future__ import annotations

import datetime as _dt
import json

import pytest

from mutagraph.classify import (
    CLASSES,
    EQUIVALENT_FALSE_ALARM,
    EQUIVALENT_OK,
    KILLED,
    SURVIVED_GUARDED,
    SURVIVED_UNGUARDED,
    CheckError,
    classify,
    is_equivalent_spec,
    load_checks,
    normalise_rows,
    normalise_value,
    run_check,
    run_suite,
)


# ---------------------------------------------------------------------------
# requirement 4: the five classes
# ---------------------------------------------------------------------------


def test_killed_requires_a_kill_and_a_semantic_mutant():
    assert (
        classify(
            equivalent=False, killed_by=["G1"], touches=["R:COVERS"], reads=["R:COVERS"]
        )
        == KILLED
    )
    # A kill wins over coverage: it does not matter whether anybody read it.
    assert (
        classify(
            equivalent=False, killed_by=["G1"], touches=["R:GHOST"], reads=["L:Machine"]
        )
        == KILLED
    )


def test_survived_guarded_needs_a_non_empty_footprint_intersection():
    assert (
        classify(
            equivalent=False,
            killed_by=[],
            touches=["R:COVERS"],
            reads=["R:LINKS", "R:COVERS"],
        )
        == SURVIVED_GUARDED
    )
    # One surviving footprint key that is read is enough, even when the others
    # are blind.
    assert (
        classify(
            equivalent=False,
            killed_by=[],
            touches=["L:Procedure", "R:COVERS"],
            reads=["R:COVERS"],
        )
        == SURVIVED_GUARDED
    )


def test_survived_unguarded_needs_a_truly_empty_intersection():
    assert (
        classify(
            equivalent=False, killed_by=[], touches=["R:TRAINED_ON"], reads=["R:COVERS"]
        )
        == SURVIVED_UNGUARDED
    )
    # No checks at all also means blind, not guarded.
    assert (
        classify(equivalent=False, killed_by=[], touches=["R:X"], reads=[])
        == SURVIVED_UNGUARDED
    )


def test_partial_key_overlap_is_not_an_intersection():
    """`P:Machine.name` and `P:Machine.cordAndPlug` are different footprints."""
    assert (
        classify(
            equivalent=False,
            killed_by=[],
            touches=["P:Machine.name"],
            reads=["P:Machine.cordAndPlug", "L:Machine"],
        )
        == SURVIVED_UNGUARDED
    )


def test_equivalent_ok_needs_equivalence_without_a_kill():
    assert (
        classify(
            equivalent=True,
            killed_by=[],
            touches=["L:Annotation"],
            reads=["L:Annotation"],
        )
        == EQUIVALENT_OK
    )


def test_equivalent_false_alarm_needs_both_equivalence_and_a_kill():
    assert (
        classify(
            equivalent=True,
            killed_by=["N2"],
            touches=["L:Annotation"],
            reads=["L:Annotation"],
        )
        == EQUIVALENT_FALSE_ALARM
    )
    # Equivalence alone is not enough…
    assert (
        classify(
            equivalent=True,
            killed_by=[],
            touches=["L:Annotation"],
            reads=["L:Annotation"],
        )
        == EQUIVALENT_OK
    )
    # …and a kill alone is just a kill.
    assert (
        classify(
            equivalent=False,
            killed_by=["N2"],
            touches=["L:Annotation"],
            reads=["L:Annotation"],
        )
        == KILLED
    )


def test_killed_by_is_deduplicated_and_does_not_leak_into_the_class():
    assert classify(equivalent=False, killed_by=["G1", "G1", "G2"], touches=[], reads=[]) == KILLED


def test_classify_only_ever_returns_a_published_class():
    seen = set()
    for equivalent in (False, True):
        for killed_by in ([], ["c"]):
            for touches in ([], ["R:A"], ["R:A", "R:B"]):
                for reads in ([], ["R:A"], ["R:B"]):
                    cls = classify(
                        equivalent=equivalent,
                        killed_by=killed_by,
                        touches=touches,
                        reads=reads,
                    )
                    assert cls in CLASSES
                    seen.add(cls)
    assert seen == set(CLASSES), "the rule must be able to reach every class"


def test_equivalence_is_an_operator_property():
    assert is_equivalent_spec({"op": "EQ_ADD_NODE"})
    assert is_equivalent_spec({"op": "EQ_SET_COSMETIC"})
    assert not is_equivalent_spec({"op": "DEL_REL"})
    # An explicit flag is honoured too, so a caller can mark a spec equivalent.
    assert is_equivalent_spec({"op": "DEL_REL", "equivalent": True})


# ---------------------------------------------------------------------------
# requirement 8: normalisation
# ---------------------------------------------------------------------------


def test_normalise_value_booleans_dates_and_null():
    assert normalise_value(True) == "true"
    assert normalise_value(False) == "false"
    assert normalise_value(_dt.date(2026, 1, 5)) == "2026-01-05"
    assert normalise_value(_dt.datetime(2026, 1, 5, 13, 4, 5)) == "2026-01-05T13:04:05"
    assert normalise_value(None) == "null"
    assert normalise_value(7) == "7"
    assert normalise_value("P1") == "P1"
    # A bool must not be rendered as Python's `True`.
    assert normalise_value(True) != str(True)


def test_normalise_rows_sorts_and_accepts_single_column_dicts():
    rows = [{"v": True}, {"v": "b"}, {"v": False}, {"v": _dt.date(2026, 2, 3)}]
    assert normalise_rows(rows) == ["2026-02-03", "b", "false", "true"]
    # Sorting is lexical over the normalised strings, so it is stable in any
    # process and independent of the order the engine returned rows in.
    assert normalise_rows([{"v": "10"}, {"v": "9"}]) == ["10", "9"]


def test_normalise_rows_rejects_a_result_without_a_v_column():
    with pytest.raises(CheckError) as excinfo:
        normalise_rows([{"n": 1}])
    assert "column named `v`" in str(excinfo.value)


# ---------------------------------------------------------------------------
# loading and running
# ---------------------------------------------------------------------------


def test_load_checks_reads_params_and_sorts_footprints(checks_path):
    suite = load_checks(checks_path)
    assert len(suite) == 6
    assert suite.params == {"asOf": "2026-12-01"}
    assert suite.ids[:2] == ["G1-coverage", "G2-inspection"]
    by_id = {c.id: c for c in suite}
    # `reads` is de-duplicated and sorted, so the ledger's READ edges are stable.
    assert by_id["G1-coverage"].reads == tuple(sorted(by_id["G1-coverage"].reads))
    assert len(by_id["G3-isolation"].reads) == 8
    assert by_id["N2-annotation-count"].suite == "naive"
    assert by_id["G2-inspection"].clause == "CL-c6i"
    # The union is the `reads` argument `classify` sees for a whole suite.
    assert "RP:TRAINED_ON.date" in suite.reads_union()
    assert "L:Annotation" in suite.reads_union()


def test_load_checks_rejects_duplicate_ids(tmp_path):
    raw = {
        "checks": [
            {"id": "dup", "cypher": "MATCH (n) RETURN n.uid AS v"},
            {"id": "dup", "cypher": "MATCH (n) RETURN n.uid AS v"},
        ]
    }
    path = tmp_path / "dup.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CheckError, match="duplicate check id"):
        load_checks(str(path))


def test_load_checks_rejects_a_bad_reads_field(tmp_path):
    raw = {"checks": [{"id": "x", "cypher": "RETURN 1 AS v", "reads": "R:COVERS"}]}
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CheckError, match="reads must be an array"):
        load_checks(str(path))


def test_run_check_normalises_the_clean_plant(store_path, tmp_path):
    from mutagraph.store import open_read_only

    path = tmp_path / "one.json"
    path.write_text(
        json.dumps(
            {
                "params": {"asOf": "2026-12-01"},
                "checks": [
                    {
                        "id": "I1-date",
                        "cypher": "MATCH (i:Inspection) RETURN i.date AS v",
                        "reads": ["L:Inspection", "P:Inspection.date"],
                    },
                    {
                        "id": "machines",
                        "cypher": "MATCH (m:Machine) RETURN m.uid AS v",
                        "reads": ["L:Machine"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    suite = load_checks(str(path))
    with open_read_only(store_path) as conn:
        results = run_suite(conn, suite)
        single = run_check(conn, suite.checks[0], suite.params)
    assert results["I1-date"] == ["2026-11-01"]
    assert results["machines"] == ["M1", "M2"]
    assert single == ["2026-11-01"]


def test_run_suite_reports_a_broken_check_with_its_id(store_path, tmp_path):
    from mutagraph.store import open_read_only

    path = tmp_path / "broken.json"
    path.write_text(
        json.dumps(
            {
                "checks": [
                    {"id": "ok", "cypher": "RETURN 1 AS v"},
                    {"id": "boom", "cypher": "MATCH (n RETURN n AS v"},
                ]
            }
        ),
        encoding="utf-8",
    )
    suite = load_checks(str(path))
    with open_read_only(store_path) as conn:
        with pytest.raises(CheckError, match="boom"):
            run_suite(conn, suite)
