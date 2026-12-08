"""The persistent ledger (§5.5) and the campaign path behind it.

The ledger is asserted through a **fresh connection** every time, because the
whole point of the artefact is that another process can read it.
"""

from __future__ import annotations

import json
import os

import pytest

from conftest import CHECKS, SPECS
from mutagraph.classify import KILLED, SURVIVED_UNGUARDED, load_checks
from mutagraph.ledger import (
    coverage_rows,
    explain_mutant,
    open_ledger,
    survivor_rows,
    unguarded_count,
    write_ledger,
)
from mutagraph.report import build_report
from mutagraph.runner import execute_campaign, summarise

READS_BY_CHECK = {c["id"]: set(c["reads"]) for c in CHECKS["checks"]}
ALL_READS = {key for keys in READS_BY_CHECK.values() for key in keys}


def count(conn, cypher: str, params: dict | None = None) -> int:
    return int(conn.execute(cypher, params or {}).single()["n"])


@pytest.fixture(scope="module")
def ledger(campaign, tmp_path_factory):
    """A ledger written once for the module's campaign."""
    path = str(tmp_path_factory.mktemp("ledger-dir") / "ledger")
    write_ledger(path, campaign)
    return path


@pytest.fixture()
def report(campaign):
    return build_report(campaign)


def test_ledger_is_a_json_codec_directory_store(ledger):
    assert os.path.isdir(ledger)
    graph_json = os.path.join(ledger, "graph.json")
    assert os.path.isfile(graph_json)
    with open(graph_json, "r", encoding="utf-8") as fh:
        first = fh.readline()
    # Line-oriented JSON is what makes the ledger diffable in a pull request.
    assert first.startswith("{")
    assert json.loads(first)


def test_ledger_mutant_count_and_class_distribution(ledger, report, campaign):
    with open_ledger(ledger) as conn:
        assert count(conn, "MATCH (m:Mutant) RETURN count(m) AS n") == len(report["mutants"])
        assert count(conn, "MATCH (m:Mutant) RETURN count(m) AS n") == len(campaign.mutants)
        # Every mutant is attached to exactly one Run node.
        assert count(
            conn, "MATCH (m:Mutant)-[:IN_RUN]->(r:Run) RETURN count(m) AS n"
        ) == len(report["mutants"])
        assert count(conn, "MATCH (r:Run) RETURN count(r) AS n") == 1
        rows = conn.execute(
            "MATCH (m:Mutant) RETURN m.id AS id, m.op AS op, m.class AS class, "
            "m.equivalent AS equivalent ORDER BY m.id"
        ).fetchall()

    assert {row["id"] for row in rows} == {m["id"] for m in report["mutants"]}
    # Classes survive the round trip exactly (§5.4), not merely "some survivors".
    ledger_classes: dict[str, int] = {}
    for row in rows:
        ledger_classes[row["class"]] = ledger_classes.get(row["class"], 0) + 1
    assert ledger_classes == report["summary"]["classes"]
    assert ledger_classes.get(KILLED, 0) > 0
    assert ledger_classes.get(SURVIVED_UNGUARDED, 0) > 0
    # `m.op` and `m.equivalent` are stored, not recomputed on read.
    by_id = {row["id"]: row for row in rows}
    for mutant in report["mutants"]:
        assert by_id[mutant["id"]]["op"] == mutant["op"]
        assert bool(by_id[mutant["id"]]["equivalent"]) is mutant["equivalent"]


def test_ledger_killed_by_count_equals_the_report(ledger, report):
    expected = sum(len(m["killed_by"]) for m in report["mutants"])
    assert expected > 0
    with open_ledger(ledger) as conn:
        assert count(conn, "MATCH ()-[r:KILLED_BY]->() RETURN count(r) AS n") == expected
        # Per-mutant, not just in aggregate: a scrambled mapping would still
        # pass a total.
        rows = conn.execute(
            "MATCH (m:Mutant)-[:KILLED_BY]->(c:Check) "
            "RETURN m.id AS id, collect(DISTINCT c.id) AS killed_by ORDER BY id"
        ).fetchall()
    by_id = {row["id"]: sorted(row["killed_by"]) for row in rows}
    for mutant in report["mutants"]:
        assert by_id.get(mutant["id"], []) == sorted(mutant["killed_by"])


