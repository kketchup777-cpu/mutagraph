"""Read-only store discipline and canonical hashing.

Mutagraph never opens the target store for writing. Every campaign runs on a
``relate clone`` working copy placed in a temporary directory, and the copy is
removed in a ``finally`` block whether the run succeeded, failed, or was
interrupted.

Two things live here:

* :func:`working_copy` — the clone/cleanup context manager.
* :func:`canonical_dump` / :func:`store_hash` — a byte-stable, type-tagged
  serialisation of the whole graph. A rollback that leaves the clone untouched
  must leave this hash untouched, which is what the tests assert.
"""

from __future__ import annotations

import collections
import contextlib
import datetime as _dt
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from typing import Any

import relate

__all__ = [
    "StoreError",
    "build_store",
    "canonical_dump",
    "clone_store",
    "copy_store",
    "hash_bytes",
    "open_read_only",
    "relate_binary",
    "source_hash",
    "store_hash",
    "working_copy",
]

#: Telemetry is opt-out in relate 1.5.0 and nobody wants a hackathon entry
#: phoning home from a CI box.
OFF_ENV = {"DO_NOT_TRACK": "1", "RELATE_TELEMETRY": "off"}


class StoreError(RuntimeError):
    """The store could not be cloned, opened, or hashed."""


def telemetry_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(OFF_ENV)
    if extra:
        env.update(extra)
    return env


def relate_binary() -> str:
    """The ``relate`` CLI, for *exploration* only (never for building or cloning)."""
    found = shutil.which("relate")
    if not found:
        raise StoreError(
            "the `relate` CLI is not on PATH; install it with "
            "`curl -sSfL https://relatedb.ai/install.sh | bash`"
        )
    return found


def _label_clause(labels: list[str]) -> str:
    """``:A:B`` with backtick quoting, for a label list read from a store."""
    return "".join(":`" + str(label).replace("`", "``") + "`" for label in labels)


def _create_store(dest: str, nodes: list[dict], rels: list[dict]) -> str:
    """Write one logical graph into a brand-new store at ``dest``.

    Nodes carry ``labels``/``props``; relationships carry
    ``start``/``type``/``end``/``props`` as uids. Nothing is read from disk here,
    so the caller decides where the graph came from.
    """
    conn = relate.connect(dest)
    try:
        conn.autocommit = False
        for node in nodes:
            conn.execute(
                f"CREATE (n{_label_clause(node['labels'])}) SET n = $props",
                {"props": node["props"]},
            )
        # Group by type so the relationship type can be interpolated safely: it
        # is data from the source store, not user input, but it still cannot be
        # a Cypher parameter.
        by_type: dict[str, list[dict]] = collections.defaultdict(list)
        for rel in rels:
            by_type[rel["type"]].append(rel)
        for rel_type, group in by_type.items():
            safe_type = str(rel_type).replace("`", "``")
            conn.execute(
                "UNWIND $rows AS row MATCH (a {uid: row.start}), (b {uid: row.end}) "
                f"CREATE (a)-[r:`{safe_type}`]->(b) SET r = row.props",
                {
                    "rows": [
                        {"start": r["start"], "end": r["end"], "props": r["props"]}
                        for r in group
                    ]
                },
            )
        conn.commit()
    finally:
        conn.close()
    return dest


def copy_store(src: str, dest: str) -> str:
    """Copy a store **through the pinned Python engine**, never the CLI.

    ``install.sh`` always installs the newest ``relate`` CLI while this package is
    pinned to ``relate-db==1.5.0``. A store written by the newer binary can be
    unreadable to the older embedded engine, so a build or clone that goes through
    the CLI can hand the product a store it cannot open. Reading and writing both
    happen here, in the pinned engine, which makes that skew impossible rather
    than merely documented.

    The copy is logical (labels, properties, endpoints, types), so it does not
    depend on the source's on-disk layout. ``canonical_dump`` of the two stores is
    equal, and the copy is what the tests assert against.
    """
    src = os.path.abspath(src)
    dest = os.path.abspath(dest)
    if not os.path.exists(src):
        raise StoreError(f"store not found: {src}")
    if os.path.exists(dest):
        raise StoreError(f"clone destination already exists: {dest}")
    try:
        with relate.connect(src, read_only=True) as conn:
            nodes = [
                {"labels": list(row["labels"] or []), "props": dict(row["props"] or {})}
                for row in conn.execute(
                    "MATCH (n) RETURN labels(n) AS labels, properties(n) AS props"
                )
            ]
            uid_by_id = {
                row["i"]: (row["props"] or {}).get("uid")
                for row in conn.execute(
                    "MATCH (n) RETURN id(n) AS i, properties(n) AS props"
                )
            }
            rels = [
                {
                    "start": uid_by_id.get(row["ai"]),
                    "end": uid_by_id.get(row["bi"]),
                    "type": row["t"],
                    "props": dict(row["props"] or {}),
                }
                for row in conn.execute(
                    "MATCH (a)-[r]->(b) RETURN id(a) AS ai, id(b) AS bi, "
                    "type(r) AS t, properties(r) AS props"
                )
            ]
    except relate.Error as exc:
        raise StoreError(f"could not read {src}: {exc}") from exc
    return _create_store(dest, nodes, rels)


