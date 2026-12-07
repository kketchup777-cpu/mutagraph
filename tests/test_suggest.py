"""``mutagraph suggest``: deterministic output, safe writes, verified lift.

Every test here drives the real miner against the self-contained plant store
from ``conftest.py``. Suggestions are mined from one ledger fixture that is
**copied per test**, because ``suggest`` writes ``(:Suggestion)`` nodes into the
ledger it reads from; without the copy one test's write-back would change the
evidence the next test mines, and the byte-identical assertions would be
meaningless.

The checks document used here is ``conftest.CHECKS`` minus ``N2``. ``N2`` reads
``L:Annotation`` and therefore fires on an ``EQ_ADD_NODE`` control — a real,
pre-existing false alarm. ``suggest --verify`` refuses to ship a suite in which
any equivalent control fires, so leaving ``N2`` in would make every verify run
exit 4 for a reason that has nothing to do with the proposals under test.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil

import pytest

from mutagraph import suggest as suggest_mod
from mutagraph.cli import EXIT_OK, EXIT_USAGE, main
from mutagraph.generate import generate_specs
from mutagraph.ledger import open_ledger, write_ledger
from mutagraph.runner import execute_campaign
from mutagraph.store import open_read_only, source_hash
from mutagraph.synth import synthesize_proposals

GUARD_PREFIXES = ("L:", "R:", "P:", "RP:")

# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def base_checks(tmp_path_factory) -> str:
    """``conftest.CHECKS`` minus ``N2``, written to a module-scoped file.

    ``N2`` reads ``L:Annotation`` and therefore "kills" an ``EQ_ADD_NODE``
    control — a real, pre-existing false alarm. Keeping it would make
    ``--verify`` exit 4 for a reason that has nothing to do with the proposals.
    """
    from conftest import CHECKS

    document = {
        "params": dict(CHECKS["params"]),
        "checks": [c for c in CHECKS["checks"] if c["id"] != "N2-annotation-count"],
    }
    path = tmp_path_factory.mktemp("base-checks") / "checks.json"
    path.write_text(json.dumps(document, indent=1), encoding="utf-8")
    return str(path)


@pytest.fixture(scope="module")
def deck_specs(clean_index) -> list[dict]:
    """A 30-mutant generated deck: every operator, six real blind spots."""
    return generate_specs(clean_index, seed=7, n=30)


@pytest.fixture(scope="module")
def deck_path(tmp_path_factory, deck_specs) -> str:
    path = tmp_path_factory.mktemp("deck") / "deck.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        for spec in deck_specs:
            fh.write(json.dumps(spec, sort_keys=True) + "\n")
    return str(path)


@pytest.fixture(scope="module")
def campaign30(store_path, base_checks, deck_specs):
    """One campaign over the generated deck, in memory — the ledger's source."""
    return execute_campaign(
        store_path=store_path,
        checks_path=base_checks,
        specs=json.loads(json.dumps(deck_specs)),
        run_id="suggest-test-run",
    )


@pytest.fixture(scope="module")
def pristine_ledger(campaign30, tmp_path_factory) -> str:
    """The ledger ``suggest`` learns from. Tests copy it, never share it."""
    path = str(tmp_path_factory.mktemp("pristine") / "ledger")
    write_ledger(path, campaign30)
    return path


@pytest.fixture()
def ledger(pristine_ledger, tmp_path) -> str:
    """A private copy of the ledger, so ``(:Suggestion)`` writes cannot leak."""
    path = str(tmp_path / "ledger")
    shutil.copytree(pristine_ledger, path)
    return path