def test_ledger_every_check_declares_at_least_one_read(ledger):
    with open_ledger(ledger) as conn:
        rows = conn.execute(
            "MATCH (c:Check) OPTIONAL MATCH (c)-[:READS]->(f:Footprint) "
            "RETURN c.id AS id, c.suite AS suite, c.clause AS clause, "
            "count(f) AS reads ORDER BY id"
        ).fetchall()
        total_footprints = count(conn, "MATCH (f:Footprint) RETURN count(f) AS n")
        keys = [r["key"] for r in conn.execute("MATCH (f:Footprint) RETURN f.key AS key")]
        all_keys = set(keys)
        stored = conn.execute(
            "MATCH (c:Check {id: 'G4-training'})-[:READS]->(f:Footprint) "
            "RETURN collect(f.key) AS keys"
        ).single()["keys"]

    assert {row["id"] for row in rows} == set(READS_BY_CHECK)
    for row in rows:
        assert row["reads"] >= 1, f"check {row['id']} declared no footprint"
        # The stored READ count is the declared one, not a deduplicated guess.
        assert row["reads"] == len(READS_BY_CHECK[row["id"]])
    # One Footprint node per key, shared by READERS and TOUCHERS alike: the
    # unguarded query joins on that shared node, so a duplicate would hide a
    # blind spot behind a matched pair.
    assert total_footprints == len(all_keys) == len(keys)
    assert ALL_READS <= all_keys
    assert sorted(stored) == sorted(READS_BY_CHECK["G4-training"])
    assert {row["suite"] for row in rows} == {"graph", "naive"}


def test_unguarded_invariant_matches_the_report_and_survives_a_reopen(ledger, report):
    expected_ids = {m["id"] for m in report["mutants"] if m["class"] == SURVIVED_UNGUARDED}
    assert expected_ids, "the fixture must produce blind spots for this test to mean anything"

    # First fresh connection.
    with open_ledger(ledger) as conn:
        first = unguarded_count(conn)
    assert first == len(expected_ids)

    # Second fresh connection, after the first was closed: nothing is cached in
    # a writer, so a difference here would be a real persistence bug.
    with open_ledger(ledger) as conn:
        second = unguarded_count(conn)
        survivors = conn.execute(
            "MATCH (m:Mutant) WHERE m.class STARTS WITH 'SURVIVED' "
            "RETURN m.id AS id, m.class AS class"
        ).fetchall()
    assert second == len(expected_ids)
    assert {
        row["id"] for row in survivors if row["class"] == SURVIVED_UNGUARDED
    } == expected_ids


def test_survivor_rows_and_coverage_rows_agree_with_the_report(ledger, report):
    with open_ledger(ledger) as conn:
        all_survivors = survivor_rows(conn)
        blind = survivor_rows(conn, unguarded_only=True)
        coverage = coverage_rows(conn)

    survivors_in_report = {
        m["id"] for m in report["mutants"] if m["class"].startswith("SURVIVED")
    }
    assert {row["id"] for row in all_survivors} == survivors_in_report
    assert {row["id"] for row in blind} == {
        m["id"] for m in report["mutants"] if m["class"] == SURVIVED_UNGUARDED
    }

    for row in blind:
        assert row["readers"] == []
        assert row["touches"]
    for row in all_survivors:
        touched = set(row["touches"])
        # `readers` are check ids: exactly the checks declaring a touched key.
        expected_readers = sorted(
            cid for cid, keys in READS_BY_CHECK.items() if keys & touched
        )
        assert row["readers"] == expected_readers
        assert bool(row["readers"]) == bool(touched & ALL_READS)
        assert row["class"] == (
            SURVIVED_UNGUARDED if not row["readers"] else "SURVIVED_GUARDED"
        )

    by_key = {row["footprint"]: row for row in coverage}
    # COVERAGE_QUERY walks Check-[:READS]->Footprint, so blind keys are absent.
    assert set(by_key) == ALL_READS
    covers = by_key["R:COVERS"]
    assert covers["checks"] == ["G1-coverage", "G3-isolation"]
    assert covers["mutants"] == sum(1 for m in report["mutants"] if "R:COVERS" in m["touches"])
    assert covers["killed"] > 0
    # `P:Machine.name` is a blind spot in this fixture: touched, never read.
    assert any("P:Machine.name" in m["touches"] for m in report["mutants"])
    assert "P:Machine.name" not in by_key


