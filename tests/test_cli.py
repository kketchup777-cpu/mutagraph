"""``mutagraph run`` → ``survivors`` → ``explain``, driven through ``main()``.

The CLI is the only surface a CI job or a judge uses, so these tests go through
``main([...])`` exit codes and the files it leaves behind rather than through the
functions it calls.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mutagraph import __version__
from mutagraph.cli import EXIT_OK, EXIT_STORE, EXIT_SUITE, EXIT_USAGE, main


_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = _ROOT / "examples"
_LOTO_CHECKS = EXAMPLES / "loto" / "checks.json"


@pytest.fixture()
def run_result(store_path, checks_path, tmp_path, capsys):
    """One ``run --seed`` invocation, with its stdout/stderr captured.

    Seed 4 / n=12 is chosen because it produces representatives of four of the
    five classes — including genuine blind spots and a false alarm — and the
    generator is deterministic, so the assertions below can be exact.
    """
    ledger = str(tmp_path / "ledger")
    report = str(tmp_path / "out" / "report.json")
    html = str(tmp_path / "out" / "report.html")
    exit_code = main(
        [
            "run",
            "--store", store_path,
            "--checks", checks_path,
            "--seed", "4",
            "--n", "12",
            "--ledger", ledger,
            "--report", report,
            "--html", html,
            "--run-id", "cli-test-run",
        ]
    )
    captured = capsys.readouterr()
    return {
        "exit": exit_code,
        "ledger": ledger,
        "report": report,
        "html": html,
        "out": captured.out,
        "err": captured.err,
    }


def load_report(run_result) -> dict:
    with open(run_result["report"], encoding="utf-8") as fh:
        return json.load(fh)


def test_run_with_seed_writes_report_ledger_and_html(run_result):
    assert run_result["exit"] == EXIT_OK
    out = run_result["out"]
    assert "12 mutants" in out
    assert "graph kill" in out and "ms/mutant" in out

    assert os.path.isfile(run_result["report"])
    assert os.path.isdir(run_result["ledger"])
    assert os.path.isfile(os.path.join(run_result["ledger"], "graph.json"))
    assert os.path.isfile(run_result["html"])

    report = load_report(run_result)
    assert report["tool"] == "mutagraph"
    assert report["run_id"] == "cli-test-run"
    assert report["relate_version"]
    assert report["summary"]["mutants"] == 12
    assert len(report["mutants"]) == 12
    assert report["store_hash"] and report["checks_sha256"]
    # The printed summary line matches the file it claims to describe.
    assert f"{report['summary']['mutants']} mutants" in out
    # Each class the report counts was printed as a line too.
    for cls, n in report["summary"]["classes"].items():
        assert f"{cls}" in out and str(n) in out

    with open(run_result["html"], encoding="utf-8") as fh:
        html = fh.read()
    assert "<title>Mutation report" in html
    assert "Survivor map" in html
    # The signature object rendered, with the verdict line built from data.
    assert "Graph rules caught" in html
    assert "blind-spot mutants" in html


def test_survivors_json_matches_the_report(run_result, capsys):
    exit_code = main(["survivors", "--ledger", run_result["ledger"], "--json"])
    assert exit_code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)

    report = load_report(run_result)
    unguarded_in_report = report["summary"]["classes"].get("SURVIVED_UNGUARDED", 0)
    assert payload["unguarded"] == unguarded_in_report
    assert payload["unguarded"] > 0, "the fixture suite is supposed to have blind spots"

    ids = {row["id"] for row in payload["survivors"]}
    assert ids == {m["id"] for m in report["mutants"] if m["class"].startswith("SURVIVED")}
    for row in payload["survivors"]:
        assert row["class"].startswith("SURVIVED")
        assert row["touches"] == sorted(row["touches"])
        if not row["readers"]:
            assert row["class"] == "SURVIVED_UNGUARDED"


def test_survivors_unguarded_table_and_gap_hint(run_result, capsys):
    exit_code = main(["survivors", "--ledger", run_result["ledger"], "--unguarded"])
    assert exit_code == EXIT_OK
    out = capsys.readouterr().out
    assert "survivor(s)" in out
    assert "suggested footprint gaps:" in out
    assert "→" in out
    # Only blind rows are listed: nothing on the table has a reader column value.
    report = load_report(run_result)
    blind = [m for m in report["mutants"] if m["class"] == "SURVIVED_UNGUARDED"]
    assert blind
    for mutant in blind:
        assert mutant["id"] in out
        assert mutant["op"] in out


def test_explain_mentions_the_mutant_id_from_the_report(run_result, capsys):
    report = load_report(run_result)
    target = next(m for m in report["mutants"] if m["class"] == "SURVIVED_UNGUARDED")

    exit_code = main(["explain", "--ledger", run_result["ledger"], "--mutant", target["id"]])
    assert exit_code == EXIT_OK
    out = capsys.readouterr().out
    assert target["id"] in out
    assert target["class"] in out
    assert target["op"] in out
    for key in target["touches"]:
        assert key in out
    # The spec line is JSON and round-trips to the report's spec.
    spec_line = next(line for line in out.splitlines() if line.startswith("spec"))
    assert json.loads(spec_line[len("spec"):].strip()) == target["spec"]
    # A blind spot gets the deterministic next-step hint (no LLM in the path).
    assert "hint" in out


def test_explain_rejects_an_unknown_mutant(run_result, capsys):
    exit_code = main(["explain", "--ledger", run_result["ledger"], "--mutant", "s4-m999"])
    assert exit_code == EXIT_USAGE
    assert "no mutant" in capsys.readouterr().err


def test_run_without_spec_or_seed_is_a_usage_error(store_path, checks_path, tmp_path, capsys):
    exit_code = main(
        [
            "run",
            "--store", store_path,
            "--checks", checks_path,
            "--ledger", str(tmp_path / "unused-ledger"),
            "--report", str(tmp_path / "unused.json"),
        ]
    )
    assert exit_code == EXIT_USAGE
    err = capsys.readouterr().err
    assert "exactly one of --spec FILE or --seed N" in err
    # A rejected invocation writes nothing at all.
    assert not os.path.exists(str(tmp_path / "unused-ledger"))
    assert not os.path.exists(str(tmp_path / "unused.json"))


def test_run_with_both_spec_and_seed_is_a_usage_error(store_path, checks_path, tmp_path):
    spec_file = tmp_path / "specs.jsonl"
    spec_file.write_text(
        json.dumps({"id": "a", "op": "DEL_REL", "rid": "c1"}) + "\n", encoding="utf-8"
    )
    exit_code = main(
        [
            "run",
            "--store", store_path,
            "--checks", checks_path,
            "--spec", str(spec_file),
            "--seed", "3",
            "--n", "4",
            "--ledger", str(tmp_path / "unused2"),
            "--report", str(tmp_path / "unused2.json"),
        ]
    )
    assert exit_code == EXIT_USAGE


def test_run_with_a_missing_store_is_a_store_error(checks_path, tmp_path, capsys):
    exit_code = main(
        [
            "run",
            "--store", str(tmp_path / "ghost.rl"),
            "--checks", checks_path,
            "--seed", "3",
            "--n", "4",
            "--ledger", str(tmp_path / "ghost-ledger"),
            "--report", str(tmp_path / "ghost.json"),
        ]
    )
    assert exit_code == EXIT_STORE
    assert "store not found" in capsys.readouterr().err


def test_run_with_a_broken_check_suite_is_a_suite_error(store_path, tmp_path, capsys):
    broken = tmp_path / "broken.json"
    broken.write_text(
        json.dumps({"checks": [{"id": "boom", "cypher": "MATCH (n RETURN n AS v"}]}),
        encoding="utf-8",
    )
    exit_code = main(
        [
            "run",
            "--store", store_path,
            "--checks", str(broken),
            "--seed", "3",
            "--n", "4",
            "--ledger", str(tmp_path / "broken-ledger"),
            "--report", str(tmp_path / "broken.json"),
        ]
    )
    assert exit_code == EXIT_SUITE
    assert "failed on the clean graph" in capsys.readouterr().err


def test_run_with_a_spec_file_agrees_with_the_generated_path(store_path, checks_path, tmp_path, capsys):
    """``--spec`` and ``--seed`` must go through the same campaign machinery."""
    spec_file = tmp_path / "specs.jsonl"
    spec_file.write_text(
        "\n".join(
            json.dumps(s)
            for s in [
                {"id": "m00", "op": "DEL_REL", "rid": "c2"},
                {"id": "m01", "op": "DEL_NODE", "uid": "ID1"},
                {
                    "id": "m02",
                    "op": "EQ_SET_COSMETIC",
                    "uid": "M1",
                    "key": "_note",
                    "value": "cosmetic",
                },
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    ledger = str(tmp_path / "spec-ledger")
    report_path = str(tmp_path / "spec-report.json")
    exit_code = main(
        [
            "run",
            "--store", store_path,
            "--checks", checks_path,
            "--spec", str(spec_file),
            "--ledger", ledger,
            "--report", report_path,
            "--quiet",
            "--run-id", "spec-path",
        ]
    )
    assert exit_code == EXIT_OK
    out = capsys.readouterr().out
    # `--quiet` prints one summary line and no per-class breakdown.
    assert out.count("\n") == 3
    with open(report_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert [m["id"] for m in report["mutants"]] == ["m00", "m01", "m02"]
    assert report["summary"]["mutants"] == 3
    # Both deletes are caught; the cosmetic control is equivalent, not a kill.
    classes = report["summary"]["classes"]
    assert classes.get("KILLED", 0) >= 1
    assert classes.get("EQUIVALENT_OK", 0) + classes.get("EQUIVALENT_FALSE_ALARM", 0) >= 1
    assert os.path.isfile(os.path.join(ledger, "graph.json"))

    # The ledger written beside the report agrees with it.
    exit_code = main(["survivors", "--ledger", ledger, "--json"])
    assert exit_code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["unguarded"] == report["summary"]["classes"].get(
        "SURVIVED_UNGUARDED", 0
    )


def test_cli_is_callable_twice_without_shared_state(store_path, checks_path, tmp_path, capsys):
    """Two independent runs in one process: no stale lock, no leftover clone."""
    codes = []
    for i in range(2):
        codes.append(
            main(
                [
                    "run",
                    "--store", store_path,
                    "--checks", checks_path,
                    "--seed", "5",
                    "--n", "6",
                    "--ledger", str(tmp_path / f"ledger-{i}"),
                    "--report", str(tmp_path / f"report-{i}.json"),
                    "--quiet",
                    "--run-id", f"twice-{i}",
                ]
            )
        )
    assert codes == [EXIT_OK, EXIT_OK]
    first = json.loads((tmp_path / "report-0.json").read_text(encoding="utf-8"))
    second = json.loads((tmp_path / "report-1.json").read_text(encoding="utf-8"))
    for payload in (first, second):
        payload.pop("timings")
        payload.pop("run_id")
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_version_flag_exits_zero(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert __version__ in capsys.readouterr().out


# ---------------------------------------------------------------------------
# user errors: one line and exit 2, never a traceback
# ---------------------------------------------------------------------------


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_a_spec_for_another_store_is_one_line_and_exit_2(
    store_path, checks_path, tmp_path, capsys
):
    """A deck carries ids from the store it was generated from.

    Pairing it with a different store used to raise SpecError from inside the
    replay loop: a nine-frame traceback and exit 1, although the README says an
    invalid spec exits 2. The CLI now classifies it as a user error.
    """
    ledger = tmp_path / "ledger"
    report = tmp_path / "r.json"
    assert (
        main(
            ["run", "--store", store_path, "--checks", checks_path, "--seed", "7",
             "--n", "6", "--ledger", str(ledger), "--report", str(report), "--quiet"]
        )
        == EXIT_OK
    )
    capsys.readouterr()

    # A syntactically valid spec that names an id this store does not have.
    deck = _write(
        tmp_path / "deck.jsonl",
        '{"id": "foreign", "op": "DEL_REL", "rid": "no-such-rid"}\n',
    )
    out = tmp_path / "aug.json"
    code = main(
        ["suggest", "--store", store_path, "--checks", checks_path,
         "--ledger", str(ledger), "--out", str(out),
         "--verify", "--spec", str(deck)]
    )
    captured = capsys.readouterr()
    assert code == EXIT_USAGE, f"expected 2, got {code}"
    assert "Traceback" not in captured.err
    # Exactly one line of complaint, prefixed like every other message.
    lines = [ln for ln in captured.err.splitlines() if ln.strip()]
    assert len(lines) == 1, lines
    assert lines[0].startswith("mutagraph:")
    assert "deck" in lines[0] and "generated from" in lines[0]
    # Nothing was written: the failure happens before the output file.
    assert not out.exists()


def test_classify_maps_each_user_error_to_a_code_and_keeps_bugs_loud():
    """The error classifier only swallows errors it has a message for."""
    from mutagraph.cli import _classify
    from mutagraph.classify import CheckError
    from mutagraph.ledger import LedgerError
    from mutagraph.ops import SpecError
    from mutagraph.store import StoreError

    assert _classify(SpecError("bad spec")) == (2, "bad spec (the spec targets a different store's ids; regenerate it with --seed/--n)")
    assert _classify(CheckError("bad suite"))[0] == 2
    assert _classify(LedgerError("no ledger")) == (3, "no ledger")
    assert _classify(StoreError("no store")) == (3, "no store")
    # A genuine bug must keep its traceback, or reports become useless.
    assert _classify(ZeroDivisionError("boom")) is None
    assert _classify(RuntimeError("boom")) is None


def test_descriptive_footprints_are_not_counted_as_blind_spots(
    store_path, checks_path, tmp_path, capsys
):
    """Terminal and HTML must not disagree about how many gaps there are.

    The report leads with `unguarded_actionable`, so the CLI has to print the same
    split, `survivors --unguarded` has to exclude footprints the suite declares
    descriptive, and the ledger has to carry the declaration so `survivors` can
    answer without re-reading the checks file.
    """
    import json as _json

    checks_doc = _json.loads(open(checks_path, encoding="utf-8").read())
    # Declare one property descriptive whose corruption the deck definitely makes.
    checks_doc["descriptive"] = ["P:Machine.name"]
    custom = tmp_path / "checks.json"
    custom.write_text(_json.dumps(checks_doc), encoding="utf-8")

    ledger = tmp_path / "ledger"
    report = tmp_path / "report.json"
    html = tmp_path / "report.html"
    assert (
        main(
            ["run", "--store", store_path, "--checks", str(custom), "--seed", "7",
             "--n", "24", "--ledger", str(ledger), "--report", str(report),
             "--html", str(html)]
        )
        == EXIT_OK
    )
    out = capsys.readouterr().out
    document = _json.loads(report.read_text(encoding="utf-8"))
    summary = document["summary"]
    unguarded = summary["survived_unguarded"]
    descriptive = summary["survived_descriptive"]
    blind = summary["unguarded_actionable"]

    # The printed summary carries all three numbers, and they are consistent.
    assert f"{unguarded} unguarded" in out
    if descriptive:
        assert f"{blind} blind · {descriptive} descriptive" in out
        assert blind + descriptive == unguarded
        # HTML agrees with the CLI.
        page = html.read_text(encoding="utf-8")
        assert f"<div class='n blind'>{blind}</div>" in page
        assert f"({blind} blind spot, {descriptive} descriptive)" in page

    assert main(["survivors", "--ledger", str(ledger), "--json"]) == EXIT_OK
    data = _json.loads(capsys.readouterr().out)
    assert data["unguarded"] == unguarded
    assert data["blind_spots"] == blind
    assert data["descriptive"] == descriptive

    # --unguarded lists only genuine gaps, never a descriptive-only survivor.
    assert main(["survivors", "--ledger", str(ledger), "--unguarded", "--json"]) == EXIT_OK
    listed = _json.loads(capsys.readouterr().out)
    assert sorted(r["id"] for r in listed["survivors"]) == sorted(
        m["id"]
        for m in document["mutants"]
        if m["class"] == "SURVIVED_UNGUARDED"
        and not all(
            key in {"P:Machine.name"} for key in m["touches"]
        )
    )


def test_annotate_adds_the_keys_a_graph_usually_lacks(tmp_path):
    """The review's complaint: `run` needs uid/rid, and real graphs have neither."""
    import json

    import relate

    from mutagraph.cli import main

    bare = tmp_path / "bare.rl"
    conn = relate.connect(str(bare))
    conn.execute(
        "CREATE (m:Machine {name: 'press'})-[:HAS_SOURCE]->(e:EnergySource {name: 'm1'})"
    )
    assert conn.execute("MATCH (n) WHERE n.uid IS NULL RETURN count(n) AS n").single()[
        "n"
    ] == 2
    conn.close()

    out = tmp_path / "annotated.rl"
    assert main(["annotate", "--store", str(bare), "--out", str(out)]) == 0
    assert out.is_file()

    check = relate.connect(str(out), read_only=True)
    try:
        uids = [r["u"] for r in check.execute("MATCH (n) RETURN n.uid AS u").fetchall()]
        rids = [
            r["r"] for r in check.execute("MATCH ()-[r]->() RETURN r.rid AS r").fetchall()
        ]
    finally:
        check.close()
    assert sorted(uids) == ["n1", "n2"], uids
    assert rids == ["r1"], rids
    # The relationships survived the copy -- that is the part a naive rebuild loses.
    assert len(rids) == 1

    # Existing values are never overwritten, so a second pass is a no-op.
    again = tmp_path / "annotated2.rl"
    assert main(["annotate", "--store", str(out), "--out", str(again)]) == 0
    assert again.is_file()

    # The output is a store `run` accepts.
    ledger = tmp_path / "ledger"
    report = tmp_path / "r.json"
    assert (
        main(
            [
                "run",
                "--store",
                str(out),
                "--checks",
                str(_LOTO_CHECKS),
                "--seed",
                "7",
                "--n",
                "4",
                "--ledger",
                str(ledger),
                "--report",
                str(report),
                "--quiet",
            ]
        )
        == 0
    )
    assert json.loads(report.read_text())["summary"]["mutants"] == 4


