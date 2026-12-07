"""Requirement 3 + 6: rollback across a whole batch, and byte-stability.

The generator and the report both make a promise the eval measures: the same
seed and the same store give the same bytes. These tests hold the promise to
``json.dumps(..., sort_keys=True)`` and nothing weaker.
"""

from __future__ import annotations

import json

from mutagraph.generate import generate_specs, op_mix
from mutagraph.ops import OPS, apply_mutation
from mutagraph.report import build_report
from mutagraph.runner import execute_campaign
from mutagraph.store import canonical_dump, store_hash

SEED = 7
N = 14


def report_body(campaign) -> str:
    """The report without the one field §5.4 says may move."""
    report = build_report(campaign)
    report.pop("timings")
    return json.dumps(report, sort_keys=True)


# ---------------------------------------------------------------------------
# requirement 3: a whole generated batch rolls back cleanly
# ---------------------------------------------------------------------------


def test_rollback_restores_the_hash_across_a_generated_batch(work, clean_index):
    specs = generate_specs(clean_index, seed=SEED, n=N)
    assert len(specs) == N
    # The generators guarantee operator diversity, so this is not a one-op run.
    assert len({s["op"] for s in specs}) >= 4

    before = store_hash(work.conn)
    before_dump = canonical_dump(work.conn)
    hashes = []
    for spec in specs:
        work.conn.autocommit = False
        try:
            touches = apply_mutation(work.conn, spec)
            assert touches, f"{spec['id']} touched nothing"
            assert canonical_dump(work.conn) != before_dump, (
                f"{spec['id']} ({spec['op']}) was a no-op on the store"
            )
        finally:
            work.conn.rollback()
            work.conn.autocommit = True
        hashes.append(store_hash(work.conn))

    assert set(hashes) == {before}, "a mutant leaked out of its transaction"
    assert canonical_dump(work.conn) == before_dump


def test_every_generated_spec_is_legal_and_uses_a_known_op(clean_index):
    specs = generate_specs(clean_index, seed=SEED, n=40)
    assert len(specs) == 40
    assert {s["op"] for s in specs} <= set(OPS)
    assert len({s["id"] for s in specs}) == 40
    # Equivalent controls are a deliberate slice of the mix, not an accident.
    assert [s for s in specs if s["op"].startswith("EQ_")]
    # Equivalence is declared by the operator, never claimed in the file.
    assert all(s["equivalent"] is False for s in specs)
    # And the planned mix is at least four operators wide at this size.
    assert len(op_mix(40)) >= 4


# ---------------------------------------------------------------------------
# requirement 6a: seeded generation is byte-identical
# ---------------------------------------------------------------------------


def test_generate_specs_is_identical_for_the_same_seed(clean_index):
    first = generate_specs(clean_index, seed=SEED, n=N)
    second = generate_specs(clean_index, seed=SEED, n=N)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    # And the ordering itself is stable, not merely the set of specs.
    assert [s["id"] for s in first] == [s["id"] for s in second]


def test_generate_specs_differs_for_a_different_seed(clean_index):
    seven = generate_specs(clean_index, seed=7, n=N)
    eight = generate_specs(clean_index, seed=8, n=N)
    assert json.dumps(seven, sort_keys=True) != json.dumps(eight, sort_keys=True)
    # Ids follow the seed, so a report can never be mistaken for another run's.
    assert all(s["id"].startswith("s7-") for s in seven)
    assert all(s["id"].startswith("s8-") for s in eight)


def test_generate_specs_does_not_mutate_the_index(clean_index):
    snapshot = json.dumps(clean_index, sort_keys=True, default=str)
    generate_specs(clean_index, seed=SEED, n=10)
    assert json.dumps(clean_index, sort_keys=True, default=str) == snapshot


# ---------------------------------------------------------------------------
# requirement 6b: two campaigns over the same specs report identical bytes
# ---------------------------------------------------------------------------


def test_two_campaigns_over_the_same_specs_are_byte_identical(
    store_path, checks_path, clean_index
):
    specs = generate_specs(clean_index, seed=SEED, n=N)
    common = dict(store_path=store_path, checks_path=checks_path, run_id="determinism")

    first = execute_campaign(specs=json.loads(json.dumps(specs)), **common)
    second = execute_campaign(specs=json.loads(json.dumps(specs)), **common)

    assert report_body(first) == report_body(second)
    # Timings are allowed to move, but the shape of the array is not.
    assert len(first.per_mutant_ms) == len(second.per_mutant_ms) == len(specs)
    # The clone is untouched after both runs, so nothing leaked between them.
    assert first.clone_hash == second.clone_hash == first.store_hash


def test_report_mutants_follow_spec_order(store_path, checks_path, specs):
    campaign = execute_campaign(
        store_path=store_path,
        checks_path=checks_path,
        specs=json.loads(json.dumps(specs)),
        run_id="order",
    )
    report = build_report(campaign)
    assert [m["id"] for m in report["mutants"]] == [s["id"] for s in specs]
    for spec, mutant in zip(specs, report["mutants"]):
        # §5.4: the report echoes the exact §5.3 spec it applied.
        assert mutant["spec"] == spec
        assert mutant["op"] == spec["op"]
        assert mutant["touches"] == sorted(mutant["touches"])
        assert mutant["killed_by"] == sorted(mutant["killed_by"])
        assert mutant["equivalent"] is spec["op"].startswith("EQ_")


def test_source_store_is_byte_stable_across_many_campaigns(store_path, checks_path, specs):
    from mutagraph.store import source_hash

    before = source_hash(store_path)
    for i in range(2):
        execute_campaign(
            store_path=store_path,
            checks_path=checks_path,
            specs=json.loads(json.dumps(specs[:5])),
            run_id=f"repeat-{i}",
        )
        assert source_hash(store_path) == before