def test_explain_mutant_returns_the_spec_and_readers(ledger, report):
    survivor = next(m for m in report["mutants"] if m["class"] == SURVIVED_UNGUARDED)
    with open_ledger(ledger) as conn:
        info = explain_mutant(conn, survivor["id"])
        missing = explain_mutant(conn, "no-such-mutant")
    assert missing is None
    assert info["id"] == survivor["id"]
    assert info["op"] == survivor["op"]
    assert info["class"] == survivor["class"]
    assert info["touches"] == sorted(survivor["touches"])
    assert info["killed_by"] == sorted(survivor["killed_by"]) == []
    assert info["readers"] == []
    # The exact §5.3 spec survives a JSON round trip through the ledger.
    assert info["spec"] == survivor["spec"]


def test_write_ledger_replaces_an_existing_ledger(ledger, campaign):
    """One ledger describes one run; a second write must not append."""
    with open_ledger(ledger) as conn:
        before = count(conn, "MATCH (m:Mutant) RETURN count(m) AS n")
    write_ledger(ledger, campaign)
    with open_ledger(ledger) as conn:
        after = count(conn, "MATCH (m:Mutant) RETURN count(m) AS n")
        runs = count(conn, "MATCH (r:Run) RETURN count(r) AS n")
        run = conn.execute("MATCH (r:Run) RETURN r.id AS id, r.mutants AS n").single()
    assert after == before == len(campaign.mutants)
    assert runs == 1
    assert run["id"] == campaign.run_id
    assert run["n"] == len(campaign.mutants)


def test_summarise_counts_semantic_mutants_only(campaign, report):
    summary = campaign.summary
    assert summary == summarise(campaign.mutants, campaign.suite)
    equivalent = [m for m in campaign.mutants if m.equivalent]
    assert summary["semantic"] == len(campaign.mutants) - len(equivalent)
    assert summary["mutants"] == len(campaign.mutants) == len(report["mutants"])
    # The naive counter suite reads L:Annotation, so the equivalent add-node
    # control is a false alarm — the one outcome the eval measures.
    assert summary["classes"].get("EQUIVALENT_FALSE_ALARM", 0) == 1
    assert summary["classes"]["EQUIVALENT_OK"] >= 1
    assert summary["kill_rate_naive"] < summary["kill_rate_graph"]
    # Kill rates are fractions over the semantic mutants, so they cannot exceed 1.
    assert 0.0 <= summary["kill_rate_graph"] <= 1.0
    assert 0.0 <= summary["kill_rate_naive"] <= 1.0


def test_campaign_reports_a_clone_hash_equal_to_the_source_hash(campaign):
    """A campaign that rolled back every mutant leaves the clone untouched."""
    assert campaign.clone_hash == campaign.store_hash
    assert len(campaign.per_mutant_ms) == len(campaign.mutants)
    assert all(ms >= 0 for ms in campaign.per_mutant_ms)
    assert campaign.errors == []


def test_execute_campaign_does_not_write_to_the_source(store_path, checks_path, specs):
    from mutagraph.store import source_hash

    before = source_hash(store_path)
    execute_campaign(
        store_path=store_path,
        checks_path=checks_path,
        specs=specs[:3],
        run_id="no-write",
    )
    assert source_hash(store_path) == before