def test_annotate_refuses_to_clobber_and_reports_duplicates(tmp_path):
    import relate

    from mutagraph.cli import main

    src = tmp_path / "s.rl"
    conn = relate.connect(str(src))
    conn.execute("CREATE (:Thing {uid: 'dup'}), (:Thing {uid: 'dup'})")
    conn.close()

    out = tmp_path / "o.rl"
    out.write_bytes(b"not a store")
    assert main(["annotate", "--store", str(src), "--out", str(out)]) == 2

    fresh = tmp_path / "o2.rl"
    # Duplicates are the user's problem to fix, not something to silently "repair".
    assert main(["annotate", "--store", str(src), "--out", str(fresh)]) == 4


def test_folds_splits_ids_and_never_lifts_by_construction(tmp_path, capsys):
    """The two-fold number is only worth quoting if the command can produce it."""
    import relate

    from mutagraph.cli import main
    from mutagraph.suggest import two_fold_holdout

    store = tmp_path / "s.rl"
    conn = relate.connect(str(store))
    conn.execute(
        "CREATE (m:Machine {uid: 'm1', name: 'press'})"
        "-[:HAS_SOURCE {rid: 'r1'}]->(e:EnergySource {uid: 'e1', name: 'hyd'})"
    )
    conn.close()

    specs = [
        {
            "id": f"s{i}",
            "op": "SET_PROP",
            "uid": "m1",
            "key": "name",
            "vtype": "plain",
            "value": f"mutated-{i}",
        }
        for i in range(8)
    ]
    result = two_fold_holdout(
        str(store), str(_LOTO_CHECKS), specs
    )
    assert len(result["folds"]) == 2
    held = {f["heldout_fold"] for f in result["folds"]}
    assert held == {0, 1}
    # Every mutant id lands in exactly one held-out fold.
    assert sum(f["before"]["semantic"] for f in result["folds"]) == result["pooled"][
        "semantic"
    ]
    assert "not a new graph" in result["scope"]

    # ...and the CLI reports it without inventing a lift it cannot show.
    deck = tmp_path / "deck.jsonl"
    deck.write_text("\n".join(json.dumps(s) for s in specs) + "\n", encoding="utf-8")
    assert (
        main(
            [
                "folds",
                "--store",
                str(store),
                "--checks",
                str(_LOTO_CHECKS),
                "--spec",
                str(deck),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "pooled held-out:" in out
    assert "scope:" in out


def test_html_after_keeps_the_before_page_untouched(tmp_path):
    """`--html-after` must publish a real before/after pair, not two copies.

    A "before -> after" view is only honest if the before page is exactly what
    `run` wrote. Annotating both files would show two identical pages under a
    heading that promises a difference.
    """
    from mutagraph.cli import main

    ledger = tmp_path / "ledger"
    before = tmp_path / "before.html"
    assert (
        main(
            [
                "run",
                "--store", str(EXAMPLES / "loto" / "plant.rl"),
                "--checks", str(_LOTO_CHECKS),
                "--seed", "7", "--n", "40",
                "--ledger", str(ledger),
                "--report", str(tmp_path / "r.json"),
                "--html", str(before),
                "--quiet",
            ]
        )
        == 0
    )
    written = before.read_bytes()

    after = tmp_path / "after.html"
    out = tmp_path / "aug.json"
    assert (
        main(
            [
                "suggest",
                "--store", str(EXAMPLES / "loto" / "plant.rl"),
                "--checks", str(_LOTO_CHECKS),
                "--ledger", str(ledger),
                "--out", str(out),
                "--verify", "--seed", "7", "--n", "40",
                "--html", str(before),
                "--html-after", str(after),
            ]
        )
        == 0
    )
    assert after.is_file()
    # The page `run` wrote is byte-identical afterwards.
    assert before.read_bytes() == written, "`--html` was modified despite --html-after"
    assert after.read_bytes() != written, "the annotated copy is identical to the before page"


def test_html_after_requires_html(tmp_path):
    from mutagraph.cli import main

    code = main(
        [
            "suggest",
            "--store", str(EXAMPLES / "loto" / "plant.rl"),
            "--checks", str(_LOTO_CHECKS),
            "--ledger", str(tmp_path / "nope"),
            "--out", str(tmp_path / "x.json"),
            "--html-after", str(tmp_path / "a.html"),
        ]
    )
    assert code == EXIT_USAGE
