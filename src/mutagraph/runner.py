"""Campaign execution: clean baseline, per-mutant transactional replay.

The loop is deliberately boring, because boring is what makes the numbers
trustworthy:

1. clone the source store into a temp bundle (the source is never opened
   writable, and never opened by this module at all);
2. run every check once on the clean clone — that is the baseline every mutant
   is compared against;
3. for each mutant: begin a transaction, apply the mutation, run the whole
   suite, roll back. The clone is byte-identical before and after;
4. hand the results to the ledger and the report writers.

Timing is measured around step 3 only, so ``per_mutant_ms`` means what a reader
thinks it means.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import relate

from . import store as store_mod
from .classify import (
    CheckSuite,
    classify,
    is_equivalent_spec,
    load_checks,
    run_check,
    run_suite,
)
from .ops import (
    SpecError,
    apply_mutation,
    describe_target,
    footprint_of,
    graph_index,
    validate_spec,
)

__all__ = [
    "Campaign",
    "MutantResult",
    "checks_sha256",
    "execute_campaign",
    "load_specs",
    "summarise",
]


@dataclass
class MutantResult:
    id: str
    op: str
    equivalent: bool
    touches: list[str]
    killed_by: list[str]
    cls: str
    spec: dict
    ms: float = 0.0
    error: str | None = None
    target: str = ""
    transitions: dict = field(default_factory=dict)

    def as_report(self) -> dict:
        out = {
            "id": self.id,
            "op": self.op,
            "equivalent": self.equivalent,
            "touches": sorted(self.touches),
            "killed_by": sorted(self.killed_by),
            "class": self.cls,
            "spec": self.spec,
        }
        if self.error:
            out["error"] = self.error
        return out


@dataclass
class Campaign:
    run_id: str
    relate_version: str
    checks_sha256: str
    store_hash: str
    clean: dict[str, list[str]]
    mutants: list[MutantResult]
    per_mutant_ms: list[float]
    suite: CheckSuite
    clone_hash: str = ""
    source: str = ""
    ledger_path: str = ""
    report_path: str = ""
    html_path: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def summary(self) -> dict:
        return summarise(self.mutants, self.suite)

    def median_ms(self) -> float:
        return round(statistics_median(self.per_mutant_ms), 3) if self.per_mutant_ms else 0.0


def statistics_median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def checks_sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def load_specs(path: str) -> list[dict]:
    """Read a JSON-lines mutant spec file and validate every line."""
    specs: list[dict] = []
    seen: set[str] = set()
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                spec = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SpecError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            validate_spec(spec)
            if spec["id"] in seen:
                raise SpecError(f"{path}:{lineno}: duplicate mutant id {spec['id']!r}")
            seen.add(spec["id"])
            specs.append(spec)
    return specs


def summarise(mutants: Sequence[MutantResult], suite: CheckSuite) -> dict:
    """The §5.4 summary block, including the two kill rates the pitch quotes.

    Kill rates are over **semantic** mutants only: an equivalent control that a
    suite wrongly "kills" is a false alarm, not a catch.
    """
    classes: dict[str, int] = {}
    for mutant in mutants:
        classes[mutant.cls] = classes.get(mutant.cls, 0) + 1
    semantic = [m for m in mutants if not m.equivalent]
    graph_ids = {c.id for c in suite if c.suite == "graph"}
    naive_ids = {c.id for c in suite if c.suite == "naive"}
    tagged = graph_ids | naive_ids
    other_ids = {c.id for c in suite} - tagged
    denom = len(semantic) or 1

    def killed_by(mutant: MutantResult, ids: set[str]) -> bool:
        return bool(set(mutant.killed_by) & ids)

    graph_kills = sum(1 for m in semantic if killed_by(m, graph_ids))
    naive_kills = sum(1 for m in semantic if killed_by(m, naive_ids))
    other_kills = sum(1 for m in semantic if killed_by(m, other_ids))

    # A survivor on a footprint the author declared descriptive is not a blind
    # spot: nothing reads it on purpose. Report both numbers so the distinction
    # stays visible rather than being silently folded into one headline.
    descriptive = set(suite.descriptive)
    declared = [
        m
        for m in mutants
        if m.cls == "SURVIVED_UNGUARDED" and descriptive & set(m.touches)
    ]
    return {
        "mutants": len(mutants),
        "semantic": len(semantic),
        "classes": dict(sorted(classes.items())),
        "kill_rate_graph": round(graph_kills / denom, 4),
        "kill_rate_naive": round(naive_kills / denom, 4),
        "graph_kills": graph_kills,
        "naive_kills": naive_kills,
        "untagged_kills": other_kills,
        "survived_unguarded": classes.get("SURVIVED_UNGUARDED", 0),
        "survived_descriptive": len(declared),
        "unguarded_actionable": classes.get("SURVIVED_UNGUARDED", 0) - len(declared),
    }


def _runner_loop(conn, suite: CheckSuite, specs: Sequence[dict], clean: dict[str, list[str]]):
    """Yield (spec, kills, ms, error, transitions) for each spec.

    ``transitions`` maps a check id to ``(before, after)`` for every check whose
    result changed, which is what ``mutagraph explain`` renders as before/after
    rows. Kept only for differing checks so the ledger stays small.
    """
    for spec in specs:
        kills: list[str] = []
        transitions: dict[str, list[list[str]]] = {}
        error: str | None = None
        started = time.perf_counter()
        conn.autocommit = False
        try:
            apply_mutation(conn, spec)
            for check in suite:
                try:
                    result = run_check(conn, check, suite.params)
                except Exception as exc:
                    kills.append(check.id)
                    transitions.setdefault(check.id, [clean.get(check.id, []), []])
                    error = error or f"{check.id}: {type(exc).__name__}: {exc}"
                    # The engine poisons the transaction after a failed statement,
                    # so replay the mutation to judge the remaining checks fairly.
                    conn.rollback()
                    conn.autocommit = False
                    try:
                        apply_mutation(conn, spec)
                    except Exception:  # pragma: no cover - already applied once
                        break
                    continue
                if result != clean.get(check.id, []):
                    kills.append(check.id)
                    transitions[check.id] = [clean.get(check.id, []), result]
        finally:
            conn.rollback()
            conn.autocommit = True
        yield (
            spec,
            sorted(set(kills)),
            round((time.perf_counter() - started) * 1000.0, 3),
            error,
            transitions,
        )


def execute_campaign(
    *,
    store_path: str,
    checks_path: str,
    specs: Iterable[dict],
    run_id: str,
    ledger_path: str | None = None,
    report_path: str | None = None,
    html_path: str | None = None,
    keep_work: bool = False,
) -> Campaign:
    """Run one mutation campaign end to end and return the in-memory result."""
    suite = load_checks(checks_path)
    spec_list = [validate_spec(dict(s)) for s in specs]
    store_path = os.path.abspath(store_path)

    tmpdir = tempfile.mkdtemp(prefix="mutagraph-work-")
    clone = os.path.join(tmpdir, "work.rl")
    conn = None
    try:
        store_mod.clone_store(store_path, clone)
        conn = relate.connect(clone)
        clean = run_suite(conn, suite)

        # Footprints describe the *clean* graph, so index once before mutating.
        index = graph_index(conn)
        touches_by_id: dict[str, list[str]] = {}
        target_by_id: dict[str, str] = {}
        for spec in spec_list:
            try:
                touches_by_id[spec["id"]] = footprint_of(index, spec)
            except Exception:  # pragma: no cover - validated specs always resolve
                touches_by_id[spec["id"]] = []
            try:
                target_by_id[spec["id"]] = describe_target(index, spec)
            except Exception:  # pragma: no cover - describe never fails on a valid spec
                target_by_id[spec["id"]] = ""

        reads = suite.reads_union()
        mutants: list[MutantResult] = []
        timings: list[float] = []
        for spec, killed_by, ms, error, transitions in _runner_loop(
            conn, suite, spec_list, clean
        ):
            timings.append(ms)
            equivalent = is_equivalent_spec(spec)
            touches = touches_by_id[spec["id"]]
            mutant = MutantResult(
                id=spec["id"],
                op=spec["op"],
                equivalent=equivalent,
                touches=touches,
                killed_by=killed_by,
                cls=classify(
                    equivalent=equivalent,
                    killed_by=killed_by,
                    touches=touches,
                    reads=reads,
                ),
                spec=spec,
                ms=ms,
                error=error,
                target=target_by_id.get(spec["id"], ""),
                transitions=transitions,
            )
            mutants.append(mutant)

        # Close before re-opening: relate takes an exclusive writer lock.
        conn.close()
        conn = None

        # The clone must be untouched: its hash has to equal the source's.
        with store_mod.open_read_only(clone) as ro:
            clone_hash = store_mod.store_hash(ro)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover - best-effort close
                pass

    try:
        source_hash = store_mod.source_hash(store_path)
    finally:
        if not keep_work:
            shutil.rmtree(tmpdir, ignore_errors=True)

    return Campaign(
        run_id=run_id,
        relate_version=getattr(relate, "__version__", "unknown"),
        checks_sha256=checks_sha256(checks_path),
        store_hash=source_hash,
        clean=clean,
        mutants=mutants,
        per_mutant_ms=timings,
        suite=suite,
        clone_hash=clone_hash,
        source=store_path,
        ledger_path=ledger_path or "",
        report_path=report_path or "",
        html_path=html_path or "",
    )