def test_descriptive_is_written_to_the_ledger_footprints(
    store_path, checks_path, tmp_path
):
    """The graph must carry `descriptive`, or no query can reproduce the CLI's count.

    The tool prints "12 blind spots" and "11 descriptive". A reader querying the
    ledger has to be able to apply the same rule, so the declaration belongs in the
    graph, not only in checks.json.
    """
    import json
    import pathlib

    import relate

    from mutagraph.classify import load_checks
    from mutagraph.ledger import write_ledger
    from mutagraph.runner import execute_campaign

    original = json.loads(pathlib.Path(checks_path).read_text())
    suite = load_checks(checks_path)
    property_keys = sorted({key for c in suite for key in c.reads if key.startswith("P:")})
    assert property_keys, "the fixture suite must read some property footprint"

    original["descriptive"] = [property_keys[0]]
    declared = tmp_path / "checks-descriptive.json"
    declared.write_text(json.dumps(original), encoding="utf-8")

    campaign = execute_campaign(
        store_path=store_path,
        checks_path=str(declared),
        specs=json.loads(json.dumps(SPECS)),
        run_id="descriptive-test",
    )
    ledger = tmp_path / "ledger"
    write_ledger(ledger, campaign)

    conn = relate.connect(str(ledger), read_only=True)
    try:
        rows = conn.execute(
            "MATCH (f:Footprint) WHERE coalesce(f.descriptive, false) "
            "RETURN f.key AS key ORDER BY key"
        ).fetchall()
        blind = conn.execute(
            "MATCH (m:Mutant {class: 'SURVIVED_UNGUARDED'})-[:TOUCHES]->(f:Footprint) "
            "WHERE NOT coalesce(f.descriptive, false) "
            "AND NOT EXISTS { (:Check)-[:READS]->(f) } "
            "RETURN count(DISTINCT m) AS n"
        ).single()["n"]
        unguarded_all = conn.execute(
            "MATCH (m:Mutant {class: 'SURVIVED_UNGUARDED'}) RETURN count(m) AS n"
        ).single()["n"]
    finally:
        conn.close()

    # Exactly the declared key, so the query filter is not a guess.
    assert [r["key"] for r in rows] == [property_keys[0]]
    assert unguarded_all > 0, "the fixture must produce unguarded survivors"
    # The documented query can only narrow, never widen, the unguarded count.
    assert blind <= unguarded_all


def test_a_rebuilt_campaign_keeps_the_descriptive_declaration(store_path, checks_path, campaign, tmp_path):
    """A report re-rendered from the ledger must count blind spots the same way.

    `suggest --html-after` rebuilds the campaign from the ledger instead of re-running
    the mutants. If the rebuild drops `descriptive`, the annotated page prints the raw
    unguarded total under the "Blind spots" label -- 23 where the CLI says 12 -- which
    is the two-meanings bug in a different file.
    """
    import json
    import pathlib

    from mutagraph.ledger import campaign_from_ledger, write_ledger
    from mutagraph.runner import execute_campaign

    original = json.loads(pathlib.Path(checks_path).read_text())
    suite = load_checks(checks_path)
    keys = sorted({key for check in suite for key in check.reads if key.startswith("P:")})
    original["descriptive"] = keys[:2]
    declared = tmp_path / "checks-d.json"
    declared.write_text(json.dumps(original), encoding="utf-8")

    fresh = execute_campaign(
        store_path=store_path,
        checks_path=str(declared),
        specs=json.loads(json.dumps(SPECS)),
        run_id="rebuild-test",
    )
    ledger = tmp_path / "ledger"
    write_ledger(ledger, fresh)

    rebuilt = campaign_from_ledger(str(ledger))
    assert tuple(rebuilt.suite.descriptive) == tuple(sorted(original["descriptive"]))
    # And the summaries agree, which is what the report renders.
    assert summarise(rebuilt.mutants, rebuilt.suite) == summarise(
        fresh.mutants, fresh.suite
    )


