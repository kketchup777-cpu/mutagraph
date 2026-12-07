"""The eight mutation operators (docs/spec.md §5.3).

Two things are asserted for every operator: the *footprint* it reports is
exactly what the store really changed, and a rollback puts the clone back to the
byte it started from. A third group of tests looks at the mutation while it is
applied, because "touches are right" is worthless if the operator silently did
nothing.
"""

from __future__ import annotations

import datetime as _dt

import pytest

from conftest import spec_for
from mutagraph.ops import (
    OPS,
    SpecError,
    apply_mutation,
    footprint_of,
    primary_label,
    validate_spec,
)
from mutagraph.store import canonical_dump, store_hash

#: Hand-computed footprints, independent of the implementation, so a drift in
#: either ``footprint_of`` or an operator shows up as a mismatch.
EXPECTED_TOUCHES = {
    "DEL_REL": ["R:COVERS"],
    "REDIRECT_REL": ["R:COVERS"],
    "SET_PROP": ["P:Inspection.date"],
    "SET_REL_PROP": ["RP:TRAINED_ON.date"],
    "ADD_REL": ["R:TRAINED_ON"],
    "DEL_NODE": ["L:IsolationDevice", "R:ISOLATED_BY", "R:ISOLATES"],
    "EQ_ADD_NODE": ["L:Annotation"],
    "EQ_SET_COSMETIC": ["P:Machine._note"],
}


def rel_row(conn, rid: str):
    rows = conn.execute(
        "MATCH (a)-[r {rid: $rid}]->(b) "
        "RETURN type(r) AS type, properties(r) AS props, a.uid AS start, b.uid AS end",
        {"rid": rid},
    ).fetchall()
    assert len(rows) <= 1, f"rid {rid} is not unique"
    return rows[0] if rows else None


def node_row(conn, uid: str):
    return conn.execute(
        "MATCH (n {uid: $uid}) RETURN labels(n) AS labels, properties(n) AS props",
        {"uid": uid},
    ).fetchone()


def count(conn, cypher: str) -> int:
    return int(conn.execute(cypher).single()["n"])


# ---------------------------------------------------------------------------
# requirement 1(a)/(b): every operator reports the right footprint and rolls back
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", sorted(OPS))
def test_each_operator_touches_its_footprint_and_rolls_back(op, work, mutate):
    spec = spec_for(op)
    expected = EXPECTED_TOUCHES[op]
    assert footprint_of(work.index, spec) == expected
    before_dump = canonical_dump(work.conn)

    with mutate(work.conn, spec) as touches:
        assert touches == expected, f"{op} reported {touches}, expected {expected}"
        # The mutation must actually be visible inside the transaction.
        assert canonical_dump(work.conn) != before_dump

    assert canonical_dump(work.conn) == before_dump, f"{op} did not roll back cleanly"
    assert store_hash(work.conn) == work.hash


@pytest.mark.parametrize("op", sorted(OPS))
def test_footprint_keys_use_the_pinned_vocabulary(op):
    touches = EXPECTED_TOUCHES[op]
    prefixes = ("L:", "R:", "P:", "RP:")
    for key in touches:
        assert key.startswith(prefixes), key
        assert key.count(":") == 1, key
        # Only the property keys carry a dotted property name.
        assert ("." in key) == key.startswith(("P:", "RP:")), key
    # Sorted, unique: the ledger writes one TOUCHES edge per key (§5.5).
    assert touches == sorted(set(touches))


def test_the_expected_touch_table_covers_the_operator_surface():
    assert sorted(EXPECTED_TOUCHES) == sorted(OPS)


# ---------------------------------------------------------------------------
# requirement 1(c): observable graph changes while the mutation is applied
# ---------------------------------------------------------------------------


def test_del_rel_removes_exactly_one_relationship(work, mutate):
    spec = {"id": "t-del", "op": "DEL_REL", "rid": "c2"}
    assert count(work.conn, "MATCH ()-[r:COVERS]->() RETURN count(r) AS n") == 2

    with mutate(work.conn, spec) as touches:
        assert touches == ["R:COVERS"]
        assert rel_row(work.conn, "c2") is None
        # The sibling edge of the same type is untouched.
        assert rel_row(work.conn, "c1") == {
            "type": "COVERS",
            "props": {"rid": "c1"},
            "start": "P1",
            "end": "M1",
        }
        assert count(work.conn, "MATCH ()-[r:COVERS]->() RETURN count(r) AS n") == 1

    assert rel_row(work.conn, "c2") is not None


