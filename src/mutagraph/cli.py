"""``mutagraph`` command line (SPEC.md §3).

Three verbs, each usable from a shell script or a CI job:

::

    mutagraph run       --store S --checks C (--spec F | --seed N --n M)
                        --ledger DIR --report JSON [--html HTML]
    mutagraph survivors --ledger DIR [--unguarded]
    mutagraph explain   --ledger DIR --mutant ID

Exit codes: 0 success, 2 bad usage or invalid input, 3 the store/ledger could
not be read, 4 the check suite is broken (it errors on the clean graph).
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
    import datetime as _dt
    import uuid

    stamp = _dt.datetime.now(_dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"run-{stamp}-{uuid.uuid4().hex[:6]}"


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
    print(
        f"{summary['mutants']} mutants · {summary['semantic']} semantic · "
        f"graph kill {summary['kill_rate_graph'] * 100:.1f}% · "
        f"naive kill {summary['kill_rate_naive'] * 100:.1f}% · "
        f"{summary['classes'].get('SURVIVED_UNGUARDED', 0)} unguarded · "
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
        rows = survivor_rows(conn, unguarded_only=args.unguarded)
        blind = unguarded_count(conn)
    finally:
        conn.close()

    if args.json:
        print(json.dumps({"unguarded": blind, "survivors": rows}, indent=1, sort_keys=True))
        return EXIT_OK

    if not rows:
        print("no survivors")
        return EXIT_OK

    print(f"{len(rows)} survivor(s) · {blind} unguarded")
    print(f"{'id':<16} {'op':<14} {'class':<20} {'touches':<28} readers")
    for row in rows:
        readers = ", ".join(row["readers"]) or "—"
        print(
            f"{row['id']:<16} {row['op']:<14} {row['class']:<20} "
            f"{', '.join(row['touches'])[:27]:<28} {readers}"
        )
    blind_rows = [r for r in rows if not r["readers"]]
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

    return parser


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


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
