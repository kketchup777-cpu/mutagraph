"""Store discipline: cloning, read-only opens, and the canonical hash.

The hash claim in §5.1 only means something if the hash actually changes when the
graph changes, so these tests perturb a clone on purpose before trusting the
"unchanged after rollback" assertion the rest of the suite leans on.
"""

from __future__ import annotations

import os

import pytest
import relate

from conftest import build_store
from mutagraph.ops import apply_mutation
from mutagraph.store import (
    StoreError,
    canonical_dump,
    clone_store,
    open_read_only,
    source_hash,
    store_hash,
    working_copy,
)


def test_working_copy_clones_cleans_up_and_leaves_the_source_alone(store_path):
    before = source_hash(store_path)
    with working_copy(store_path) as clone:
        assert os.path.isfile(clone)
        assert os.path.realpath(clone) != os.path.realpath(store_path)
        # The clone is writable: mutants are applied here, never on the source.
        conn = relate.connect(clone)
        try:
            conn.execute("CREATE (n:Scratch {uid: 'scratch-1'})")
        finally:
            conn.close()
        with open_read_only(clone) as ro:
            assert ro.execute("MATCH (n:Scratch) RETURN count(n) AS n").single()["n"] == 1
        tmpdir = os.path.dirname(clone)
        assert os.path.isdir(tmpdir)
    # The temporary directory the copy lived in is gone.
    assert not os.path.exists(tmpdir)
    # …and the source never saw the scratch node.
    with open_read_only(store_path) as ro:
        assert ro.execute("MATCH (n:Scratch) RETURN count(n) AS n").single()["n"] == 0
    assert source_hash(store_path) == before


def test_clone_store_refuses_an_existing_destination(store_path, tmp_path):
    dest = tmp_path / "taken.rl"
    dest.write_text("not a store", encoding="utf-8")
    with pytest.raises(StoreError, match="already exists"):
        clone_store(store_path, str(dest))
    # The refusal must not have destroyed what was there.
    assert dest.read_text(encoding="utf-8") == "not a store"


def test_clone_store_reports_a_missing_source(tmp_path):
    with pytest.raises(StoreError, match="store not found"):
        clone_store(str(tmp_path / "nope.rl"), str(tmp_path / "out.rl"))


def test_open_read_only_refuses_writes_and_missing_paths(store_path, tmp_path):
    with pytest.raises(StoreError, match="store not found"):
        open_read_only(str(tmp_path / "nope.rl"))

    conn = relate.connect(store_path, read_only=True)
    try:
        with pytest.raises(relate.RelateError) as excinfo:
            conn.execute("CREATE (n:Nope {uid: 'nope'})")
        assert "ReadOnly" in str(excinfo.value)
        # Reading still works, and the failed write left no trace.
        assert conn.execute("MATCH (n) RETURN count(n) AS n").single()["n"] == 10
    finally:
        conn.close()
    assert source_hash(store_path)  # still opens and hashes


def test_store_hash_is_a_real_signal(store_path, tmp_path):
    """A committed write must move the hash; a rollback must not."""
    clone = str(tmp_path / "signal.rl")
    clone_store(store_path, clone)
    conn = relate.connect(clone)
    try:
        original = store_hash(conn)

        # Rolled back: no change.
        conn.autocommit = False
        try:
            apply_mutation(conn, {"id": "s", "op": "DEL_REL", "rid": "c1"})
            assert store_hash(conn) != original, "the mutation was not applied at all"
        finally:
            conn.rollback()
            conn.autocommit = True
        assert store_hash(conn) == original

        # Committed: the hash moves.
        conn.autocommit = False
        try:
            apply_mutation(conn, {"id": "s", "op": "DEL_REL", "rid": "c1"})
            conn.commit()
        finally:
            conn.autocommit = True
        assert store_hash(conn) != original
    finally:
        conn.close()


def test_canonical_dump_is_typed_and_clone_stable(store_path, tmp_path):
    """A clone is a byte-identical graph, and dates do not masquerade as text."""
    clone = str(tmp_path / "same.rl")
    clone_store(store_path, clone)

    with open_read_only(store_path) as src, open_read_only(clone) as copy:
        dump_src = canonical_dump(src)
        assert canonical_dump(copy) == dump_src
        assert store_hash(src) == store_hash(copy)

    lines = dump_src.splitlines()
    # 10 nodes + 9 relationships, every line sorted.
    assert len(lines) == 19
    assert lines == sorted(lines)
    assert any('"kind": "rel"' in line for line in lines)
    # The date property is type-tagged, so a string "2026-05-01" cannot collide.
    date_line = next(line for line in lines if "TRAINED_ON" in line)
    assert '"t": "d"' in date_line and '"v": "2026-05-01"' in date_line
    bool_line = next(line for line in lines if '"kind": "node"' in line and "passed" in line)
    assert '"t": "b"' in bool_line and '"v": true' in bool_line


def test_source_hash_does_not_touch_the_source(store_path, tmp_path):
    before_bytes = os.path.getsize(store_path)
    before = source_hash(store_path)
    assert source_hash(store_path) == before
    assert os.path.getsize(store_path) == before_bytes
    # A different graph has a different hash.
    other = build_store(
        tmp_path / "other.rl", "CREATE (a:T {uid:'A'})-[:R {rid:'r'}]->(b:T {uid:'B'})"
    )
    assert source_hash(other) != before