def test_set_prop_writes_a_typed_value_not_a_string(work, mutate):
    spec = {
        "id": "t-set",
        "op": "SET_PROP",
        "uid": "I1",
        "key": "date",
        "vtype": "date",
        "value": "2024-03-04",
    }
    with mutate(work.conn, spec) as touches:
        assert touches == ["P:Inspection.date"]
        row = node_row(work.conn, "I1")
        assert row["props"]["date"] == _dt.date(2024, 3, 4)
        assert isinstance(row["props"]["date"], _dt.date)
        # Sibling properties of the same node are left alone.
        assert row["props"]["passed"] is True
        assert row["labels"] == ["Inspection"]

    assert node_row(work.conn, "I1")["props"]["date"] == _dt.date(2026, 11, 1)


def test_set_prop_bool_and_plain_values(work, mutate):
    with mutate(
        work.conn,
        {
            "id": "t-bool",
            "op": "SET_PROP",
            "uid": "M1",
            "key": "cordAndPlug",
            "vtype": "bool",
            "value": True,
        },
    ) as touches:
        assert touches == ["P:Machine.cordAndPlug"]
        assert node_row(work.conn, "M1")["props"]["cordAndPlug"] is True

    with mutate(
        work.conn,
        {
            "id": "t-plain",
            "op": "SET_PROP",
            "uid": "M2",
            "key": "name",
            "vtype": "plain",
            "value": "drifted",
        },
    ) as touches:
        assert touches == ["P:Machine.name"]
        assert node_row(work.conn, "M2")["props"]["name"] == "drifted"


def test_set_rel_prop_changes_only_the_named_key(work, mutate):
    spec = {
        "id": "t-rp",
        "op": "SET_REL_PROP",
        "rid": "tr1",
        "key": "date",
        "vtype": "date",
        "value": "2020-01-02",
    }
    with mutate(work.conn, spec) as touches:
        assert touches == ["RP:TRAINED_ON.date"]
        row = rel_row(work.conn, "tr1")
        assert row["type"] == "TRAINED_ON"
        assert row["props"]["date"] == _dt.date(2020, 1, 2)
        assert row["props"]["rid"] == "tr1"
        assert (row["start"], row["end"]) == ("E1", "P1")

    assert rel_row(work.conn, "tr1")["props"]["date"] == _dt.date(2026, 5, 1)


def test_del_node_touches_every_label_and_incident_rel_type(work, mutate):
    spec = {"id": "t-delnode", "op": "DEL_NODE", "uid": "ID1"}
    expected = ["L:IsolationDevice", "R:ISOLATED_BY", "R:ISOLATES"]

    with mutate(work.conn, spec) as touches:
        assert touches == expected
        assert node_row(work.conn, "ID1") is None
        # DETACH DELETE took both incident edges with it, one of each type.
        assert count(work.conn, "MATCH ()-[r:ISOLATES]->() RETURN count(r) AS n") == 0
        assert count(work.conn, "MATCH ()-[r:ISOLATED_BY]->() RETURN count(r) AS n") == 0
        # Unrelated nodes and edges survive.
        assert node_row(work.conn, "ID2") is not None
        assert rel_row(work.conn, "c1") is not None

    assert node_row(work.conn, "ID1") is not None
    assert count(work.conn, "MATCH ()-[r]->() RETURN count(r) AS n") == 9


def test_del_node_reports_rel_types_it_no_longer_has(work, mutate):
    """Touches are computed *before* the delete, so both edges are reported."""
    spec = {"id": "t-delnode2", "op": "DEL_NODE", "uid": "E1"}
    with mutate(work.conn, spec) as touches:
        assert touches == ["L:Employee", "R:INSPECTED", "R:TRAINED_ON"]
        assert node_row(work.conn, "E1") is None
        assert count(work.conn, "MATCH ()-[r]->() RETURN count(r) AS n") == 7

    assert node_row(work.conn, "E1") is not None