def test_the_committed_sample_ledger_regenerates_byte_for_byte(tmp_path):
    """`examples/loto/sample-ledger/` is a committed store judges can open.

    It is only useful if it is honest and reproducible: the same command, on the same
    store and suite, must produce the same bytes. `SOURCE_DATE_EPOCH` pins the two
    non-deterministic fields (the run's `created` stamp and its id suffix), which is
    the same variable reproducible-build tooling uses.
    """
    import filecmp
    import os
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    committed = root / "examples" / "loto" / "sample-ledger"
    assert (committed / "graph.json").is_file(), "the sample ledger is not committed"

    store = root / "examples" / "loto" / "plant.rl"
    from mutagraph.cli import main

    if not store.is_file():
        assert main(
            ["build-demo", "--domain", "loto", "--store", str(store), "--force"]
        ) == 0

    fresh = tmp_path / "regen"
    # The two non-deterministic fields are both pinned by SOURCE_DATE_EPOCH.
    os.environ["SOURCE_DATE_EPOCH"] = "1790000000"
    try:
        code = main(
            [
                "run",
                "--store", str(store),
                "--checks", str(root / "examples" / "loto" / "checks.json"),
                "--seed", "7", "--n", "120",
                "--ledger", str(fresh),
                "--report", str(tmp_path / "r.json"),
                "--quiet",
            ]
        )
    finally:
        os.environ.pop("SOURCE_DATE_EPOCH", None)
    assert code == 0

    compared = filecmp.dircmp(committed, fresh)
    diffs = _tree_differences(compared)
    assert not diffs, f"the committed sample ledger is stale: {diffs}"


def _tree_differences(cmp, prefix=""):
    """Every file that differs or exists on one side, recursively."""
    diffs = [prefix + name for name in cmp.diff_files]
    diffs += [prefix + name for name in cmp.left_only]
    diffs += [prefix + name for name in cmp.right_only]
    for name, sub in cmp.subdirs.items():
        if name == "__pycache__":
            continue
        diffs += _tree_differences(sub, prefix + name + "/")
    return diffs


def test_the_committed_sample_ledger_opens_read_only_from_any_directory(tmp_path):
    """A committed store that a clone cannot open is worse than no store.

    This is not the same as "the file exists": a `.gitignore` rule can drop a file that
    a store needs (the WAL segment, here), leaving a tree that works where it was
    created and fails everywhere else. So this test copies only *committed* files --
    `git ls-files` -- into a fresh directory and opens that.
    """
    import os
    import pathlib
    import shutil
    import subprocess

    import relate

    root = pathlib.Path(__file__).resolve().parents[1]
    src = root / "examples" / "loto" / "sample-ledger"
    if not (src / "graph.json").is_file():
        import pytest

        pytest.skip("the sample ledger is not present")

    # `git ls-files` needs a work tree, and this test also has to pass in an exported
    # copy (git archive, no .git) -- which is exactly how the screenshot renderer and a
    # release tarball see the repo.
    tracked_proc = subprocess.run(
        ["git", "ls-files", str(src.relative_to(root))],
        cwd=root, capture_output=True, text=True,
    )
    if tracked_proc.returncode == 0 and tracked_proc.stdout.split():
        tracked = tracked_proc.stdout.split()
    else:
        # No git metadata: everything present in the directory stands in for "tracked".
        # The WAL-segment bug this test guards against shows up either way, because the
        # missing file is missing from the tree that gets copied.
        tracked = [
            str(path.relative_to(root))
            for path in sorted(src.rglob("*"))
            if path.is_file()
        ]
        assert tracked, "no files for the sample ledger"

    # The files are copied *under* clone/, keyed by their path relative to the store,
    # so the directory that gets opened is `clone` itself.
    clone = tmp_path / "from-git-only"
    rel_to_store = src.relative_to(root)
    for rel in tracked:
        target = clone / pathlib.Path(rel).relative_to(rel_to_store)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, target)

    os.environ["DO_NOT_TRACK"] = "1"
    conn = relate.connect(str(clone), read_only=True)
    try:
        count = conn.execute("MATCH (n) RETURN count(n) AS n").single()["n"]
    finally:
        conn.close()
    assert count == 179, f"expected the 179-node ledger, got {count}"
