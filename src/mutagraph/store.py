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
    "canonical_dump",
    "clone_store",
    "hash_bytes",
    "open_read_only",
    "relate_binary",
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
    found = shutil.which("relate")
    if not found:
        raise StoreError(
            "the `relate` CLI is not on PATH; install it with "
            "`curl -sSfL https://relatedb.ai/install.sh | bash`"
        )
    return found


def clone_store(src: str, dest: str) -> str:
    """Copy ``src`` into ``dest`` with ``relate clone``, never touching ``src``.

    ``dest`` ending in ``.rl`` becomes a single-file bundle; any other path
    becomes a directory store. Clone reads the LSN visible on open and does not
    follow the source WAL, so it is safe against a live writer.
    """
    src = os.path.abspath(src)
    dest = os.path.abspath(dest)
    if not os.path.exists(src):
        raise StoreError(f"store not found: {src}")
    if os.path.exists(dest):
        # relate clone refuses to overwrite; make the failure obvious instead.
        raise StoreError(f"clone destination already exists: {dest}")
    proc = subprocess.run(
        [relate_binary(), "clone", src, dest],
        capture_output=True,
        check=False,
        text=True,
        env=telemetry_env(),
    )
    if proc.returncode != 0:
        raise StoreError(
            "relate clone failed "
            f"(exit {proc.returncode}) for {src} -> {dest}: "
            f"{(proc.stderr or proc.stdout).strip()[:500]}"
        )
    return dest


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
