"""Check execution, result normalisation, and the kill/coverage rules.

docs/spec.md §5.2 pins how a check result is read, and §5.4 pins how a mutant is
classified. Both are small enough to pin down in one place so the report, the
ledger and the tests cannot drift apart.
"""

from __future__ import annotations

import datetime as _dt
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "CLASSES",
    "EQUIVALENT_FALSE_ALARM",
    "EQUIVALENT_OK",
    "KILLED",
    "SURVIVED_GUARDED",
    "SURVIVED_UNGUARDED",
    "Check",
    "CheckError",
    "CheckSuite",
    "classify",
    "is_equivalent_spec",
    "load_checks",
    "normalise_rows",
    "normalise_value",
    "touches_are_read",
]

KILLED = "KILLED"
SURVIVED_GUARDED = "SURVIVED_GUARDED"
SURVIVED_UNGUARDED = "SURVIVED_UNGUARDED"
EQUIVALENT_OK = "EQUIVALENT_OK"
EQUIVALENT_FALSE_ALARM = "EQUIVALENT_FALSE_ALARM"

CLASSES = (KILLED, SURVIVED_GUARDED, SURVIVED_UNGUARDED, EQUIVALENT_OK, EQUIVALENT_FALSE_ALARM)

#: Ops whose whole point is that no correct check can observe them (§5.3).
EQUIVALENT_OPS = frozenset({"EQ_ADD_NODE", "EQ_SET_COSMETIC"})


class CheckError(RuntimeError):
    """A check raised while running against the clean graph — the suite is broken."""


def is_equivalent_spec(spec: dict) -> bool:
    """Equivalence is a property of the operator, not a claim in the file."""
    return spec.get("op") in EQUIVALENT_OPS or bool(spec.get("equivalent"))


@dataclass(frozen=True)
class Check:
    id: str
    cypher: str
    suite: str = ""
    clause: str = ""
    reads: tuple[str, ...] = ()
    optional: bool = False

    def footprint(self) -> tuple[str, ...]:
        return tuple(sorted(self.reads))


def normalise_value(value: Any) -> str:
    """``str(v)`` with booleans as ``true``/``false`` and dates in ISO form."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, _dt.datetime):
        return value.isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    if value is None:
        return "null"
    return str(value)


def normalise_rows(rows: Iterable[Any]) -> list[str]:
    """Sorted list of normalised values from a single-column result."""
    out: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            if "v" not in row:
                raise CheckError(
                    f"check result must expose a column named `v`; got {sorted(row)}"
                )
            out.append(normalise_value(row["v"]))
        else:
            out.append(normalise_value(row))
    out.sort()
    return out


@dataclass
class CheckSuite:
    """The loaded ``checks.json``: params plus the checks, in file order.

    ``descriptive`` is the optional list of footprint keys the author
    deliberately does not guard — free text, display labels, serial numbers.
    Those footprints are still corrupted by mutants, and still reported, but they
    are excluded from the *unguarded* headline and rendered as "intentionally
    unread", because counting them as blind spots would inflate the number a
    reader is meant to act on. An honest declaration, like ``reads``.
    """

    checks: list[Check]
    params: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    descriptive: tuple[str, ...] = ()

    def is_descriptive(self, footprint: str) -> bool:
        return footprint in self.descriptive

    def __len__(self) -> int:
        return len(self.checks)

    def __iter__(self):
        return iter(self.checks)

    @property
    def ids(self) -> list[str]:
        return [c.id for c in self.checks]

    def reads_union(self) -> set[str]:
        keys: set[str] = set()
        for check in self.checks:
            keys.update(check.reads)
        return keys


def load_checks(path: str) -> CheckSuite:
    with open(path, "r", encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise CheckError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or "checks" not in data:
        raise CheckError(f'{path} must be an object with a "checks" array')
    checks: list[Check] = []
    seen: set[str] = set()
    for i, raw in enumerate(data["checks"]):
        if not isinstance(raw, dict):
            raise CheckError(f"checks[{i}] must be an object")
        cid = raw.get("id")
        cypher = raw.get("cypher")
        if not isinstance(cid, str) or not cid:
            raise CheckError(f"checks[{i}] needs a non-empty string id")
        if cid in seen:
            raise CheckError(f"duplicate check id {cid!r}")
        if not isinstance(cypher, str) or not cypher.strip():
            raise CheckError(f"check {cid!r} needs a non-empty cypher string")
        seen.add(cid)
        reads = raw.get("reads") or []
        if not isinstance(reads, list) or not all(isinstance(r, str) for r in reads):
            raise CheckError(f"check {cid!r}: reads must be an array of strings")
        checks.append(
            Check(
                id=cid,
                cypher=cypher,
                suite=str(raw.get("suite") or ""),
                clause=str(raw.get("clause") or ""),
                reads=tuple(sorted(set(reads))),
                optional=bool(raw.get("optional", False)),
            )
        )
    params = data.get("params") or {}
    if not isinstance(params, dict):
        raise CheckError("params must be an object")

    descriptive = data.get("descriptive") or []
    if not isinstance(descriptive, list) or not all(
        isinstance(item, str) for item in descriptive
    ):
        raise CheckError("descriptive must be an array of footprint-key strings")
    for item in descriptive:
        if not item.split(":")[0] in ("L", "R", "P", "RP") or len(item.split(":", 1)) < 2:
            raise CheckError(
                f"descriptive entry {item!r} is not a footprint key "
                "(L:Label, R:TYPE, P:Label.prop, RP:TYPE.prop)"
            )
    return CheckSuite(
        checks=checks,
        params=params,
        raw=data,
        descriptive=tuple(sorted(set(descriptive))),
    )


def run_check(conn, check: Check, params: dict[str, Any] | None = None) -> list[str]:
    """Run one check and return its normalised result.

    Errors are *not* swallowed here: the caller decides whether an error is a
    kill (inside a mutant transaction) or a broken suite (on the clean graph).
    """
    cursor = conn.execute(check.cypher, params or {})
    return normalise_rows(cursor.fetchall())


def run_suite(conn, suite: CheckSuite) -> dict[str, list[str]]:
    """Run every check on the clean graph. A raising check aborts the campaign."""
    results: dict[str, list[str]] = {}
    for check in suite:
        try:
            results[check.id] = run_check(conn, check, suite.params)
        except Exception as exc:
            raise CheckError(
                f"check {check.id!r} failed on the clean graph: {type(exc).__name__}: {exc}"
            ) from exc
    return results


def classify(
    *,
    equivalent: bool,
    killed_by: Iterable[str],
    touches: Iterable[str],
    reads: Iterable[str],
) -> str:
    """The exact docs/spec.md §5.4 rule, in the order the spec states it."""
    kills = sorted(set(killed_by))
    if equivalent:
        return EQUIVALENT_FALSE_ALARM if kills else EQUIVALENT_OK
    if kills:
        return KILLED
    read_keys = set(reads)
    if set(touches) & read_keys:
        return SURVIVED_GUARDED
    return SURVIVED_UNGUARDED


def touches_are_read(touches: Iterable[str], reads: Iterable[str]) -> bool:
    return bool(set(touches) & set(reads))
