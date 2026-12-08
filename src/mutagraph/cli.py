"""``mutagraph`` command line (docs/spec.md §3).

Each verb is usable from a shell script or a CI job, and none of them needs the
``relate`` CLI: stores are built and copied through the pinned Python engine
(``relate-db==1.5.0``), so a newer CLI on ``PATH`` cannot change behaviour. The
CLI stays useful for exploration and for ``relate serve --mcp``.

::

    mutagraph build-demo --domain loto|agent_memory --store S.rl [--spec DECK]
    mutagraph run       --store S --checks C (--spec F | --seed N --n M)
                        --ledger DIR --report JSON [--html HTML]
    mutagraph survivors --ledger DIR [--unguarded] [--json]
    mutagraph explain   --ledger DIR --mutant ID
    mutagraph suggest   --store S.rl --checks C.json --ledger DIR --out NEW.json
                        [--max-rules K] [--verify (--spec DECK | --seed N --n N)] [--json]
    mutagraph lint-checks CHECKS.json [--store S.rl] [--json]
    mutagraph annotate  --store S.rl --out S2.rl
    mutagraph folds     --store S.rl --checks C.json --spec DECK.jsonl [--json]

Exit codes: 0 success, 2 bad usage or invalid input, 3 the store/ledger could
not be read, 4 the check suite is broken on the clean graph (``run``) or an
equivalent control fires after augmentation (``suggest --verify``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence

from . import __version__
from .classify import CLASSES, CheckError

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_STORE = 3
EXIT_SUITE = 4


def _err(message: str) -> None:
    print(f"mutagraph: {message}", file=sys.stderr)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _new_run_id() -> str:
    """A run id from the clock and a random suffix.

    ``SOURCE_DATE_EPOCH`` and ``MUTAGRAPH_RUN_ID`` both make it reproducible, which is
    what a committed sample ledger or a byte-comparison test needs; without them the id
    is unique per run and the ledger differs by this field alone.
    """
    import datetime as _dt
    import os
    import uuid

    fixed = os.environ.get("MUTAGRAPH_RUN_ID")
    if fixed:
        return fixed
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        moment = _dt.datetime.fromtimestamp(int(epoch), _dt.UTC)
    else:
        moment = _dt.datetime.now(_dt.UTC)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    suffix = "000000" if epoch else uuid.uuid4().hex[:6]
    return f"run-{stamp}-{suffix}"


def cmd_run(args: argparse.Namespace) -> int:
    from .ledger import LedgerError, write_ledger
    from .ops import SpecError, graph_index
    from .report import build_report, write_html_report, write_json_report
    from .runner import execute_campaign, load_specs
    from .store import StoreError

    if bool(args.spec) == bool(args.seed is not None):
        _err("give exactly one of --spec FILE or --seed N (with --n M)")
        return EXIT_USAGE
    if args.seed is not None and not args.n:
        _err("--seed needs --n (how many mutants to generate)")
        return EXIT_USAGE
    if not os.path.isfile(args.store):
        _err(f"store not found: {args.store}")
        return EXIT_STORE
    if not os.path.isfile(args.checks):
        _err(f"checks file not found: {args.checks}")
        return EXIT_STORE

    try:
        if args.spec:
            if not os.path.isfile(args.spec):
                _err(f"spec file not found: {args.spec}")
                return EXIT_USAGE
            specs = load_specs(args.spec)
        else:
            # Generate from the store's own shape, read-only, then apply the
            # usual campaign path so both input modes are judged identically.
            from .generate import generate_specs
            from .store import open_read_only

            with open_read_only(args.store) as ro:
                index = graph_index(ro)
            specs = generate_specs(index, seed=args.seed, n=args.n)
    except (SpecError, CheckError) as exc:
        _err(str(exc))
        return EXIT_USAGE
    except StoreError as exc:
        _err(str(exc))
        return EXIT_STORE

    if not specs:
        _err("no mutants to run (empty spec file or --n 0)")
        return EXIT_USAGE

    run_id = args.run_id or _new_run_id()
    try:
        campaign = execute_campaign(
            store_path=args.store,
            checks_path=args.checks,
            specs=specs,
            run_id=run_id,
            ledger_path=args.ledger,
            report_path=args.report,
            html_path=args.html,
        )
    except CheckError as exc:
        _err(str(exc))
        return EXIT_SUITE
    except (StoreError, SpecError) as exc:
        _err(str(exc))
        return EXIT_STORE

    report = build_report(campaign)
    write_json_report(args.report, report)

    try:
        write_ledger(args.ledger, campaign)
    except LedgerError as exc:
        _err(str(exc))
        return EXIT_STORE

    if args.html:
        write_html_report(args.html, campaign, report)

    summary = report["summary"]
    median = campaign.median_ms()
    # Say the split, not just the total: the HTML report leads with the
    # actionable number, and a reader who sees 23 in the terminal and 12 in the
    # browser should not have to work out why.
    unguarded = summary.get(
        "survived_unguarded", summary["classes"].get("SURVIVED_UNGUARDED", 0)
    )
    descriptive = summary.get("survived_descriptive", 0)
    blind = summary.get("unguarded_actionable", unguarded - descriptive)
    detail = f"{blind} blind" + (f" · {descriptive} descriptive" if descriptive else "")
    print(
        f"{summary['mutants']} mutants · {summary['semantic']} semantic · "
        f"graph kill {summary['kill_rate_graph'] * 100:.1f}% · "
        f"naive kill {summary['kill_rate_naive'] * 100:.1f}% · "
        f"{unguarded} unguarded ({detail}) · "
        f"median {median:.2f} ms/mutant"
    )
    print(f"report  {os.path.abspath(args.report)}")
    print(f"ledger  {os.path.abspath(args.ledger)}")
    if args.html:
        print(f"html    {os.path.abspath(args.html)}")
    if not args.quiet:
        for cls in CLASSES:
            if cls in summary["classes"]:
                print(f"  {cls:24s} {summary['classes'][cls]:4d}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# survivors / explain
# ---------------------------------------------------------------------------


def _open_ledger_or_fail(path: str):
    from .ledger import LedgerError, open_ledger

    try:
        return open_ledger(path)
    except LedgerError as exc:
        _err(str(exc))
        return None


def _gap_suggestion(touches: Sequence[str]) -> str:
    """A deterministic next step, no LLM needed (§6)."""
    if not touches:
        return "no footprint recorded — inspect the spec"
    keys = ", ".join(touches)
    if len(touches) == 1 and touches[0].startswith("R:"):
        rel = touches[0][2:]
        return (
            f"add a check that MATCHes (:{rel}) and returns a uid for each violated row, "
            f"then declare \"R:{rel}\" in its reads"
        )
    if len(touches) == 1 and touches[0].startswith(("P:", "RP:")):
        return f"add a check that constrains {keys} and declares it in reads"
    return f"add a check that reads {keys} and returns the offending uid"


def cmd_survivors(args: argparse.Namespace) -> int:
    from .ledger import survivor_rows, unguarded_count

    conn = _open_ledger_or_fail(args.ledger)
    if conn is None:
        return EXIT_STORE
    try:
        everything = survivor_rows(conn)
        rows = (
            [r for r in everything if not r["readers"] and not r.get("descriptive")]
            if args.unguarded
            else everything
        )
        blind = sum(1 for r in everything if not r["readers"] and not r.get("descriptive"))
        descriptive_count = sum(1 for r in everything if r.get("descriptive"))
        raw_unguarded = unguarded_count(conn)
    finally:
        conn.close()

    if args.json:
        print(
            json.dumps(
                {
                    # Kept for compatibility: the raw SURVIVED_UNGUARDED count.
                    "unguarded": raw_unguarded,
                    "blind_spots": blind,
                    "descriptive": descriptive_count,
                    "survivors": rows,
                },
                indent=1,
                sort_keys=True,
            )
        )
        return EXIT_OK

    if not rows:
        print("no survivors")
        return EXIT_OK

    if descriptive_count:
        print(
            f"{len(rows)} survivor(s) · {blind} blind spot(s) "
            f"· {descriptive_count} descriptive · {raw_unguarded} unguarded in total"
        )
    else:
        print(f"{len(rows)} survivor(s) · {blind} unguarded")
    print(f"{'id':<16} {'op':<14} {'class':<20} {'touches':<28} readers")
    for row in rows:
        readers = ", ".join(row["readers"]) or "—"
        print(
            f"{row['id']:<16} {row['op']:<14} {row['class']:<20} "
            f"{', '.join(row['touches'])[:27]:<28} {readers}"
        )
    marked = [r for r in rows if r.get("descriptive")]
    if marked:
        print(
            f"\n{len(marked)} survivor(s) touch only footprints the suite declares "
            "descriptive (unread on purpose, not blind spots):"
        )
        for row in marked:
            print(f"  {row['id']:<16} {', '.join(row['touches'])}")

    blind_rows = [r for r in rows if not r["readers"] and not r.get("descriptive")]
    if blind_rows:
        gaps: dict[tuple[str, ...], list[str]] = {}
        for row in blind_rows:
            gaps.setdefault(tuple(row["touches"]), []).append(row["id"])
        print("\nsuggested footprint gaps:")
        for keys, ids in sorted(gaps.items()):
            print(f"  {', '.join(keys) or '(none)'}  [{len(ids)} mutant(s)]")
            print(f"    → {_gap_suggestion(keys)}")
    return EXIT_OK


def cmd_explain(args: argparse.Namespace) -> int:
    from .ledger import explain_mutant

    conn = _open_ledger_or_fail(args.ledger)
    if conn is None:
        return EXIT_STORE
    try:
        info = explain_mutant(conn, args.mutant)
    finally:
        conn.close()
    if info is None:
        _err(f"no mutant {args.mutant!r} in {args.ledger}")
        return EXIT_USAGE

    print(f"mutant   {info['id']}")
    print(f"op       {info['op']}")
    print(f"class    {info['class']}")
    print(f"target   {info['target'] or '—'}")
    print(f"touches  {', '.join(info['touches']) or '—'}")
    print(f"killed   {', '.join(info['killed_by']) or '—'}")
    print(f"readers  {', '.join(info['readers']) or 'none — no check reads this footprint'}")
    print("spec     " + json.dumps(info["spec"], sort_keys=True))

    if info["evidence"]:
        print("\nbefore/after (per check that noticed the change):")
        for item in sorted(info["evidence"], key=lambda e: e["check"]):
            before = item["before"]
            after = item["after"]
            print(f"  {item['check']}")
            print(f"    before  {_rows(before)}")
            print(f"    after   {_rows(after)}")
            for line in _row_diff(before, after):
                print(f"    {line}")
    elif info["class"].startswith("SURVIVED"):
        print("\nbefore/after: none — every check returned the same result, which is")
        print("              precisely why this mutant survived.")

    if not info["readers"] and info["class"] == "SURVIVED_UNGUARDED":
        print("hint     " + _gap_suggestion(info["touches"]))
    return EXIT_OK


def _rows(values: list[str], limit: int = 8) -> str:
    if not values:
        return "[]  (no rows — the check holds)"
    shown = ", ".join(values[:limit])
    more = "" if len(values) <= limit else f", +{len(values) - limit} more"
    return f"[{shown}{more}]"


def _row_diff(before: list[str], after: list[str]) -> list[str]:
    gone = [v for v in before if v not in after]
    added = [v for v in after if v not in before]
    lines = []
    if gone:
        lines.append(f"removed {', '.join(gone[:6])}" + (" …" if len(gone) > 6 else ""))
    if added:
        lines.append(f"added   {', '.join(added[:6])}" + (" …" if len(added) > 6 else ""))
    return lines


# ---------------------------------------------------------------------------
# build-demo
# ---------------------------------------------------------------------------

#: Where each example domain keeps its Cypher source, relative to the repo.
DEMO_DOMAINS = {
    "loto": "examples/loto/plant.cypher",
    "agent_memory": "examples/agent_memory/seed.cypher",
}


def _find_repo_root() -> str:
    """The checkout this package was imported from, or the CWD."""
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if os.path.isdir(os.path.join(here, "examples")):
        return here
    return os.getcwd()


def cmd_build_demo(args: argparse.Namespace) -> int:
    from .store import StoreError, build_store

    root = args.root or _find_repo_root()
    source = os.path.join(root, DEMO_DOMAINS[args.domain])
    if not os.path.isfile(source):
        _err(f"fixture not found: {source} (pass --root pointing at the checkout)")
        return EXIT_STORE
    try:
        with open(source, "r", encoding="utf-8") as fh:
            cypher = fh.read()
        # Built in-process: no `relate` CLI, so the store is written by the same
        # engine version that will later open it.
        build_store(args.store, cypher, overwrite=args.force)
    except StoreError as exc:
        _err(str(exc))
        return EXIT_USAGE
    except Exception as exc:  # noqa: BLE001 - surface the engine's message
        _err(f"could not build {args.store}: {type(exc).__name__}: {exc}")
        return EXIT_STORE

    import relate

    with relate.connect(args.store, read_only=True) as conn:
        nodes = conn.execute("MATCH (n) RETURN count(n) AS n").single()["n"]
        rels = conn.execute("MATCH ()-[r]->() RETURN count(r) AS n").single()["n"]
    print(
        f"built {args.store} — {nodes} nodes, {rels} relationships "
        f"(relate-db {relate.__version__}, no CLI)"
    )

    if args.spec:
        deck = os.path.join(root, "examples/agent_memory/mutants.jsonl")
        if not os.path.isfile(deck):
            _err(f"replay deck not found: {deck}")
            return EXIT_STORE
        if os.path.exists(args.spec):
            _err(f"refusing to overwrite existing deck: {args.spec}")
            return EXIT_USAGE
        with open(deck, "rb") as src, open(args.spec, "wb") as dst:
            dst.write(src.read())
        print(f"replay deck {args.spec}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# folds (two-fold holdout)
# ---------------------------------------------------------------------------


def cmd_folds(args: argparse.Namespace) -> int:
    from .runner import load_specs
    from .suggest import SuggestionError, two_fold_holdout

    if not os.path.isfile(args.store):
        _err(f"store not found: {args.store}")
        return EXIT_STORE
    if not os.path.isfile(args.checks):
        _err(f"checks file not found: {args.checks}")
        return EXIT_STORE
    if not os.path.isfile(args.spec):
        _err(f"spec file not found: {args.spec}")
        return EXIT_STORE
    try:
        specs = load_specs(args.spec)
    except Exception as exc:  # noqa: BLE001 - classified by main()
        _err(str(exc))
        return EXIT_USAGE
    if not specs:
        _err("the deck is empty")
        return EXIT_USAGE

    try:
        result = two_fold_holdout(args.store, args.checks, specs)
    except SuggestionError as exc:
        _err(str(exc))
        return EXIT_USAGE

    if args.json:
        print(json.dumps(result, indent=1, sort_keys=True))
        return EXIT_OK

    for fold in result["folds"]:
        before, after = fold["before"], fold["after"]
        print(
            f"fold {fold['heldout_fold']}: {before['graph_killed']}/"
            f"{before['semantic']} → {after['graph_killed']}/{after['semantic']} "
            f"graph kills · unguarded {before['survived_unguarded']} → "
            f"{after['survived_unguarded']} · false alarms "
            f"{after['control_false_alarms']}"
        )
    pooled = result["pooled"]
    print(
        f"\npooled held-out: {pooled['before']} → {pooled['after']} of "
        f"{pooled['semantic']} semantic ({pooled['rate_before'] * 100:.2f}% → "
        f"{pooled['rate_after'] * 100:.2f}%)"
    )
    print(f"scope: {result['scope']}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# annotate
# ---------------------------------------------------------------------------


def cmd_annotate(args: argparse.Namespace) -> int:
    """Copy a store to a new path, adding the ``uid``/``rid`` keys mutants need."""
    from .store import StoreError

    if not os.path.isfile(args.store):
        _err(f"store not found: {args.store}")
        return EXIT_STORE
    if os.path.exists(args.out):
        _err(f"refusing to overwrite existing store: {args.out} (choose a new path)")
        return EXIT_USAGE

    # Copy *by engine clone*, not copy_store: copy_store rebuilds relationships
    # by matching endpoints on `uid`, which is exactly the key that may be
    # missing here. A byte copy preserves the graph, so the ids can be added
    # afterwards without needing an id to hang them on.
    try:
        _clone_bytes(args.store, args.out)
    except StoreError as exc:
        _err(str(exc))
        return EXIT_STORE

    # Assign by insertion order, which `id()` reflects and which is stable for a
    # given file. Existing values are never touched, so this is safe to re-run on
    # a store that is already partly annotated.
    import relate

    report: dict[str, int] = {}
    conn = relate.connect(args.out)
    try:
        conn.autocommit = False
        before_nodes = conn.execute(
            "MATCH (n) RETURN count(n) AS n"
        ).single()["n"]
        before_rels = conn.execute(
            "MATCH ()-[r]->() RETURN count(r) AS n"
        ).single()["n"]
        missing_nodes = conn.execute(
            "MATCH (n) WHERE n.uid IS NULL RETURN count(n) AS n"
        ).single()["n"]
        missing_rels = conn.execute(
            "MATCH ()-[r]->() WHERE r.rid IS NULL RETURN count(r) AS n"
        ).single()["n"]
        if missing_nodes:
            conn.execute(
                "MATCH (n) WHERE n.uid IS NULL WITH n ORDER BY id(n) "
                "WITH collect(n) AS ns UNWIND range(0, size(ns) - 1) AS i "
                "WITH ns[i] AS n, i SET n.uid = 'n' + toString(i + 1)"
            )
        if missing_rels:
            conn.execute(
                "MATCH ()-[r]->() WHERE r.rid IS NULL WITH r ORDER BY id(r) "
                "WITH collect(r) AS rs UNWIND range(0, size(rs) - 1) AS i "
                "WITH rs[i] AS r, i SET r.rid = 'r' + toString(i + 1)"
            )
        # Uniqueness is what the mutation operators assume; check rather than
        # promise. A pre-existing duplicate is a real problem the user must see.
        dup_nodes = conn.execute(
            "MATCH (n) WITH n.uid AS u, count(*) AS c WHERE c > 1 "
            "RETURN count(*) AS n"
        ).single()["n"]
        dup_rels = conn.execute(
            "MATCH ()-[r]->() WITH r.rid AS r, count(*) AS c WHERE c > 1 "
            "RETURN count(*) AS n"
        ).single()["n"]
        conn.commit()
        report = {
            "nodes": before_nodes,
            "relationships": before_rels,
            "added_uid": missing_nodes,
            "added_rid": missing_rels,
            "duplicate_uid": dup_nodes,
            "duplicate_rid": dup_rels,
        }
    finally:
        conn.close()

    print(
        f"annotated {args.out} — {report['nodes']} nodes "
        f"(+{report['added_uid']} uid), {report['relationships']} relationships "
        f"(+{report['added_rid']} rid)"
    )
    if report["duplicate_uid"] or report["duplicate_rid"]:
        _err(
            f"still not unique: {report['duplicate_uid']} duplicated uid(s), "
            f"{report['duplicate_rid']} duplicated rid(s) — fix those before running"
        )
        return EXIT_SUITE
    return EXIT_OK


def _clone_bytes(src: str, dest: str) -> None:
    """Copy a store file-for-file, so a graph without `uid` survives intact."""
    import shutil

    from .store import StoreError

    src = os.path.abspath(src)
    dest = os.path.abspath(dest)
    if not os.path.exists(src):
        raise StoreError(f"store not found: {src}")
    if os.path.exists(dest):
        raise StoreError(f"clone destination already exists: {dest}")
    try:
        shutil.copyfile(src, dest)
    except OSError as exc:
        raise StoreError(f"could not copy {src} -> {dest}: {exc}") from exc


# ---------------------------------------------------------------------------
# lint-checks
# ---------------------------------------------------------------------------


def cmd_lint(args: argparse.Namespace) -> int:
    from .lint import format_issues, lint_checks_file

    if not os.path.isfile(args.checks):
        _err(f"checks file not found: {args.checks}")
        return EXIT_STORE

    store_keys = None
    if args.store:
        if not os.path.isfile(args.store):
            _err(f"store not found: {args.store}")
            return EXIT_STORE
        from .store import open_read_only
        from .synth import Graph

        with open_read_only(args.store) as conn:
            store_keys = _store_footprints(Graph(conn))

    try:
        issues = lint_checks_file(args.checks, store_keys=store_keys)
    except (ValueError, OSError) as exc:
        _err(str(exc))
        return EXIT_USAGE

    if args.json:
        print(
            json.dumps(
                {
                    "checks": args.checks,
                    "issues": [
                        {
                            "check": issue.check_id,
                            "kind": issue.kind,
                            "footprint": issue.footprint,
                            "detail": issue.detail,
                        }
                        for issue in issues
                    ],
                },
                indent=1,
                sort_keys=True,
            )
        )
    else:
        print(format_issues(issues))

    # Non-zero when there are real mismatches, so this can gate a CI step.
    # `unused` is advisory and never fails the run.
    hard = [issue for issue in issues if issue.kind in ("missing", "unknown-store-key")]
    return EXIT_SUITE if hard else EXIT_OK


def _store_footprints(graph) -> set[str]:
    """Every footprint key the store actually has, for the typo check."""
    keys: set[str] = set()
    for label, ids in graph.cohorts.items():
        keys.add(f"L:{label}")
        for node in ids:
            for prop in graph.props[node]:
                keys.add(f"P:{label}.{prop}")
    for rel_type, edges in graph.edges.items():
        keys.add(f"R:{rel_type}")
        for edge in edges:
            for prop in edge.props:
                keys.add(f"RP:{rel_type}.{prop}")
    return keys


# ---------------------------------------------------------------------------
# suggest
# ---------------------------------------------------------------------------


def cmd_suggest(args: argparse.Namespace) -> int:
    from .suggest import EXIT_STORE, SuggestionError, run_suggest

    if args.verify:
        if bool(args.spec) == bool(args.seed is not None):
            _err("--verify needs exactly one of --spec DECK or --seed N (with --n M)")
            return EXIT_USAGE
        if args.seed is not None and not args.n:
            _err("--verify --seed needs --n")
            return EXIT_USAGE
    elif args.spec or args.seed is not None:
        _err("--spec/--seed only make sense with --verify")
        return EXIT_USAGE

    if args.max_rules is not None and args.max_rules < 0:
        _err("--max-rules must be >= 0")
        return EXIT_USAGE

    try:
        return run_suggest(
            store_path=args.store,
            checks_path=args.checks,
            ledger_path=args.ledger,
            out_path=args.out,
            max_rules=args.max_rules,
            html_path=args.html,
            spec_path=args.spec if args.verify else None,
            seed=args.seed if args.verify else None,
            n=args.n if args.verify else None,
            as_json=args.json,
            wide=args.wide,
            html_after_path=args.html_after,
        )
    except SuggestionError as exc:
        _err(str(exc))
        return EXIT_USAGE
    except OSError as exc:
        _err(f"{type(exc).__name__}: {exc}")
        return EXIT_STORE
    except KeyboardInterrupt:  # pragma: no cover - interactive
        from .suggest import EXIT_OK as _ok

        return _ok


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mutagraph",
        description="Mutation testing for the graph rules your agents trust.",
        epilog=(
            "quickstart: mutagraph run --store examples/loto/plant.rl "
            "--checks examples/loto/checks.json --seed 7 --n 200 "
            "--ledger .mutagraph/ledger --report out/report.json"
        ),
    )
    parser.add_argument("--version", action="version", version=f"mutagraph {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser(
        "build-demo",
        help="build an example store with the embedded engine (no relate CLI)",
        description=(
            "Build one of the bundled example stores from its Cypher source using the "
            "pinned Python engine. Deliberately not the `relate` CLI: install.sh always "
            "installs the newest CLI while the product is pinned to relate-db==1.5.0, so "
            "a CLI-built store can be unreadable to the engine that must open it."
        ),
    )
    demo.add_argument("--domain", choices=sorted(DEMO_DOMAINS), default="loto")
    demo.add_argument("--store", required=True, help="destination .rl path")
    demo.add_argument("--spec", help="also write the agent-memory replay deck here")
    demo.add_argument("--force", action="store_true", help="replace an existing store")
    demo.add_argument("--root", help="checkout containing examples/ (default: detected)")
    demo.set_defaults(func=cmd_build_demo)

    run = sub.add_parser("run", help="run a mutation campaign against a check suite")
    run.add_argument("--store", required=True, help="target Relate store; opened read-only")
    run.add_argument("--checks", required=True, help="checks.json (§5.2)")
    run.add_argument("--spec", help="mutant specs, one JSON object per line")
    run.add_argument("--seed", type=int, help="generate mutants from this seed")
    run.add_argument("--n", type=int, help="how many mutants to generate")
    run.add_argument("--ledger", required=True, help="ledger directory (created fresh)")
    run.add_argument("--report", required=True, help="JSON report path")
    run.add_argument("--html", help="static HTML survivor map path")
    run.add_argument("--run-id", help="run id recorded in the ledger (default: generated)")
    run.add_argument("--quiet", action="store_true", help="one summary line only")
    run.set_defaults(func=cmd_run)

    surv = sub.add_parser("survivors", help="list surviving mutants, with coverage gaps")
    surv.add_argument("--ledger", required=True)
    surv.add_argument("--unguarded", action="store_true", help="only blind spots")
    surv.add_argument("--json", action="store_true", help="machine-readable output")
    surv.set_defaults(func=cmd_survivors)

    expl = sub.add_parser("explain", help="show one mutant: spec, footprint, readers")
    expl.add_argument("--ledger", required=True)
    expl.add_argument("--mutant", required=True)
    expl.set_defaults(func=cmd_explain)

    sugg = sub.add_parser(
        "suggest",
        help="mine guard checks from survivor evidence; optionally verify the lift",
        description=(
            "Mine deterministic Cypher guards from the survivor footprints recorded in a "
            "ledger, and write the augmented checks document to a NEW file. With --verify, "
            "replay the same mutant deck against the old and augmented suites."
        ),
    )
    sugg.add_argument("--store", required=True, help="target store; only ever cloned")
    sugg.add_argument("--checks", required=True, help="the current checks.json (§5.2)")
    sugg.add_argument("--ledger", required=True, help="ledger from the run to learn from")
    sugg.add_argument("--out", required=True, help="new augmented checks.json (never overwritten)")
    sugg.add_argument(
        "--max-rules",
        type=int,
        help="keep at most K proposals, greedily covering the most footprints (ties by id)",
    )
    sugg.add_argument(
        "--verify",
        action="store_true",
        help="replay the deck against old vs augmented checks and report the lift",
    )
    sugg.add_argument("--spec", help="mutant deck for --verify")
    sugg.add_argument("--seed", type=int, help="generate the --verify deck from this seed")
    sugg.add_argument("--n", type=int, help="how many mutants to generate for --verify")
    sugg.add_argument(
        "--html",
        help="existing HTML report to annotate with the proposals (optional)",
    )
    sugg.add_argument(
        "--html-after",
        help=(
            "write the annotated report to this new path instead of overwriting "
            "--html, so the page before suggest is kept beside the page after"
        ),
    )
    sugg.add_argument(
        "--wide",
        action="store_true",
        help="print each proposal on its own block with the full Cypher, untruncated",
    )
    sugg.add_argument("--json", action="store_true", help="machine-readable output")
    sugg.set_defaults(func=cmd_suggest)

    lint = sub.add_parser(
        "lint-checks",
        help="check that each check's declared `reads` matches its Cypher",
        description=(
            "Footprints are declared by hand, and the guarded/unguarded split rests "
            "on that declaration. This reports a label, relationship type or property "
            "the Cypher touches but `reads` omits -- which would hide a real blind "
            "spot -- and, given --store, a declared key the store does not contain."
        ),
    )
    lint.add_argument("checks", help="the checks.json to inspect")
    lint.add_argument(
        "--store",
        help="also report declared keys this store does not have (they can never fire)",
    )
    lint.add_argument("--json", action="store_true", help="machine-readable output")
    lint.set_defaults(func=cmd_lint)

    ann = sub.add_parser(
        "annotate",
        help="copy a store, adding the uid/rid keys Mutagraph needs",
        description=(
            "Mutagraph names mutant targets by a unique `uid` on every node and a "
            "unique `rid` on every relationship. Real graphs rarely have both. This "
            "writes a new store with the missing keys added (existing values are "
            "never changed), assigns them in insertion order, and refuses to finish "
            "quietly if anything is still duplicated."
        ),
    )
    ann.add_argument("--store", required=True, help="source store (never modified)")
    ann.add_argument("--out", required=True, help="new store path (must not exist)")
    ann.set_defaults(func=cmd_annotate)

    folds = sub.add_parser(
        "folds",
        help="two-fold holdout: mine from half the mutant ids, score on the other",
        description=(
            "Answers 'does suggest generalise, or does it memorise?'. Mines guard "
            "rules from one fold of mutant ids and scores them on the other, then "
            "pools both. Note the scope it prints: both folds share the clean graph, "
            "and two ids can describe the same edit, so this is weaker than held-out "
            "seeds and much weaker than a new graph."
        ),
    )
    folds.add_argument("--store", required=True)
    folds.add_argument("--checks", required=True, help="the baseline suite")
    folds.add_argument("--spec", required=True, help="the mutant deck (JSON lines)")
    folds.add_argument("--json", action="store_true")
    folds.set_defaults(func=cmd_folds)

    return parser


#: Exceptions that mean "the user asked for something that cannot be done", not
#: "the program is broken". These exit 2 with one line. Anything else is a real
#: bug and gets the traceback, because hiding it would make bug reports useless.
_USER_ERRORS = ("SpecError", "CheckError", "SuggestionError", "StoreError", "LedgerError")


def _classify(exc: BaseException) -> tuple[int, str] | None:
    """Map a user-facing error to (exit code, one-line message), or None."""
    name = type(exc).__name__
    if name not in _USER_ERRORS:
        return None
    message = str(exc).strip().splitlines()
    text = message[0] if message else name
    # A spec written for another store is the commonest mistake a new user makes,
    # and the most confusing one, because the numbers look plausible until an
    # op fails on a uid or rid the new store does not have.
    if name == "SpecError":
        text = f"{text} (the spec targets a different store's ids; regenerate it with --seed/--n)"
    code = EXIT_STORE if name in ("StoreError", "LedgerError") else EXIT_USAGE
    return code, text


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:  # pragma: no cover - interactive
        _err("interrupted")
        return 130
    except BrokenPipeError:  # pragma: no cover - `| head`
        return EXIT_OK
    except Exception as exc:  # noqa: BLE001 - classified below, re-raised if unknown
        classified = _classify(exc)
        if classified is None:
            raise
        code, text = classified
        _err(text)
        return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