def build_store(dest: str, cypher: "str | list[str]", *, overwrite: bool = False) -> str:
    """Create a store at ``dest`` from Cypher text, using the Python engine.

    ``cypher`` is one statement or a list of them, run in a single transaction.
    A path ending in ``.rl`` becomes a single-file bundle; anything else becomes
    a directory store. Building here rather than through the CLI is what makes
    the demo fixtures independent of which ``relate`` binary is installed.
    """
    dest = os.path.abspath(dest)
    if os.path.exists(dest):
        if not overwrite:
            raise StoreError(f"refusing to overwrite existing store: {dest}")
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        else:
            os.remove(dest)
    statements = [cypher] if isinstance(cypher, str) else list(cypher)
    conn = relate.connect(dest)
    try:
        conn.autocommit = False
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()
    return dest


def clone_store(src: str, dest: str) -> str:
    """Copy ``src`` to ``dest`` through the pinned engine (see :func:`copy_store`).

    Kept as the name the rest of the package calls. ``relate clone`` is not used:
    it would make the product depend on whichever CLI happens to be installed.
    """
    return copy_store(src, dest)


@contextlib.contextmanager
def working_copy(src: str, *, name: str = "work.rl") -> Iterator[str]:
    """Yield a writable clone of ``src`` and delete it afterwards, always."""
    tmpdir = tempfile.mkdtemp(prefix="mutagraph-")
    try:
        yield clone_store(src, os.path.join(tmpdir, name))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def open_read_only(path: str):
    """Open a store read-only. The only way Mutagraph touches a saved store."""
    if not os.path.exists(path):
        raise StoreError(f"store not found: {path}")
    return relate.connect(path, read_only=True)


# ---------------------------------------------------------------------------
# canonical dump / hash
# ---------------------------------------------------------------------------


def _encode(value: Any) -> Any:
    """Type-tagged JSON encoding: ``date 2026-01-01`` never masquerades as text."""
    if isinstance(value, bool):
        return {"t": "b", "v": value}
    if isinstance(value, _dt.datetime):
        return {"t": "dt", "v": value.isoformat()}
    if isinstance(value, _dt.date):
        return {"t": "d", "v": value.isoformat()}
    if isinstance(value, _dt.time):
        return {"t": "tm", "v": value.isoformat()}
    if isinstance(value, int):
        return {"t": "i", "v": value}
    if isinstance(value, float):
        return {"t": "f", "v": value}
    if isinstance(value, str):
        return {"t": "s", "v": value}
    if value is None:
        return {"t": "z", "v": None}
    if isinstance(value, (list, tuple)):
        return {"t": "l", "v": [_encode(v) for v in value]}
    if isinstance(value, dict):
        return {"t": "m", "v": {str(k): _encode(v) for k, v in sorted(value.items())}}
    return {"t": "x", "v": str(value)}


def _encode_props(props: dict[str, Any] | None) -> dict[str, Any]:
    return {str(k): _encode(v) for k, v in sorted((props or {}).items())}


def canonical_dump(conn) -> str:
    """Deterministic, order-independent, typed dump of the whole graph.

    Nodes carry sorted labels and typed properties; relationships carry their
    type, both endpoint ``uid`` values and typed properties. Lines are sorted,
    so the dump of the same graph is the same bytes in any process.
    """
    nodes = conn.execute(
        "MATCH (n) RETURN labels(n) AS labels, properties(n) AS props"
    ).fetchall()
    rels = conn.execute(
        "MATCH (a)-[r]->(b) RETURN type(r) AS type, "
        "a.uid AS start, b.uid AS end, properties(r) AS props"
    ).fetchall()

    lines: list[str] = []
    for row in nodes:
        lines.append(
            json.dumps(
                {
                    "kind": "node",
                    "labels": sorted(row["labels"] or []),
                    "props": _encode_props(row["props"]),
                },
                sort_keys=True,
                ensure_ascii=False,
            )
        )
    for row in rels:
        lines.append(
            json.dumps(
                {
                    "kind": "rel",
                    "type": row["type"],
                    "start": row["start"],
                    "end": row["end"],
                    "props": _encode_props(row["props"]),
                },
                sort_keys=True,
                ensure_ascii=False,
            )
        )
    lines.sort()
    return "\n".join(lines) + "\n"


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store_hash(conn) -> str:
    """SHA-256 of the canonical dump."""
    return hash_bytes(canonical_dump(conn).encode("utf-8"))


def source_hash(path: str) -> str:
    """Hash a saved store without ever opening it writable.

    Clones to a temporary bundle, dumps, and deletes the clone. Used by the
    tests and by ``mutagraph run`` to record what the run started from.
    """
    with working_copy(path) as work, relate.connect(work, read_only=True) as conn:
        return store_hash(conn)
