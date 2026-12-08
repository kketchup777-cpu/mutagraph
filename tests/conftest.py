"""Shared fixtures for the mutagraph test suite.

Everything here is self-contained: the plant store and the check suite are
built from the strings below inside ``tmp_path``, so no test depends on
``eval/``, ``eval/out/`` or ``examples/`` being present or unchanged.

Fixture hygiene matters more than usual here: Relate holds an exclusive writer
lock on a store, so every fixture that opens a store closes it before yielding
control back (or in a ``finally``).
"""

from __future__ import annotations

import contextlib
import json
import os
from types import SimpleNamespace

import pytest
import relate

from mutagraph.ops import apply_mutation, graph_index
from mutagraph.runner import execute_campaign
from mutagraph.store import clone_store, open_read_only, store_hash

# Telemetry is opt-out in relate 1.5.0; no test should phone home.
os.environ.setdefault("DO_NOT_TRACK", "1")
os.environ.setdefault("RELATE_TELEMETRY", "off")

#: A toy lockout/tagout plant: 10 nodes, 9 relationships, every label and
#: relationship type the eight operators need. ``I1`` carries a real ``date``
#: and a ``bool``; ``tr1`` carries a relationship-level date; ``P1``/``P2`` and
#: ``M1``/``M2`` give same-primary-label pairs for REDIRECT_REL.
PLANT_CYPHER = """
CREATE
 (m1:Machine {uid:'M1', name:'200t press', cordAndPlug:false}),
 (m2:Machine {uid:'M2', name:'conveyor line B', cordAndPlug:true}),
 (es1:EnergySource {uid:'ES1', kind:'hydraulic'}),
 (es2:EnergySource {uid:'ES2', kind:'electrical'}),
 (p1:Procedure {uid:'P1', title:'Press LOTO', revised:date('2026-01-15')}),
 (p2:Procedure {uid:'P2', title:'Conveyor LOTO', revised:date('2025-06-01')}),
 (id1:IsolationDevice {uid:'ID1', tag:'V-101 hydraulic valve'}),
 (id2:IsolationDevice {uid:'ID2', tag:'DS-1 disconnect'}),
 (i1:Inspection {uid:'I1', date:date('2026-11-01'), passed:true}),
 (e1:Employee {uid:'E1', role:'authorized'}),
 (m1)-[:HAS_SOURCE {rid:'h1'}]->(es1),
 (m2)-[:HAS_SOURCE {rid:'h2'}]->(es2),
 (p1)-[:COVERS {rid:'c1'}]->(m1),
 (p2)-[:COVERS {rid:'c2'}]->(m2),
 (es1)-[:ISOLATED_BY {rid:'iso1'}]->(id1),
 (p1)-[:ISOLATES {rid:'is1'}]->(id1),
 (i1)-[:OF {rid:'of1'}]->(p1),
 (e1)-[:INSPECTED {rid:'ins1'}]->(i1),
 (e1)-[:TRAINED_ON {rid:'tr1', date:date('2026-05-01')}]->(p1)
"""

