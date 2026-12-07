"""Materialize the archive fixture and its fixed §5.3 replay deck; never overwrite."""

import argparse
import os
import tempfile
from pathlib import Path

os.environ["DO_NOT_TRACK"] = "1"
os.environ["RELATE_TELEMETRY"] = "off"

import relate

HERE = Path(__file__).resolve().parent


def build(store: Path, spec: Path) -> None:
    if store.suffix != ".rl":
        raise ValueError("--store must be a single-file .rl store")
    if store.resolve() == spec.resolve():
        raise ValueError("--store and --spec must be different files")
    for target in (store, spec):
        if os.path.lexists(target):  # also refuse dangling symlinks
            raise FileExistsError(f"refusing to overwrite {target}")
    for target in (store, spec):
        target.parent.mkdir(parents=True, exist_ok=True)

    # Build out of sight. link() publishes a closed file and fails atomically
    # if another builder got there first. Stage each file on its target volume.
    with tempfile.TemporaryDirectory(dir=store.parent) as dbdir, tempfile.TemporaryDirectory(dir=spec.parent) as specdir:
        database = Path(dbdir) / "seed.rl"
        deck = Path(specdir) / "mutants.jsonl"
        with relate.connect(str(database)) as conn:
            conn.execute((HERE / "seed.cypher").read_text(encoding="utf-8"))
        deck.write_bytes((HERE / "mutants.jsonl").read_bytes())
        os.link(database, store)
        try:
            os.link(deck, spec)
        except OSError:
            store.unlink()
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True, help="fresh destination .rl path")
    parser.add_argument("--spec", type=Path, required=True, help="fresh destination for the mutant JSONL")
    args = parser.parse_args()
    try:
        build(args.store, args.spec)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(f"Store: {args.store}\nReplay: {args.spec}\nChecks: {HERE / 'checks.json'}")


if __name__ == "__main__":
    main()