def test_add_rel_creates_edge_with_props_and_rid(work, mutate):
    spec = {
        "id": "t-add",
        "op": "ADD_REL",
        "type": "TRAINED_ON",
        "from_uid": "E1",
        "to_uid": "P2",
        "rid": "x-t-add",
        "props": {"date": "2026-02-02"},
        "prop_types": {"date": "date"},
    }
    before = count(work.conn, "MATCH ()-[r:TRAINED_ON]->() RETURN count(r) AS n")

    with mutate(work.conn, spec) as touches:
        assert touches == ["R:TRAINED_ON"]
        assert count(work.conn, "MATCH ()-[r:TRAINED_ON]->() RETURN count(r) AS n") == before + 1
        row = rel_row(work.conn, "x-t-add")
        assert row["type"] == "TRAINED_ON"
        assert (row["start"], row["end"]) == ("E1", "P2")
        assert row["props"] == {"rid": "x-t-add", "date": _dt.date(2026, 2, 2)}

    assert rel_row(work.conn, "x-t-add") is None


def test_eq_add_node_creates_an_unread_annotation(work, mutate):
    spec = {
        "id": "t-eq",
        "op": "EQ_ADD_NODE",
        "uid": "EQ-t-eq",
        "label": "Annotation",
        "text": "reviewer note",
    }
    before = count(work.conn, "MATCH (n) RETURN count(n) AS n")

    with mutate(work.conn, spec) as touches:
        assert touches == ["L:Annotation"]
        assert count(work.conn, "MATCH (n) RETURN count(n) AS n") == before + 1
        row = node_row(work.conn, "EQ-t-eq")
        assert row["labels"] == ["Annotation"]
        assert row["props"] == {"uid": "EQ-t-eq", "text": "reviewer note"}
        # No relationship was invented alongside it.
        assert count(work.conn, "MATCH ()-[r]->() RETURN count(r) AS n") == 9

    assert node_row(work.conn, "EQ-t-eq") is None


def test_eq_set_cosmetic_writes_only_its_own_key(work, mutate):
    spec = {
        "id": "t-eqcos",
        "op": "EQ_SET_COSMETIC",
        "uid": "M1",
        "key": "_note",
        "value": "cosmetic-9",
    }
    with mutate(work.conn, spec) as touches:
        assert touches == ["P:Machine._note"]
        props = node_row(work.conn, "M1")["props"]
        assert props["_note"] == "cosmetic-9"
        assert props["name"] == "200t press"
        assert props["cordAndPlug"] is False

    assert "_note" not in node_row(work.conn, "M1")["props"]


# ---------------------------------------------------------------------------
# requirement 2: REDIRECT_REL moves one side, keeps type and props
# ---------------------------------------------------------------------------


def test_redirect_rel_moves_only_the_named_side(work, mutate):
    rid = "tr1"  # E1 -[TRAINED_ON {date}]-> P1
    spec = {
        "id": "t-redir-end",
        "op": "REDIRECT_REL",
        "rid": rid,
        "side": "end",
        "to_uid": "P2",
    }
    before = rel_row(work.conn, rid)

    with mutate(work.conn, spec) as touches:
        assert touches == ["R:TRAINED_ON"]
        after = rel_row(work.conn, rid)
        assert (after["start"], after["end"]) == ("E1", "P2")
        assert after["start"] == before["start"], "the start side moved"
        assert after["type"] == before["type"] == "TRAINED_ON"
        # Props (including the relationship's own rid) survive the recreate.
        assert after["props"] == before["props"]
        assert after["props"]["date"] == _dt.date(2026, 5, 1)
        # It really is one edge of that type, not two.
        assert count(work.conn, "MATCH ()-[r:TRAINED_ON]->() RETURN count(r) AS n") == 1
        # The old target kept its other incident edges.
        assert rel_row(work.conn, "of1")["end"] == "P1"

    restored = rel_row(work.conn, rid)
    assert (restored["start"], restored["end"]) == ("E1", "P1")
    assert restored["props"] == before["props"]