#: Six checks: four graph-shaped rules and two naive counters. ``N2`` reads
#: ``L:Annotation`` on purpose — it is the over-fitted counter that turns an
#: equivalent control into a false alarm, which is a real classification the
#: ledger/report path must be able to express.
CHECKS: dict = {
    "params": {"asOf": "2026-12-01"},
    "checks": [
        {
            "id": "G1-coverage",
            "suite": "graph",
            "clause": "CL-c4i",
            "cypher": (
                "MATCH (m:Machine)-[:HAS_SOURCE]->(:EnergySource) "
                "WHERE NOT (m.cordAndPlug = true) "
                "AND NOT EXISTS { (:Procedure)-[:COVERS]->(m) } "
                "RETURN DISTINCT m.uid AS v"
            ),
            "reads": [
                "L:Machine",
                "L:EnergySource",
                "L:Procedure",
                "R:HAS_SOURCE",
                "R:COVERS",
                "P:Machine.cordAndPlug",
            ],
        },
        {
            "id": "G2-inspection",
            "suite": "graph",
            "clause": "CL-c6i",
            "cypher": (
                "MATCH (p:Procedure) WHERE NOT EXISTS { "
                "(i:Inspection)-[:OF]->(p) WHERE i.date <= date($asOf) "
                "AND i.date > date($asOf) - duration({days: 365}) } "
                "RETURN p.uid AS v"
            ),
            "reads": ["L:Procedure", "L:Inspection", "R:OF", "P:Inspection.date"],
        },
        {
            "id": "G3-isolation",
            "suite": "graph",
            "clause": "CL-c4i",
            "cypher": (
                "MATCH (p:Procedure)-[:COVERS]->(:Machine)-[:HAS_SOURCE]->(es:EnergySource) "
                "WHERE NOT EXISTS { (es)-[:ISOLATED_BY]->(:IsolationDevice)<-[:ISOLATES]-(p) } "
                "RETURN p.uid + '/' + es.uid AS v"
            ),
            "reads": [
                "L:Procedure",
                "L:Machine",
                "L:EnergySource",
                "L:IsolationDevice",
                "R:COVERS",
                "R:HAS_SOURCE",
                "R:ISOLATED_BY",
                "R:ISOLATES",
            ],
        },
        {
            "id": "G4-training",
            "suite": "graph",
            "clause": "CL-c8",
            "cypher": (
                "MATCH (e:Employee)-[t:TRAINED_ON]->(p:Procedure) "
                "WHERE t.date > date($asOf) - duration({days: 365}) "
                "RETURN e.uid + '/' + p.uid AS v"
            ),
            "reads": [
                "L:Employee",
                "L:Procedure",
                "R:TRAINED_ON",
                "RP:TRAINED_ON.date",
                "P:Employee.role",
            ],
        },
        {
            "id": "N1-procedure-count",
            "suite": "naive",
            "clause": "CL-c4i",
            "cypher": (
                "MATCH (p:Procedure) WITH count(p) AS np MATCH (m:Machine) "
                "WITH np, count(m) AS nm RETURN np >= nm AS v"
            ),
            "reads": ["L:Procedure", "L:Machine"],
        },
        {
            "id": "N2-annotation-count",
            "suite": "naive",
            "clause": "CL-c6i",
            "cypher": "MATCH (a:Annotation) WITH count(a) AS n RETURN n = 0 AS v",
            "reads": ["L:Annotation"],
        },
    ],
}

#: A hand-written spec list that exercises all eight operators exactly once (plus
#: a few extra semantic mutants). Ids are stable, so the report is comparable
#: across tests.
SPECS: list[dict] = [
    {"id": "m00", "op": "DEL_REL", "rid": "c2"},
    {"id": "m01", "op": "REDIRECT_REL", "rid": "c1", "side": "start", "to_uid": "P2"},
    {
        "id": "m02",
        "op": "SET_PROP",
        "uid": "I1",
        "key": "date",
        "vtype": "date",
        "value": "2024-01-01",
    },
    {
        "id": "m03",
        "op": "SET_REL_PROP",
        "rid": "tr1",
        "key": "date",
        "vtype": "date",
        "value": "2024-01-01",
    },
    {
        "id": "m04",
        "op": "ADD_REL",
        "type": "TRAINED_ON",
        "from_uid": "E1",
        "to_uid": "P2",
        "rid": "x-m04",
        "props": {"date": "2026-02-02"},
        "prop_types": {"date": "date"},
    },
    {"id": "m05", "op": "DEL_NODE", "uid": "ID1"},
    {"id": "m06", "op": "EQ_ADD_NODE", "uid": "EQ-m06", "label": "Annotation", "text": "note"},
    {"id": "m07", "op": "EQ_SET_COSMETIC", "uid": "M1", "key": "_note", "value": "cosmetic-1"},
    {"id": "m08", "op": "DEL_REL", "rid": "tr1"},
    {"id": "m09", "op": "SET_PROP", "uid": "M1", "key": "cordAndPlug", "vtype": "bool", "value": True},
    {"id": "m10", "op": "DEL_NODE", "uid": "ES2"},
    {
        "id": "m11",
        "op": "SET_PROP",
        "uid": "M2",
        "key": "name",
        "vtype": "plain",
        "value": "drifted conveyor",
    },
]


