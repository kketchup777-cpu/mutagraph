"""``mutagraph suggest``: mine guard checks from survivor evidence, then verify.

The command is deliberately shaped like the rest of the tool: it reads a ledger
(never the source store directly), writes a **new** checks file, and proves its
own claim rather than asserting it. ``--verify`` re-runs the same mutant deck
twice on private clones — old checks, then augmented checks — and prints the
before→after numbers. If any equivalent control starts firing after the
augmentation, the command exits 4: a suite that "catches" a change that changed
nothing has been overfitted, which is the one failure mode this tool exists to
make visible.

Nothing here consults an LLM or the network, and the mining input is only
``(class, op, footprint)`` rows from the ledger graph.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

import relate

from . import store as store_mod
from .classify import SURVIVED_UNGUARDED
from .ops import SpecError, apply_mutation
from .runner import execute_campaign, load_specs, summarise
from .synth import (
    prune_checks,
    select_proposals,
    synthesize_proposals,
)

__all__ = [
    "SuggestionError",
    "two_fold_holdout",
    "_domain_of",
    "run_suggest",
    "write_suggestions_to_ledger",
    "verify_lift",
    "EXIT_OK",
    "EXIT_USAGE",
    "EXIT_STORE",
    "EXIT_FALSE_ALARM",
]

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_STORE = 3
EXIT_FALSE_ALARM = 4


class SuggestionError(RuntimeError):
    """The suggestion could not be produced (bad input, refused write)."""


# ---------------------------------------------------------------------------
# ledger write-back
# ---------------------------------------------------------------------------


def write_suggestions_to_ledger(ledger_path: str, proposals: list[dict], run_id: str) -> int:
    """Record proposals as ``(:Suggestion)-[:GUARDS]->(:Footprint)``.

    Written into the *existing* ledger, which already describes the run the
    evidence came from, so a plain Cypher query can answer "which footprints do
    we have proposals for?" without reading the report. Re-running is
    idempotent: a suggestion is keyed by its check id.
    """
    if not proposals:
        return 0
    conn = relate.connect(ledger_path)
    try:
        rows = [
            {
                "id": proposal["id"],
                "family": proposal["family"],
                "clause": proposal["clause"],
                "cypher": proposal["cypher"],
                "reads": list(proposal["reads"]),
                "guards": list(proposal["guards"]),
                "run": run_id,
            }
            for proposal in proposals
        ]
        conn.execute(
            "UNWIND $rows AS row MERGE (s:Suggestion {id: row.id}) "
            "SET s.family = row.family, s.clause = row.clause, s.cypher = row.cypher, "
            "s.reads = row.reads, s.guards = row.guards, s.run = row.run",
            {"rows": rows},
        )
        conn.execute(
            "UNWIND $rows AS row MATCH (s:Suggestion {id: row.id}) "
            "OPTIONAL MATCH (r:Run) WHERE r.id = row.run "
            "FOREACH (_ IN CASE WHEN r IS NULL THEN [] ELSE [1] END | MERGE (s)-[:FOR_RUN]->(r))",
            {"rows": rows},
        )
        conn.execute(
            "UNWIND $rows AS row UNWIND row.guards AS key "
            "MATCH (s:Suggestion {id: row.id}) MERGE (f:Footprint {key: key}) "
            "MERGE (s)-[:GUARDS]->(f)",
            {"rows": rows},
        )
    finally:
        conn.close()
    return len(rows)


def suggestions_in_ledger(ledger_path: str) -> list[dict]:
    """Read proposals back out of a ledger, for the HTML report and tests."""
    if not os.path.isdir(ledger_path):
        return []
    with relate.connect(ledger_path, read_only=True) as conn:
        try:
            rows = conn.execute(
                "MATCH (s:Suggestion) OPTIONAL MATCH (s)-[:GUARDS]->(f:Footprint) "
                "RETURN s.id AS id, s.family AS family, s.clause AS clause, "
                "s.cypher AS cypher, collect(DISTINCT f.key) AS guards ORDER BY id"
            ).fetchall()
        except relate.Error:
            # A ledger from an older run simply has no suggestions.
            return []
    return [
        {
            "id": row["id"],
            "family": row["family"] or "",
            "clause": row["clause"] or "",
            "cypher": row["cypher"] or "",
            "guards": sorted(row["guards"] or []),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------


def verify_lift(
    store_path: str,
    base_checks_path: str,
    augmented: dict,
    specs: list[dict],
    *,
    workdir: str | None = None,
) -> dict:
    """Replay the same deck against old and augmented checks; return the deltas.

    Both runs go through :func:`mutagraph.runner.execute_campaign`, so the
    comparison uses exactly the numbers a normal run reports. The augmented
    document is materialised in a temporary file because the runner takes a
    path, and that file is removed afterwards.
    """
    tmp = workdir or tempfile.mkdtemp(prefix="mutagraph-verify-")
    created_tmp = workdir is None
    augmented_path = os.path.join(tmp, "augmented.json")
    try:
        with open(augmented_path, "w", encoding="utf-8") as fh:
            json.dump(augmented, fh, indent=1, sort_keys=True)
            fh.write("\n")
        before = execute_campaign(
            store_path=store_path,
            checks_path=base_checks_path,
            specs=specs,
            run_id="suggest-before",
        )
        after = execute_campaign(
            store_path=store_path,
            checks_path=augmented_path,
            specs=specs,
            run_id="suggest-after",
        )
        # Would these rules fire on legitimate growth? Measured while the augmented
        # document is still on disk, and best-effort: a control that itself fails must
        # not invalidate the verification it accompanies.
        growth: dict = {
            "scenarios": 0,
            "checks": len(after.suite),
            "false_alarms": 0,
            "fired": [],
            "snapshot_families": [],
            "note": "not measured",
        }
        try:
            from .growth import run_growth_control

            domain = _domain_of(augmented)
            if domain:
                growth = dict(
                    run_growth_control(store_path, augmented_path, domain, workdir=tmp)
                )
            else:
                growth["note"] = "no growth scenarios are defined for this suite"
        except Exception as exc:  # noqa: BLE001 - never fail a verify over the control
            growth["note"] = f"not measured: {type(exc).__name__}: {exc}"
    finally:
        if created_tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    base_summary = summarise(before.mutants, before.suite)
    aug_summary = summarise(after.mutants, after.suite)
    base_graph_ids = {c.id for c in before.suite if c.suite == "graph"}
    aug_graph_ids = {c.id for c in after.suite if c.suite == "graph"}

    def graph_kills(mutants) -> int:
        return sum(
            1
            for mutant in mutants
            if not mutant.equivalent and set(mutant.killed_by) & aug_graph_ids
        )

    base_graph = sum(
        1
        for mutant in before.mutants
        if not mutant.equivalent and set(mutant.killed_by) & base_graph_ids
    )
    aug_graph = graph_kills(after.mutants)
    semantic = aug_summary["semantic"] or 1

    equivalent_total = sum(1 for mutant in after.mutants if mutant.equivalent)
    false_alarms = sum(
        1
        for mutant in after.mutants
        if mutant.equivalent and mutant.killed_by
    )
    original_ids = set(before.suite.ids)
    new_false_alarms = sum(
        1
        for mutant in after.mutants
        if mutant.equivalent
        and set(mutant.killed_by) - original_ids
    )

    # Where did the blind spots actually go? "unguarded 10 -> 0" is true by
    # definition and easy to read as "all caught", so trace every mutant that was
    # unguarded before and say what happened to it. A mutant that merely gained a
    # reader which still does not notice it (SURVIVED_GUARDED) has not been caught,
    # and a reader of the summary deserves to see the difference.
    #
    # A "blind spot" means here what it means everywhere else in the tool and in the
    # HTML: a survivor on a footprint no check reads *and* the author did not declare
    # descriptive. Survivors on descriptive footprints are reported on the same line as
    # a separate count, never folded into the headline -- one word, one meaning.
    descriptive_keys = set(after.suite.descriptive) or set(before.suite.descriptive)
    after_by_id = {m.id: m for m in after.mutants}
    transitions: dict[str, int] = {}
    killed_from_unguarded = 0
    still_missed = 0
    actionable_before = 0
    descriptive_before = 0
    for mutant in before.mutants:
        if mutant.cls != SURVIVED_UNGUARDED:
            continue
        if descriptive_keys & set(mutant.touches):
            descriptive_before += 1
            continue
        actionable_before += 1
        landed = after_by_id.get(mutant.id)
        cls_after = landed.cls if landed else "MISSING"
        transitions[cls_after] = transitions.get(cls_after, 0) + 1
        if cls_after == "KILLED":
            killed_from_unguarded += 1
        elif cls_after in ("SURVIVED_GUARDED", "SURVIVED_UNGUARDED"):
            still_missed += 1

    # The same split after augmentation, so the line can say 12 -> 9, not 23 -> 20.
    aug_descriptive = 0
    for mutant in after.mutants:
        if mutant.cls == SURVIVED_UNGUARDED and descriptive_keys & set(mutant.touches):
            aug_descriptive += 1
    actionable_after = (
        aug_summary["classes"].get(SURVIVED_UNGUARDED, 0) - aug_descriptive
    )

    # Pair trials by id: the deck is identical, so any drift is a real bug.
    before_by_id = {m.id: m for m in before.mutants}
    unpaired = [
        m.id
        for m in after.mutants
        if m.id not in before_by_id
        or before_by_id[m.id].touches != m.touches
        or before_by_id[m.id].spec != m.spec
    ]

    return {
        "growth": growth,
        "before": {
            "graph_killed": base_graph,
            "semantic": base_summary["semantic"],
            "kill_rate_graph": round(base_graph / semantic, 4),
            "unguarded": base_summary["classes"].get(SURVIVED_UNGUARDED, 0),
            "equivalent_false_alarm": base_summary["classes"].get(
                "EQUIVALENT_FALSE_ALARM", 0
            ),
            "classes": base_summary["classes"],
            "checks": len(before.suite),
        },
        "after": {
            "graph_killed": aug_graph,
            "semantic": aug_summary["semantic"],
            "kill_rate_graph": round(aug_graph / semantic, 4),
            "unguarded": aug_summary["classes"].get(SURVIVED_UNGUARDED, 0),
            "equivalent_false_alarm": aug_summary["classes"].get(
                "EQUIVALENT_FALSE_ALARM", 0
            ),
            "classes": aug_summary["classes"],
            "checks": len(after.suite),
        },
        "equivalent_controls": equivalent_total,
        "unguarded_before": base_summary["classes"].get(SURVIVED_UNGUARDED, 0),
        "blind_spots_before": actionable_before,
        "blind_spots_after": actionable_after,
        "descriptive_before": descriptive_before,
        "descriptive_after": aug_descriptive,
        "unguarded_killed": killed_from_unguarded,
        "unguarded_still_missed": still_missed,
        "unguarded_transitions": dict(sorted(transitions.items())),
        "false_alarms_after": false_alarms,
        "new_false_alarms": new_false_alarms,
        "unpaired_trials": unpaired,
        "mutants": len(after.mutants),
        "source_hash_before": before.store_hash,
        "source_hash_after": after.store_hash,
        "median_ms_before": before.median_ms(),
        "median_ms_after": after.median_ms(),
    }


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def _commit(
    out_path: str,
    augmented: dict,
    ledger_path: str,
    kept: list[dict],
    html_path: str | None,
    stream,
    html_after: dict | None = None,
    annotated_path: str | None = None,
) -> None:
    """Write the augmented suite, record the proposals, annotate the report.

    Deliberately last: ``--verify`` can fail the run (exit 4), and a failed
    verification must not leave a checks file behind that a reader might adopt,
    nor ledger nodes claiming proposals that were never justified.
    """
    with open(out_path, "x", encoding="utf-8") as fh:
        json.dump(augmented, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    write_suggestions_to_ledger(ledger_path, kept, run_id="suggest")
    if html_path and annotated_path:
        # Two files, two meanings: `--html` stays exactly as `run` wrote it, and the
        # annotated copy is the "after". Annotating both would publish two identical
        # pages under a before/after heading, which would be a lie about the diff.
        import shutil

        shutil.copyfile(html_path, annotated_path)
        _refresh_html(annotated_path, ledger_path, kept, stream, html_after)
    elif html_path:
        _refresh_html(html_path, ledger_path, kept, stream, html_after)


def _refresh_html(
    html_path: str,
    ledger_path: str,
    proposals: list[dict],
    stream,
    after: dict | None = None,
) -> None:
    """Re-render an existing HTML report so its map shows the proposals.

    ``mutagraph run`` writes the report before any suggestion exists, so the
    annotations can only appear on a second render. The campaign is rebuilt
    **from the ledger**, not re-run: the ledger is the persisted record of the
    run, so the re-render cannot invent numbers that were never measured.
    """
    from .ledger import campaign_from_ledger
    from .report import build_report, write_html_report

    if not proposals:
        return
    if not os.path.isfile(html_path):
        print(
            f"note: {html_path} does not exist yet; pass the same --html to "
            "`mutagraph run`, then re-run suggest",
            file=sys.stderr,
        )
        return
    try:
        campaign = campaign_from_ledger(ledger_path)
    except Exception as exc:  # noqa: BLE001 - the report is a nicety, not the product
        print(f"note: could not rebuild the run from {ledger_path}: {exc}", file=sys.stderr)
        return
    if not campaign.mutants:
        print(
            "note: the ledger holds no mutants; not annotating the report",
            file=sys.stderr,
        )
        return
    report = build_report(campaign)
    write_html_report(html_path, campaign, report, proposals, after=after)
    # stdout belongs to the document in --json mode, so a progress note must go to
    # stderr or it corrupts the JSON a caller is piping into jq.
    print(
        f"annotated {os.path.abspath(html_path)}",
        file=sys.stderr if stream is sys.stdout else stream,
    )


def _verify_specs(
    store_path: str, spec_path: str | None, seed: int | None, n: int | None
) -> list[dict]:
    """Resolve and validate the deck for ``--verify``.

    With ``--spec`` the specs are read and then *tried* against a throwaway clone:
    a deck is written for one store's ids, and pairing it with another fails on
    an operation the new store cannot satisfy. Trial-applying every spec here
    turns that into one clear line instead of a traceback from the replay, before
    anything is written.
    """
    if spec_path is not None:
        if not os.path.isfile(spec_path):
            raise SuggestionError(f"spec file not found: {spec_path}")
        specs = load_specs(spec_path)
        _trial_apply(store_path, specs)
        return specs

    from .generate import generate_specs
    from .ops import graph_index

    if not n:
        raise SuggestionError("--verify with --seed needs --n")
    with store_mod.open_read_only(store_path) as conn:
        index = graph_index(conn)
    return generate_specs(index, seed=int(seed), n=int(n))


def _trial_apply(store_path: str, specs: list[dict], limit: int = 40) -> None:
    """Apply the first few specs to a throwaway clone; raise SpecError on trouble.

    Each spec gets its own transaction and is rolled back immediately, exactly as
    the runner does. Applying them cumulatively would be wrong: a deck is a set of
    independent single corruptions, so an earlier DEL_REL would make a later spec
    on the same element look invalid.

    Clamped so a large deck is still cheap: a mismatched deck fails in the first
    handful of operations, and the point is a good error message, not coverage.
    """
    with store_mod.working_copy(store_path) as clone:
        with relate.connect(clone) as conn:
            for spec in specs[:limit]:
                conn.autocommit = False
                try:
                    apply_mutation(conn, spec)
                finally:
                    conn.rollback()
                    conn.autocommit = True


def two_fold_holdout(
    store_path: str, checks_path: str, specs: list[dict], *, progress=None
) -> dict:
    """Mine from one half of the mutant ids, score on the other, pool both folds.

    This is the honest answer to "does it generalise, or does it memorise the
    mutants it learned from?" -- and it is *not* held-out seeds or a new graph:
    both folds share the clean store, and two distinct ids can describe the same
    edit. Say that when quoting the number.

    The split is the high bit of ``sha256(mutant id)``, so it is stable, unrelated
    to the generator's own ordering, and reproducible without storing a fold file.
    """
    import hashlib

    checks = load_json(checks_path)
    base = execute_campaign(
        store_path=store_path, checks_path=checks_path, specs=specs, run_id="folds-base"
    )
    # Graph kills are counted against the *augmented* suite, so a proposed rule
    # counts as a graph rule -- which is the whole point of measuring after.
    base_graph_ids = {c.id for c in base.suite if c.suite == "graph"}

    def fold_of(spec_id: str) -> int:
        return hashlib.sha256(spec_id.encode("utf-8")).digest()[0] >> 7

    base_by_id = {m.id: m for m in base.mutants}
    folds: list[dict] = []
    pooled = {"before": 0, "after": 0, "semantic": 0}
    for held in (0, 1):
        mine = [
            {
                "id": mid,
                "class": m.cls,
                "op": m.op,
                "touches": m.touches,
            }
            for mid, m in base_by_id.items()
            if fold_of(mid) != held
        ]
        hold = [spec for spec in specs if fold_of(spec["id"]) == held]
        if progress:
            progress(held, len(mine), len(hold))
        augmented, _ = synthesize_proposals(store_path, checks, report={"mutants": mine})
        aug_path_checks = augmented
        after = execute_campaign(
            store_path=store_path,
            checks_path=_write_temp_checks(aug_path_checks),
            specs=hold,
            run_id=f"folds-held{held}",
        )

        after_graph_ids = {c.id for c in after.suite if c.suite == "graph"}

        def stat(mutants, graph_ids) -> dict:
            semantic = [m for m in mutants if not m.equivalent]
            return {
                "graph_killed": sum(
                    1 for m in semantic if set(m.killed_by) & graph_ids
                ),
                "semantic": len(semantic),
                "survived_unguarded": sum(
                    1 for m in mutants if m.cls == "SURVIVED_UNGUARDED"
                ),
                "control_false_alarms": sum(
                    1 for m in mutants if m.cls == "EQUIVALENT_FALSE_ALARM"
                ),
            }

        before = stat([base_by_id[s["id"]] for s in hold], base_graph_ids)
        after_stats = stat(after.mutants, after_graph_ids)
        folds.append({"heldout_fold": held, "before": before, "after": after_stats})
        for key in ("graph_killed", "semantic"):
            pooled["before" if key == "graph_killed" else "semantic"] += before[key]
        pooled["after"] += after_stats["graph_killed"]

    return {
        "scope": (
            "Two-fold holdout of mutant ids on one clean graph; not a new graph "
            "and not held-out seeds."
        ),
        "split": "high bit of sha256(utf-8 mutant id)",
        "folds": folds,
        "pooled": {
            "before": pooled["before"],
            "after": pooled["after"],
            "semantic": pooled["semantic"],
            "rate_before": round(pooled["before"] / (pooled["semantic"] or 1), 4),
            "rate_after": round(pooled["after"] / (pooled["semantic"] or 1), 4),
        },
    }


def _domain_of(document: dict) -> str | None:
    """The growth-scenario domain for a checks document, or None.

    Chosen by the check ids the suite contains rather than by the store path: a store
    can be anywhere, but a suite that names ``Belief``/``Agent`` is the agent-memory
    domain and one that names ``Machine``/``Procedure`` is the plant.
    """
    text = json.dumps(document, sort_keys=True)
    if '"G1-coverage"' in text or "Machine" in text:
        if "Belief" in text or "Agent" in text:
            return "agent_memory"
        return "loto"
    if "Belief" in text or "Agent" in text:
        return "agent_memory"
    return None


def load_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_temp_checks(document: dict) -> str:
    import tempfile

    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8"
    )
    with handle as fh:
        json.dump(document, fh)
    return handle.name


def _survivor_weights(ledger_path: str) -> dict[str, int]:
    """Footprint key -> weight for ``--max-rules``, from the ledger.

    Weight is the number of survivors on the footprint, and a footprint the suite
    declares ``descriptive`` weighs nothing: the author has said no rule should
    read it, so a proposal that only guards it cannot be scored as a catch and
    should not take a slot from one that can. Without this, a 12-rule budget
    spends half its slots on profile rules over clause text and file titles and
    the measured kill rate does not move at all.
    """
    # Unguarded survivors only: a guarded survivor is already read by some check,
    # so a new rule on that footprint usually re-detects something the suite
    # already catches and the headline number does not move. Measured on the
    # quickstart deck, weighting by all survivors left the 6-rule kill rate at
    # 55.45% (unchanged); weighting by the unguarded ones is what a budget for
    # "close the gaps" actually means.
    with relate.connect(str(ledger_path), read_only=True) as conn:
        rows = conn.execute(
            "MATCH (m:Mutant)-[:TOUCHES]->(f:Footprint) "
            "WHERE m.class = 'SURVIVED_UNGUARDED' "
            "RETURN f.key AS key, count(m) AS n"
        ).fetchall()
        seen = conn.execute(
            "MATCH (m:Mutant)-[:TOUCHES]->(f:Footprint) "
            "WHERE m.class STARTS WITH 'SURVIVED' "
            "RETURN f.key AS key, count(m) AS n"
        ).fetchall()
    unguarded = {row["key"]: int(row["n"]) for row in rows}
    # Footprints with only guarded survivors keep a small weight, so a large
    # budget can still use them as tie-breakers.
    return {
        row["key"]: unguarded.get(row["key"], 0) * 100 + int(row["n"]) // 10
        for row in seen
    }


def _actionable(weights: dict[str, int], descriptive: set[str]) -> dict[str, int]:
    """Drop the declared-descriptive footprints from the selection weights."""
    return {
        key: (0 if key in descriptive else value)
        for key, value in weights.items()
    }


def _emit_table(proposals: list[dict], stream, wide: bool = False) -> None:
    if not proposals:
        print("no proposals: the ledger shows no survivor footprints to guard", file=stream)
        return
    if wide:
        # One block per rule, untruncated. The table is for scanning; this is for
        # reading or copying a rule out, and the review asked for it because the
        # table's ellipsis hid the part that matters.
        for proposal in proposals:
            print(f"{proposal['id']}", file=stream)
            print(f"  guards  {', '.join(proposal['guards']) or '—'}", file=stream)
            print(f"  family  {proposal['family']}", file=stream)
            print(f"  reads   {', '.join(proposal['reads'])}", file=stream)
            print("  cypher  " + proposal["cypher"].replace("\n", "\n          "), file=stream)
            print("", file=stream)
        return
    widths = (38, 26)
    header = f"{'new check id':<{widths[0]}} {'guards':<{widths[1]}} cypher"
    print(header, file=stream)
    print("-" * (widths[0] + widths[1] + 40), file=stream)
    for proposal in proposals:
        guards = ", ".join(proposal["guards"]) or "—"
        if len(guards) > widths[1] - 1:
            guards = guards[: widths[1] - 2] + "…"
        cypher = " ".join(proposal["cypher"].split())
        if len(cypher) > 72:
            cypher = cypher[:69] + "…"
        print(f"{proposal['id']:<{widths[0]}} {guards:<{widths[1]}} {cypher}", file=stream)


def run_suggest(
    *,
    store_path: str,
    checks_path: str,
    ledger_path: str,
    out_path: str,
    max_rules: int | None = None,
    html_path: str | None = None,
    html_after_path: str | None = None,
    spec_path: str | None = None,
    seed: int | None = None,
    n: int | None = None,
    as_json: bool = False,
    wide: bool = False,
    stream=None,
) -> int:
    """Implement ``mutagraph suggest``. Returns a process exit code."""
    stream = stream or sys.stdout

    if not os.path.isfile(store_path):
        raise SuggestionError(f"store not found: {store_path}")
    if not os.path.isfile(checks_path):
        raise SuggestionError(f"checks file not found: {checks_path}")
    if html_after_path and not html_path:
        raise SuggestionError(
            "--html-after writes the annotated copy of the page given to --html; pass both"
        )
    if not os.path.isdir(ledger_path):
        raise SuggestionError(
            f"ledger not found: {ledger_path} (run `mutagraph run --ledger …` first)"
        )
    if os.path.exists(out_path):
        # Refusing to overwrite is the whole safety property: the output is a
        # suite a team may copy into CI, so silently replacing it is a footgun.
        raise SuggestionError(
            f"refusing to overwrite existing file: {out_path} (choose a new path)"
        )
    if not os.path.isdir(os.path.dirname(os.path.abspath(out_path))):
        raise SuggestionError(
            f"output directory does not exist: {os.path.dirname(os.path.abspath(out_path))}"
        )

    with open(checks_path, "r", encoding="utf-8") as fh:
        checks = json.load(fh)

    # Validate the deck against this store before doing any work. A deck carries
    # uids and rids from the store it was generated from, so pairing it with a
    # different store fails part-way through a replay; failing here keeps the
    # message one line and leaves no half-written artifacts behind.
    if spec_path is not None or seed is not None:
        try:
            _verify_specs(store_path, spec_path, seed, n)
        except SpecError as exc:
            raise SuggestionError(
                f"--verify could not apply the deck to this store: {exc} "
                "(a deck carries ids from the store it was generated from; "
                "use --seed/--n to make one for this store)"
            ) from None

    try:
        augmented, proposals = synthesize_proposals(
            store_path, checks, ledger=ledger_path
        )
    except ValueError as exc:
        raise SuggestionError(str(exc)) from exc
    except relate.Error as exc:
        raise SuggestionError(f"the ledger could not be read: {exc}") from exc

    # Weight each footprint by the number of survivors on it, so a short rule
    # list covers what actually leaked rather than what merely looks broad.
    weights = _survivor_weights(ledger_path)
    descriptive = set(checks.get("descriptive") or [])
    kept = select_proposals(proposals, max_rules, _actionable(weights, descriptive))
    if len(kept) != len(proposals):
        augmented = prune_checks(augmented, {p["id"] for p in kept}, proposals)

    if proposals and not any(proposal["guards"] for proposal in proposals):
        # A proposal that guards no survivor footprint cannot be justified by
        # the evidence it came from; better to say so than to ship rules. In
        # --json mode this goes to stderr so stdout stays parseable.
        print(
            "note: no proposal maps to a declared footprint; nothing to add",
            file=sys.stderr if as_json else stream,
        )

    families: dict[str, int] = {}
    for proposal in kept:
        families[proposal["family"]] = families.get(proposal["family"], 0) + 1

    document = {
        "out": os.path.abspath(out_path),
        "added": len(kept),
        "proposed": len(proposals),
        "checks_before": len(checks["checks"]),
        "checks_after": len(augmented["checks"]),
        "families": dict(sorted(families.items())),
        "proposals": [
            {
                "id": p["id"],
                "family": p["family"],
                "guards": p["guards"],
                "reads": p["reads"],
            }
            for p in kept
        ],
    }
    if not as_json:
        print(
            f"{len(kept)} new check(s) from {len(proposals)} proposal(s) · "
            f"{len(checks['checks'])} → {len(augmented['checks'])} checks · "
            f"wrote {os.path.abspath(out_path)}",
            file=stream,
        )
        if families:
            print(
                "families: "
                + ", ".join(f"{name}={count}" for name, count in sorted(families.items())),
                file=stream,
            )
        _emit_table(kept, stream, wide)

    if spec_path is None and seed is None:
        _commit(out_path, augmented, ledger_path, kept, html_path, stream)
        if as_json:
            print(json.dumps(document, indent=1, sort_keys=True), file=stream)
        return EXIT_OK

    # ---- verification -----------------------------------------------------
    specs = _verify_specs(store_path, spec_path, seed, n)
    if not specs:
        raise SuggestionError("no mutants to verify with (empty deck)")

    result = verify_lift(store_path, checks_path, augmented, specs)

    if result["unpaired_trials"]:
        raise SuggestionError(
            "the two replay passes did not pair up: "
            + ", ".join(result["unpaired_trials"][:5])
        )
    if result["source_hash_before"] != result["source_hash_after"]:
        raise SuggestionError("the source store changed during verification")

    before, after = result["before"], result["after"]
    # A summary-shaped view of the after-state, so the report renderer can show
    # before -> after without knowing anything about `suggest`.
    after_summary = {
        **after,
        "classes": after.get("classes", {}),
        # The split, not the raw count: the report labels this tile and its verdict
        # "blind spots", so handing it the unguarded total would put 20 where the
        # CLI says 9 -- exactly the two-meanings bug this release is fixing.
        "unguarded_actionable": result["blind_spots_after"],
        "survived_unguarded": after.get("unguarded", 0),
        "survived_descriptive": result["descriptive_after"],
    }
    if as_json:
        # Emitted after the gate below; kept here as a single document so
        # `mutagraph suggest --json | jq` never sees two JSON objects.
        document["verify"] = result
    else:
        print("", file=stream)
        print(
            f"verify  graph kill {before['graph_killed']}/{before['semantic']} "
            f"({before['kill_rate_graph'] * 100:.2f}%) "
            f"→ {after['graph_killed']}/{after['semantic']} "
            f"({after['kill_rate_graph'] * 100:.2f}%)",
            file=stream,
        )
        before_spots = result["blind_spots_before"]
        after_spots = result["blind_spots_after"]
        if before_spots or result["descriptive_before"]:
            # "Blind spot" = actionable unguarded, the same number `run` and the
            # HTML report print. Descriptive survivors are named separately so the
            # word never means two things.
            landed = result["unguarded_transitions"]
            parts = []
            if landed.get("KILLED"):
                parts.append(f"caught {landed['KILLED']}")
            if landed.get("SURVIVED_GUARDED"):
                parts.append(f"{landed['SURVIVED_GUARDED']} now read but still missed")
            if landed.get("SURVIVED_UNGUARDED"):
                parts.append(f"{landed['SURVIVED_UNGUARDED']} still unread")
            line = (
                f"        blind spots {before_spots} → {after_spots}: "
                + " · ".join(parts)
            )
            if result["descriptive_before"]:
                line += (
                    f" (plus {result['descriptive_before']} descriptive, "
                    "intentionally unread, not targeted)"
                )
            print(line, file=stream)
        elif result["unguarded_before"]:
            print(
                f"        unguarded {before['unguarded']} → {after['unguarded']}",
                file=stream,
            )
        print(
            f"        equivalent false alarms {result['false_alarms_after']}/"
            f"{result['equivalent_controls']} · "
            f"median {result['median_ms_before']:.2f} → "
            f"{result['median_ms_after']:.2f} ms/mutant",
            file=stream,
        )
        growth = result.get("growth") or {}
        if growth.get("scenarios"):
            families = ", ".join(growth.get("snapshot_families") or []) or "none"
            print(
                f"        legitimate-change false alarms {growth['false_alarms']}/"
                f"{growth['checks']} augmented checks over "
                f"{growth['scenarios']} valid growth scenarios "
                f"(families that fired: {families})",
                file=stream,
            )
            # Name the failure mode plainly: these are snapshot rules, and a reader
            # who adopts them without review will get paged on a good day.
            print(
                "        ↑ those families encode today's counts/degrees; review them "
                "before adopting (see README 'snapshot rules')",
                file=stream,
            )
        elif growth.get("note"):
            print(
                f"        legitimate-change control: {growth['note']}",
                file=stream,
            )
    # The gate is on the after-state, per the command contract: a suite that
    # fires on a change that changed nothing is not trustworthy, whether the
    # offending check is old or new. The split below says which, because the
    # fix differs: a new one is overfitted mining, an old one is a pre-existing
    # false positive that the proposals merely failed to cure.
    if result["false_alarms_after"]:
        introduced = result["new_false_alarms"]
        if introduced:
            detail = (
                f"{introduced} of them introduced by the new checks — "
                "the proposals are overfitted, not useful"
            )
        else:
            detail = (
                "all of them pre-existing in the original suite — fix that check "
                "before adopting the augmented suite"
            )
        print(
            f"suggest: {result['false_alarms_after']}/"
            f"{result['equivalent_controls']} equivalent control(s) changed a result "
            f"after augmentation; {detail}",
            file=sys.stderr,
        )
        return EXIT_FALSE_ALARM

    _commit(
        out_path,
        augmented,
        ledger_path,
        kept,
        html_path,
        stream,
        after_summary,
        html_after_path,
    )
    if as_json:
        print(json.dumps(document, indent=1, sort_keys=True), file=stream)
    return EXIT_OK