def test_redirect_rel_start_side_on_a_two_target_edge(work, mutate):
    """``HAS_SOURCE`` has two edges, so moving one start is observable."""
    spec = {
        "id": "t-redir-start",
        "op": "REDIRECT_REL",
        "rid": "h2",
        "side": "start",
        "to_uid": "M1",
    }
    before = rel_row(work.conn, "h2")
    with mutate(work.conn, spec) as touches:
        assert touches == ["R:HAS_SOURCE"]
        after = rel_row(work.conn, "h2")
        assert (after["start"], after["end"]) == ("M1", "ES2")
        assert after["end"] == before["end"], "the end side moved"
        assert after["type"] == "HAS_SOURCE"
        assert after["props"] == before["props"]
        # The untouched edge still points where it did.
        assert (rel_row(work.conn, "h1")["start"], rel_row(work.conn, "h1")["end"]) == (
            "M1",
            "ES1",
        )

    assert (rel_row(work.conn, "h2")["start"], rel_row(work.conn, "h2")["end"]) == (
        "M2",
        "ES2",
    )


def test_redirect_rel_rejects_a_target_with_a_different_primary_label(work):
    spec = {
        "id": "t-bad-redir",
        "op": "REDIRECT_REL",
        "rid": "tr1",
        "side": "end",
        "to_uid": "M2",
    }
    work.conn.autocommit = False
    try:
        with pytest.raises(SpecError) as excinfo:
            apply_mutation(work.conn, spec)
        message = str(excinfo.value)
        assert "Machine" in message and "Procedure" in message
        assert "tr1" in message
    finally:
        work.conn.rollback()
        work.conn.autocommit = True
    # A rejected spec must not have deleted anything.
    assert rel_row(work.conn, "tr1") is not None
    assert store_hash(work.conn) == work.hash


def test_redirect_rel_rejects_an_unknown_endpoint_or_relationship(work):
    work.conn.autocommit = False
    try:
        with pytest.raises(SpecError, match="no relationship with rid"):
            apply_mutation(
                work.conn,
                {
                    "id": "t-x",
                    "op": "REDIRECT_REL",
                    "rid": "nope",
                    "side": "end",
                    "to_uid": "P2",
                },
            )
    finally:
        work.conn.rollback()
        work.conn.autocommit = True

    work.conn.autocommit = False
    try:
        with pytest.raises(SpecError, match="no node with uid"):
            apply_mutation(
                work.conn,
                {
                    "id": "t-y",
                    "op": "REDIRECT_REL",
                    "rid": "tr1",
                    "side": "end",
                    "to_uid": "ghost",
                },
            )
    finally:
        work.conn.rollback()
        work.conn.autocommit = True

    assert store_hash(work.conn) == work.hash


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec, needle",
    [
        ({"op": "DEL_REL", "rid": "c1"}, "id"),
        ({"id": "a", "op": "NOPE"}, "unknown op"),
        ({"id": "b", "op": "DEL_REL"}, "rid"),
        (
            {"id": "c", "op": "REDIRECT_REL", "rid": "tr1", "side": "middle", "to_uid": "P2"},
            "side",
        ),
        (
            {
                "id": "d",
                "op": "SET_PROP",
                "uid": "M1",
                "key": "k",
                "vtype": "date",
                "value": "not-a-date",
            },
            "ISO",
        ),
        (
            {
                "id": "e",
                "op": "SET_PROP",
                "uid": "M1",
                "key": "k",
                "vtype": "timestamp",
                "value": "2026-01-01",
            },
            "vtype",
        ),
        (
            {
                "id": "f",
                "op": "ADD_REL",
                "type": "bad type",
                "from_uid": "M1",
                "to_uid": "M2",
                "rid": "x",
            },
            "relationship type",
        ),
        (
            {
                "id": "g",
                "op": "ADD_REL",
                "type": "LINKS",
                "from_uid": "M1",
                "to_uid": "M2",
                "rid": "x",
                "props": {},
                "prop_types": {"date": "date"},
            },
            "props does not",
        ),
        (
            {"id": "h", "op": "EQ_ADD_NODE", "uid": "u", "label": "Not A Label", "text": "t"},
            "label",
        ),
    ],
)
def test_validate_spec_rejects_malformed_specs(spec, needle):
    with pytest.raises(SpecError) as excinfo:
        validate_spec(spec)
    assert needle in str(excinfo.value)


def test_validate_spec_accepts_the_fixture_specs():
    from conftest import SPECS

    for spec in SPECS:
        assert validate_spec(dict(spec)) == spec


def test_primary_label_is_the_first_label():
    assert primary_label(["Machine", "Asset"]) == "Machine"
    assert primary_label([]) == ""