@pytest.fixture()
def original_checks(base_checks) -> dict:
    with open(base_checks, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def read_json(path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def suggest_main(store_path, checks_path, ledger_path, out_path, *extra) -> int:
    return main(
        [
            "suggest",
            "--store", store_path,
            "--checks", checks_path,
            "--ledger", ledger_path,
            "--out", str(out_path),
            *extra,
        ]
    )


def greedy_selection(proposals: list[dict], k: int) -> list[dict]:
    """An independent implementation of the documented greedy rule.

    Pick the rule that adds the most not-yet-covered footprints; on a tie take
    the smallest id. Deliberately written from the docstring, not imported.
    """
    remaining = list(proposals)
    chosen: list[dict] = []
    covered: set[str] = set()
    while remaining and len(chosen) < k:
        best_width = max(len(set(p["guards"]) - covered) for p in remaining)
        tied = [p for p in remaining if len(set(p["guards"]) - covered) == best_width]
        pick = min(tied, key=lambda p: p["id"])
        chosen.append(pick)
        covered |= set(pick["guards"])
        remaining.remove(pick)
    return chosen


KPI_RE = re.compile(
    r"<div class='kpi'><div class='n(?: [a-z]+)?'>(.*?)</div>"
    r"<div class='k'>(.*?)</div></div>"
)


def kpis(html: str) -> list[tuple[str, str]]:
    return KPI_RE.findall(html)


def count_suggestions(ledger_path: str) -> int:
    """How many ``(:Suggestion)`` nodes the ledger holds (connection closed)."""
    with open_ledger(ledger_path) as conn:
        try:
            row = conn.execute("MATCH (s:Suggestion) RETURN count(s) AS n").single()
        except Exception:  # noqa: BLE001 - an empty ledger may not have the label
            return 0
    return int(row["n"]) if row else 0


# ---------------------------------------------------------------------------
# 1. byte-identical output across runs
# ---------------------------------------------------------------------------


def test_suggest_output_is_byte_identical_across_runs(
    store_path, base_checks, ledger, original_checks, tmp_path
):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"

    assert suggest_main(store_path, base_checks, ledger, first) == EXIT_OK
    assert suggest_main(store_path, base_checks, ledger, second) == EXIT_OK

    assert first.is_file() and second.is_file()
    assert first.read_bytes() == second.read_bytes()

    document = read_json(first)
    n_original = len(original_checks["checks"])
    # The input suite is preserved verbatim and the proposals are appended.
    assert document["checks"][:n_original] == original_checks["checks"]
    assert len(document["checks"]) > n_original


# ---------------------------------------------------------------------------
# 2. never overwrite
# ---------------------------------------------------------------------------


def test_suggest_refuses_to_overwrite_an_existing_file(
    store_path, base_checks, ledger, tmp_path, capsys
):
    occupied = tmp_path / "occupied.json"
    sentinel = b'{"checks": [], "note": "hand written"}\n'
    occupied.write_bytes(sentinel)

    assert suggest_main(store_path, base_checks, ledger, occupied) == EXIT_USAGE
    assert "refusing to overwrite" in capsys.readouterr().err
    # Nothing was touched: not truncated, not rewritten, not appended to.
    assert occupied.read_bytes() == sentinel

    fresh = tmp_path / "fresh.json"
    assert suggest_main(store_path, base_checks, ledger, fresh) == EXIT_OK
    written = fresh.read_bytes()
    assert written
    capsys.readouterr()

    # A second run against the same path is refused, on the same rule.
    assert suggest_main(store_path, base_checks, ledger, fresh) == EXIT_USAGE
    assert "refusing to overwrite" in capsys.readouterr().err
    assert fresh.read_bytes() == written


# ---------------------------------------------------------------------------
# 3. the source store is never written
# ---------------------------------------------------------------------------


def test_suggest_leaves_the_source_store_byte_identical(
    store_path, base_checks, ledger, deck_path, tmp_path
):
    before = source_hash(store_path)

    assert suggest_main(store_path, base_checks, ledger, tmp_path / "plain.json") == EXIT_OK
    assert source_hash(store_path) == before

    # --verify replays the whole deck twice, so it is the run that could
    # plausibly leave a mark on the source.
    code = suggest_main(
        store_path,
        base_checks,
        ledger,
        tmp_path / "verified.json",
        "--verify",
        "--spec",
        deck_path,
        "--json",
    )
    assert code == EXIT_OK
    assert source_hash(store_path) == before


# ---------------------------------------------------------------------------
# 4. determinism + the miner's core safety property
# ---------------------------------------------------------------------------


def test_augmented_checks_are_deterministic_and_clean_valid(
    store_path, base_checks, ledger, original_checks, tmp_path
):
    outs = [tmp_path / "a.json", tmp_path / "b.json"]
    for out in outs:
        assert suggest_main(store_path, base_checks, ledger, out, "--json") == EXIT_OK

    n_original = len(original_checks["checks"])
    runs = []
    for out in outs:
        added = read_json(out)["checks"][n_original:]
        runs.append([(check["id"], check["cypher"]) for check in added])

    assert runs[0], "the fixture ledger must yield proposals"
    assert runs[0] == runs[1]
    # Ids are derived from the Cypher text, so a duplicated query would collide.
    ids = [cid for cid, _ in runs[0]]
    assert len(set(ids)) == len(ids)
    for cid, cypher in runs[0]:
        body = cid[len("S-"):]
        family, _, digest = body.rpartition("-")
        assert family in {"degree", "edge-floor", "label-floor", "path", "profile",
                          "reference", "role-value", "event-order"}
        assert digest == hashlib.sha256(cypher.encode()).hexdigest()[:16]
        assert cid == f"S-{family}-{digest}"

    # The core safety property: every emitted rule holds on the clean graph.
    params = read_json(base_checks).get("params") or {}
    with open_read_only(store_path) as conn:
        for cid, cypher in runs[0]:
            rows = conn.execute(cypher, params).fetchall()
            assert rows == [], f"proposal {cid} already fires on the clean graph"


# ---------------------------------------------------------------------------
# 5. ledger write-back
# ---------------------------------------------------------------------------


def test_suggestions_are_written_back_to_the_ledger(
    store_path, base_checks, ledger, tmp_path, capsys
):
    out = tmp_path / "augmented.json"
    assert suggest_main(store_path, base_checks, ledger, out, "--json") == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    added = document["added"]
    assert added > 0

    with open_ledger(ledger) as conn:
        suggestion_count = conn.execute(
            "MATCH (s:Suggestion) RETURN count(s) AS n"
        ).single()["n"]
        guardless = conn.execute(
            "MATCH (s:Suggestion) WHERE NOT EXISTS { (s)-[:GUARDS]->(:Footprint) } "
            "RETURN count(s) AS n"
        ).single()["n"]
        guards = conn.execute(
            "MATCH (s:Suggestion)-[:GUARDS]->(f:Footprint) "
            "RETURN s.id AS id, f.key AS key ORDER BY id, key"
        ).fetchall()
        reads = {
            row["key"]
            for row in conn.execute(
                "MATCH (:Check)-[:READS]->(f:Footprint) RETURN DISTINCT f.key AS key"
            ).fetchall()
        }
        touches = {
            row["key"]
            for row in conn.execute(
                "MATCH (:Mutant)-[:TOUCHES]->(f:Footprint) RETURN DISTINCT f.key AS key"
            ).fetchall()
        }

    assert suggestion_count == added
    assert guardless == 0
    assert len({row["id"] for row in guards}) == added
    assert guards, "GUARDS edges were not written"

    vocabulary = reads | touches
    assert vocabulary, "the ledger must declare some footprint vocabulary"
    for row in guards:
        assert row["key"] in vocabulary
        assert row["key"].startswith(GUARD_PREFIXES)

    # Every guard key the JSON document reports is also in the graph, and no
    # suggestion guards a footprint it did not claim.
    by_id: dict[str, list[str]] = {}
    for row in guards:
        by_id.setdefault(row["id"], []).append(row["key"])
    assert set(by_id) == {p["id"] for p in document["proposals"]}
    for proposal in document["proposals"]:
        assert sorted(proposal["guards"]) == by_id[proposal["id"]]
        assert proposal["guards"]


# ---------------------------------------------------------------------------
# 6. --max-rules
# ---------------------------------------------------------------------------


def test_max_rules_keeps_the_greediest_checks(
    store_path, base_checks, ledger, original_checks, tmp_path
):
    # Mining is read-only on the ledger, so this does not disturb the copy.
    _, proposals = synthesize_proposals(
        store_path, original_checks, ledger=ledger
    )
    assert len(proposals) >= 4, "need several proposals for a greedy test"
    k = max(2, len(proposals) // 3)
    assert k < len(proposals)

    out = tmp_path / "capped.json"
    assert suggest_main(store_path, base_checks, ledger, out, "--max-rules", str(k)) == EXIT_OK

    document = read_json(out)
    assert len(document["checks"]) == len(original_checks["checks"]) + k
    assert document["checks"][: len(original_checks["checks"])] == original_checks["checks"]

    emitted = document["checks"][len(original_checks["checks"]):]
    emitted_ids = [check["id"] for check in emitted]
    assert len(set(emitted_ids)) == k

    expected = greedy_selection(proposals, k)
    expected_ids = [p["id"] for p in expected]
    assert len(expected_ids) == k
    assert set(emitted_ids) == set(expected_ids)
    # Kept rules stay in mining order inside the document, so the file diff
    # against an uncapped run is a pure deletion.
    assert emitted_ids == [p["id"] for p in proposals if p["id"] in set(expected_ids)]

    # The greedy claim, checked from the docstring: first pick covers the most
    # distinct footprints, ties by id.
    widths = {p["id"]: len(set(p["guards"])) for p in proposals}
    widest = max(widths.values())
    first = expected_ids[0]
    assert widths[first] == widest
    assert first == min(i for i, w in widths.items() if w == widest)

    # And it is greedy at every step, not just the first. The candidate pool
    # shrinks exactly as the implementation's does, so an already-chosen id can
    # never be re-picked and the tie set is the real one.
    pool = {p["id"]: p for p in proposals}
    covered: set[str] = set()
    for pid in expected_ids:
        gained = len(set(pool[pid]["guards"]) - covered)
        best = max(len(set(p["guards"]) - covered) for p in pool.values())
        assert gained == best, f"{pid} gains {gained}, a wider rule was available"
        tied = [i for i, p in pool.items() if len(set(p["guards"]) - covered) == best]
        assert pid == min(tied), "a tie was not broken by id"
        covered |= set(pool[pid]["guards"])
        pool.pop(pid)
    # Greedy coverage is the union of the chosen rules' footprints.
    assert covered == set().union(*(set(p["guards"]) for p in expected))


def test_max_rules_zero_appends_nothing(store_path, base_checks, ledger, original_checks, tmp_path):
    out = tmp_path / "none.json"
    assert suggest_main(store_path, base_checks, ledger, out, "--max-rules", "0") == EXIT_OK

    document = read_json(out)
    # A byte-level comparison: the "no rules" document is the input document.
    assert document == original_checks
    assert document["checks"] == original_checks["checks"]
    assert len(document["checks"]) == len(original_checks["checks"])


# ---------------------------------------------------------------------------
# 7. --verify numbers
# ---------------------------------------------------------------------------


def test_verify_reports_the_same_before_numbers_and_no_new_false_alarms(
    store_path, base_checks, ledger, deck_path, deck_specs, campaign30, tmp_path, capsys
):
    out = tmp_path / "verified.json"
    code = suggest_main(
        store_path,
        base_checks,
        ledger,
        out,
        "--verify",
        "--spec",
        deck_path,
        "--json",
    )
    assert code == EXIT_OK
    document = json.loads(capsys.readouterr().out)
    verify = document["verify"]
    before, after = verify["before"], verify["after"]

    # "before" is the ordinary campaign over the same deck, not a new metric.
    plain = campaign30.summary
    assert verify["mutants"] == len(deck_specs) == len(campaign30.mutants)
    assert before["checks"] == len(campaign30.suite)
    assert before["semantic"] == plain["semantic"]
    assert before["graph_killed"] == plain["graph_kills"]
    assert before["unguarded"] == plain["classes"].get("SURVIVED_UNGUARDED", 0)
    assert before["equivalent_false_alarm"] == plain["classes"].get(
        "EQUIVALENT_FALSE_ALARM", 0
    )

    # The lift is a lift: more graph kills, no fewer.
    assert after["graph_killed"] >= before["graph_killed"]
    assert after["unguarded"] <= before["unguarded"]
    assert after["equivalent_false_alarm"] <= before["equivalent_false_alarm"]
    assert verify["new_false_alarms"] == 0
    assert after["checks"] == before["checks"] + document["added"]
    assert after["checks"] == len(read_json(out)["checks"])

    # Both passes replayed the identical deck against the identical store.
    assert verify["unpaired_trials"] == []
    assert verify["source_hash_before"] == verify["source_hash_after"]


def test_verify_seed_deck_matches_a_plain_campaign(
    store_path, base_checks, ledger, deck_specs, campaign30, tmp_path, capsys
):
    """The generated deck path reports the same baseline as a direct campaign."""
    out = tmp_path / "seeded.json"
    code = suggest_main(
        store_path,
        base_checks,
        ledger,
        out,
        "--verify",
        "--seed",
        "7",
        "--n",
        str(len(deck_specs)),
        "--json",
    )
    assert code == EXIT_OK
    verify = json.loads(capsys.readouterr().out)["verify"]

    plain = campaign30.summary
    assert verify["before"]["semantic"] == plain["semantic"]
    assert verify["before"]["graph_killed"] == plain["graph_kills"]
    assert verify["before"]["classes"] == plain["classes"]
    assert verify["after"]["graph_killed"] >= verify["before"]["graph_killed"]
    assert verify["after"]["unguarded"] <= verify["before"]["unguarded"]
    assert verify["new_false_alarms"] == 0


# ---------------------------------------------------------------------------
# 8. --json stdout is exactly one document
# ---------------------------------------------------------------------------


def test_json_stdout_is_pure_json(
    store_path, base_checks, ledger, deck_path, tmp_path, capsys
):
    plain_out = tmp_path / "plain.json"
    assert suggest_main(store_path, base_checks, ledger, plain_out, "--json") == EXIT_OK
    plain = json.loads(capsys.readouterr().out)
    assert plain["added"] > 0
    assert set(plain["proposals"][0]) == {"id", "family", "guards", "reads"}
    assert "verify" not in plain

    verified_out = tmp_path / "verified.json"
    code = suggest_main(
        store_path,
        base_checks,
        ledger,
        verified_out,
        "--json",
        "--verify",
        "--spec",
        deck_path,
    )
    captured = capsys.readouterr()
    assert code == EXIT_OK
    # `json.loads` over the whole stream fails on any second document or banner.
    verified = json.loads(captured.out)
    assert isinstance(verified, dict)
    assert set(verified) == set(plain) | {"verify"}
    assert verified["added"] == plain["added"]


# ---------------------------------------------------------------------------
# 9. exit 4 on an equivalent control that fires after augmentation
# ---------------------------------------------------------------------------


def test_equivalent_control_firing_after_augmentation_exits_4(
    store_path, base_checks, ledger, original_checks, tmp_path, capsys
):
    """Real-miner approach, not a hand-built ``augmented`` dict.

    The ledger's survivor evidence includes ``P:Procedure.revised``, so mining
    emits a profile rule that pins that property's observed range. An
    ``EQ_SET_COSMETIC`` control that rewrites exactly that property changed
    nothing semantic, so the *new* rule firing on it is overfitting — the one
    thing ``suggest`` exists to refuse to ship. ``N2`` is absent from this
    checks file, so the alarm cannot be pre-existing, and nothing here hopes
    for a lucky seed: the ledger, the deck and the mined guards are all fixed.
    """
    deck = tmp_path / "eq-deck.jsonl"
    specs = [
        {
            "id": "eq-cosmetic",
            "op": "EQ_SET_COSMETIC",
            "uid": "P1",
            "key": "revised",
            "value": "2020-01-01",
        },
        {"id": "sem-del-rel", "op": "DEL_REL", "rid": "c2"},
    ]
    deck.write_text(
        "".join(json.dumps(spec) + "\n" for spec in specs), encoding="utf-8"
    )

    # Mechanism first: the mined document, replayed, introduces the alarm.
    augmented, proposals = synthesize_proposals(
        store_path, original_checks, ledger=ledger
    )
    assert any("P:Procedure.revised" in p["guards"] for p in proposals)
    result = suggest_mod.verify_lift(store_path, base_checks, augmented, specs)
    assert result["before"]["equivalent_false_alarm"] == 0
    assert result["new_false_alarms"] > 0
    assert result["after"]["equivalent_false_alarm"] > result["before"][
        "equivalent_false_alarm"
    ]

    # Then the command contract: exit 4, and nothing adoptable left behind.
    out = tmp_path / "eq-augmented.json"
    before_nodes = count_suggestions(ledger)
    code = suggest_main(
        store_path, base_checks, ledger, out, "--verify", "--spec", str(deck)
    )
    captured = capsys.readouterr()

    assert code == suggest_mod.EXIT_FALSE_ALARM == 4
    assert "equivalent control" in captured.err
    # The diagnosis names the new checks as the cause, because the old suite was
    # clean — otherwise an operator cannot tell overfitting from a pre-existing
    # false positive.
    assert "new checks" in captured.err
    assert not out.exists(), "a rejected augmentation must not write a checks file"
    assert count_suggestions(ledger) == before_nodes


# ---------------------------------------------------------------------------
# 10. CLI argument validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--spec", "deck.jsonl"], "--spec/--seed only make sense with --verify"),
        (["--seed", "7"], "--spec/--seed only make sense with --verify"),
        (
            ["--verify", "--spec", "deck.jsonl", "--seed", "7", "--n", "4"],
            "exactly one of --spec DECK or --seed N",
        ),
        (["--verify"], "exactly one of --spec DECK or --seed N"),
        (["--verify", "--seed", "7"], "--verify --seed needs --n"),
    ],
)
def test_verify_flag_combinations_are_usage_errors(
    store_path, base_checks, ledger, tmp_path, capsys, extra, message
):
    out = tmp_path / "never.json"
    assert suggest_main(store_path, base_checks, ledger, out, *extra) == EXIT_USAGE
    assert message in capsys.readouterr().err
    assert not out.exists(), "a rejected invocation must not create an output file"


def test_negative_max_rules_is_a_usage_error(store_path, base_checks, ledger, tmp_path, capsys):
    out = tmp_path / "never.json"
    assert suggest_main(store_path, base_checks, ledger, out, "--max-rules", "-1") == EXIT_USAGE
    assert "--max-rules must be >= 0" in capsys.readouterr().err
    assert not out.exists()


def test_missing_store_checks_or_ledger_is_a_usage_error(
    store_path, base_checks, ledger, tmp_path, capsys
):
    out = tmp_path / "never.json"

    assert suggest_main(str(tmp_path / "ghost.rl"), base_checks, ledger, out) == EXIT_USAGE
    assert "store not found" in capsys.readouterr().err

    # The store is fine here, so this exercises the checks-file guard itself.
    code = suggest_main(store_path, str(tmp_path / "nope.json"), ledger, out)
    assert code == EXIT_USAGE
    assert "checks file not found" in capsys.readouterr().err

    ghost_ledger = str(tmp_path / "no-ledger")
    assert suggest_main(store_path, base_checks, ghost_ledger, out) == EXIT_USAGE
    assert "ledger not found" in capsys.readouterr().err

    assert not out.exists(), "no rejected invocation may create an output file"


# ---------------------------------------------------------------------------
# 11. --html annotation without moving the numbers
# ---------------------------------------------------------------------------


def test_html_report_is_annotated_and_keeps_its_kpis(
    store_path, base_checks, ledger, deck_path, campaign30, tmp_path, capsys
):
    html = tmp_path / "out" / "report.html"
    report = tmp_path / "out" / "report.json"
    run_ledger = tmp_path / "run-ledger"
    assert (
        main(
            [
                "run",
                "--store", store_path,
                "--checks", base_checks,
                "--spec", deck_path,
                "--ledger", str(run_ledger),
                "--report", str(report),
                "--html", str(html),
                "--run-id", "suggest-test-run",
                "--quiet",
            ]
        )
        == EXIT_OK
    )
    capsys.readouterr()
    before_html = html.read_text(encoding="utf-8")
    before_kpis = kpis(before_html)
    assert before_kpis, "the run's report should render KPI tiles"
    assert "proposed:" not in before_html

    out = tmp_path / "run-augmented.json"
    assert suggest_main(store_path, base_checks, str(run_ledger), out, "--html", str(html)) == EXIT_OK
    capsys.readouterr()

    after_html = html.read_text(encoding="utf-8")
    assert "proposed:" in after_html

    # The re-render is rebuilt from the ledger, so the numbers must not move —
    # an empty campaign would silently produce a zeroed report.
    after_kpis = kpis(after_html)
    assert after_kpis == before_kpis
    values = {label: value for value, label in after_kpis}
    # DESIGN.md §3.2: the four KPI tiles are rates and counts, not totals; the
    # mutant/semantic totals live in the metadata line.
    assert set(values) == {
        "caught by graph rules",
        "caught by count rules",
        "blind-spot mutants",
        "harmless changes ignored",
    }
    assert values["blind-spot mutants"].isdigit()
    assert "%" in values["caught by graph rules"]
    meta = re.search(r"<p class='meta'>(.*?)</p>", after_html, re.S)
    assert meta, "the metadata line must render"
    assert f"{len(campaign30.mutants)} mutants" in meta.group(1)


# ---------------------------------------------------------------------------
# 12. the clone discipline, asserted directly
# ---------------------------------------------------------------------------


def test_synthesize_works_on_a_clone_not_the_source(
    store_path, base_checks, ledger, original_checks, monkeypatch
):
    """``synthesize`` must reach the graph through ``store.working_copy``.

    Opening the source **read-only** is legitimate — ``copy_store`` has to read
    it to copy it. What must never happen is the source being opened *writable*,
    and the miner running its queries against the source rather than a private
    clone. This records both: every ``connect`` call and its ``read_only`` flag,
    then asserts (a) the source is never opened writable, and (b) mining still
    happens somewhere else, under a temporary directory.
    """
    import relate as relate_module

    opened: list[tuple[str, bool]] = []
    real_connect = relate_module.connect

    def recording_connect(database=":memory:", *args, **kwargs):
        opened.append((str(database), bool(kwargs.get("read_only", False))))
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(suggest_mod.relate, "connect", recording_connect)
    synthesize_proposals(store_path, original_checks, ledger=ledger)

    source = os.path.abspath(store_path)
    real_source = os.path.realpath(store_path)
    writable_on_source = [
        path
        for path, read_only in opened
        if not read_only
        and (os.path.abspath(path) == source or os.path.realpath(path) == real_source)
    ]
    assert not writable_on_source, (
        f"the source store was opened writable: {writable_on_source}"
    )

    # Mining must have run against a clone, not the user's store.
    clones = [
        path
        for path, _ in opened
        if path.endswith(".rl")
        and os.path.abspath(path) != source
        and os.path.realpath(path) != real_source
    ]
    assert clones, f"mining never opened a clone; saw {opened}"
    for path in clones:
        assert "mutagraph-" in os.path.abspath(path) or "tmp" in os.path.abspath(path).lower()
