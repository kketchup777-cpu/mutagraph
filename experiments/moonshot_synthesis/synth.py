"""Mine §5.2 guards from a clean Relate graph and survivor footprints (no mutant specs).

This is the experiment-era entry point. The mining logic now lives in the
product (:mod:`mutagraph.synth`), so this module *delegates* rather than keeping a
second copy: two implementations of the same miner drifted apart once already
(the shipped one stopped emitting type-only rules while this one kept emitting
them), which made the report's numbers describe code that was no longer shipped.
Keeping the CLI here means the experiment stays reproducible; keeping one
implementation means the numbers stay true.

Use :func:`synthesize` exactly as before. The report's numbers come from
``mutagraph.synth``.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

os.environ.update(DO_NOT_TRACK="1", RELATE_TELEMETRY="off")

# Resolve the product package from a source checkout (no install needed).
# Walk up rather than counting parents, so this still resolves when the experiment
# directory is copied elsewhere (for example into a scratch dir by crosscheck).
for _candidate in Path(__file__).resolve().parents:
    if (_candidate / "src" / "mutagraph" / "synth.py").is_file():
        sys.path.insert(0, str(_candidate / "src"))
        _ROOT = _candidate
        break
else:  # pragma: no cover - a standalone copy with the package installed
    _ROOT = Path(__file__).resolve().parents[2]

from mutagraph.synth import synthesize_proposals  # noqa: E402

SURVIVORS = {"SURVIVED_UNGUARDED", "SURVIVED_GUARDED"}


def targets(report, ledger):
    """Kept for callers; the product owns the evidence rule now."""
    from mutagraph.synth import targets_from_ledger, targets_from_report

    if (report is None) == (ledger is None):
        raise ValueError("supply exactly one report or ledger")
    return (
        targets_from_ledger(str(ledger)) if ledger is not None else targets_from_report(report)
    )


def synthesize(store, checks, *, report=None, ledger=None):
    """Return ``checks`` with the product's proposals appended."""
    augmented, _ = synthesize_proposals(
        str(store), checks, report=report, ledger=None if ledger is None else str(ledger)
    )
    return augmented


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--checks", type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--report", type=Path)
    source.add_argument("--ledger", type=Path)
    parser.add_argument("--out", type=Path, help="new augmented checks.json; default: stdout")
    args = parser.parse_args()
    if args.out and any(
        args.out.resolve().is_relative_to(p.resolve())
        for p in (args.store, args.ledger)
        if p is not None
    ):
        parser.error("--out must be outside the target and ledger stores")
    checks = json.loads(args.checks.read_text())
    report = json.loads(args.report.read_text()) if args.report else None
    augmented = synthesize(args.store, checks, report=report, ledger=args.ledger)
    contents = json.dumps(augmented, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        with args.out.open("x", encoding="utf-8") as fh:
            fh.write(contents)
    else:
        print(contents, end="")


if __name__ == "__main__":
    main()