def build_store(path, cypher: str = PLANT_CYPHER) -> str:
    """Create a fresh ``.rl`` store at ``path`` and close it before returning."""
    path = str(path)
    conn = relate.connect(path)
    try:
        conn.execute(cypher)
        assert conn.execute("MATCH (n) RETURN count(n) AS n").single()["n"] > 0
    finally:
        conn.close()
    return path


def spec_for(op: str) -> dict:
    """The hand-written spec for ``op`` (used by the per-operator tests)."""
    for spec in SPECS:
        if spec["op"] == op:
            return dict(spec)
    raise AssertionError(f"no fixture spec for op {op!r}")


@pytest.fixture(scope="module")
def store_path(tmp_path_factory) -> str:
    """The clean source store: built once per test module, then closed."""
    directory = tmp_path_factory.mktemp("store")
    return build_store(directory / "plant.rl")


@pytest.fixture(scope="module")
def checks_path(tmp_path_factory) -> str:
    directory = tmp_path_factory.mktemp("checks")
    path = directory / "checks.json"
    path.write_text(json.dumps(CHECKS, indent=1), encoding="utf-8")
    return str(path)


@pytest.fixture(scope="module")
def clean_index(store_path):
    """``graph_index`` of the untouched store, read-only, closed afterwards."""
    with open_read_only(store_path) as conn:
        return graph_index(conn)


@pytest.fixture()
def work(store_path, tmp_path):
    """A writable clone, its pre-mutation canonical hash, and its index.

    Tests are expected to use ``conn.autocommit = False`` … ``rollback()``; the
    clone is closed (and deleted with ``tmp_path``) by the fixture.
    """
    clone = str(tmp_path / "work.rl")
    clone_store(store_path, clone)
    conn = relate.connect(clone)
    try:
        yield SimpleNamespace(
            conn=conn,
            path=clone,
            hash=store_hash(conn),
            index=graph_index(conn),
        )
    finally:
        conn.close()


@pytest.fixture()
def mutate():
    """``with mutate(conn, spec) as touches:`` — apply inside a rolled-back tx."""

    @contextlib.contextmanager
    def _mutate(conn, spec: dict):
        conn.autocommit = False
        try:
            yield apply_mutation(conn, spec)
        finally:
            conn.rollback()
            conn.autocommit = True

    return _mutate


@pytest.fixture()
def specs() -> list[dict]:
    """A deep copy of the fixture spec list, so a test may edit it freely."""
    return json.loads(json.dumps(SPECS))


@pytest.fixture(scope="module")
def campaign(store_path, checks_path):
    """One executed campaign over the whole fixture spec list (in memory only)."""
    return execute_campaign(
        store_path=store_path,
        checks_path=checks_path,
        specs=json.loads(json.dumps(SPECS)),
        run_id="test-run",
    )


# ---------------------------------------------------------------------------
# the shipped quickstart fixture
# ---------------------------------------------------------------------------
#: A few tests exercise the real quickstart store rather than the toy plant, because
#: the defect they guard only appears on the full 120-mutant deck. They used to skip
#: when `examples/loto/plant.rl` was absent -- which silently disabled them in an
#: exported copy (git archive, release tarball) where `build.sh` had not been run.
#: Building it once per session is cheap and makes those tests run everywhere.
@pytest.fixture(scope="session")
def quickstart_store() -> str:
    from mutagraph.store import build_store

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    store = os.path.join(root, "examples", "loto", "plant.rl")
    if not os.path.isfile(store):
        with open(
            os.path.join(root, "examples", "loto", "plant.cypher"), encoding="utf-8"
        ) as fh:
            build_store(store, fh.read(), overwrite=True)
    return store
