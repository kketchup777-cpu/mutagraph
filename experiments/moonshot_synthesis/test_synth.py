"""Exercise synthesis against persistent Relate stores, without the product runner."""
import copy
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import relate

if __package__:
    from .synth import synthesize
else:  # unittest discover -s experiments/moonshot_synthesis
    from synth import synthesize


CHECKS = {
    "params": {"minimum": 1},
    "checks": [{"id": "positive-capacity", "suite": "graph", "clause": "storage",
                "cypher": "MATCH (s:Shelf) WHERE s.capacity < $minimum RETURN s.uid AS v",
                "reads": ["L:Shelf", "P:Shelf.capacity", "P:Shelf.uid"]}],
}
SEED = """
CREATE (a:Shelf {uid:'north', capacity:10, caption:'Top shelf'}),
       (:Shelf {uid:'west', capacity:4, caption:'Spare shelf'}),
       (b:Bin {uid:'bolts'}), (a)-[:HOLDS {rid:'stock'}]->(b)
"""
# The independent Cypher statements are applied on disposable clones. None go
# through the implementation's templates or its mutation replay code.
CASES = [
    ("SURVIVED_GUARDED", "P:Shelf.capacity",
     {"id": "still-positive", "op": "SET_PROP", "uid": "north", "key": "capacity", "vtype": "plain", "value": 9},
     "MATCH (s:Shelf {uid:'north'}) SET s.capacity=9 RETURN s.capacity AS applied"),
    ("SURVIVED_UNGUARDED", "R:HOLDS", {"id": "lost-stock", "op": "DEL_REL", "rid": "stock"},
     "MATCH ()-[r:HOLDS {rid:'stock'}]->() DELETE r RETURN 1 AS applied"),
    ("SURVIVED_GUARDED", "L:Shelf", {"id": "lost-shelf", "op": "DEL_NODE", "uid": "west"},
     "MATCH (s:Shelf {uid:'west'}) DELETE s RETURN 1 AS applied"),
    ("EQUIVALENT_OK", "L:Shelf",
     {"id": "draft", "op": "EQ_ADD_NODE", "uid": "scratch", "label": "Shelf", "text": "Sketch"},
     "CREATE (:Shelf {uid:'scratch', text:'Sketch'}) RETURN 1 AS applied"),
    ("EQUIVALENT_OK", "P:Shelf.caption",
     {"id": "rename", "op": "EQ_SET_COSMETIC", "uid": "north", "key": "caption", "value": "Upper shelf"},
     "MATCH (s:Shelf {uid:'north'}) SET s.caption='Upper shelf' RETURN s.caption AS applied"),
]


def make_report():
    return {"tool": "mutagraph", "relate_version": relate.__version__, "clean": {"positive-capacity": []},
            "mutants": [{"id": spec["id"], "op": spec["op"], "spec": dict(spec), "touches": [key],
                         "class": cls, "equivalent": cls == "EQUIVALENT_OK", "killed_by": []}
                        for cls, key, spec, _ in CASES],
            "summary": {"mutants": 5, "semantic": 3, "kill_rate_graph": 0, "kill_rate_naive": 0,
                        "classes": {"EQUIVALENT_OK": 2, "SURVIVED_GUARDED": 2, "SURVIVED_UNGUARDED": 1}},
            "timings": {"per_mutant_ms": [1] * len(CASES)}}


def make_ledger(path, report, store_hash):
    check, = CHECKS["checks"]
    with patch.dict(os.environ, RELATE_SNAPSHOT_FORMAT="json"), relate.connect(str(path)) as db:
        db.execute("CREATE (:Run {id:'fixture', relate_version:$version, checks_sha256:$checks, store_hash:$store})",
                   {"version": relate.__version__, "checks": hashlib.sha256(json.dumps(CHECKS).encode()).hexdigest(),
                    "store": store_hash})
        db.execute("CREATE (:Check {id:$id, suite:$suite, clause:$clause})",
                   {k: check[k] for k in ("id", "suite", "clause")})
        for key in check["reads"]:
            db.execute("MATCH (c:Check) MERGE (f:Footprint {key:$key}) CREATE (c)-[:READS]->(f)", {"key": key})
        for m in reversed(report["mutants"]):
            db.execute("MATCH (run:Run) CREATE (m:Mutant {id:$id, op:$op, class:$class, equivalent:$eq, "
                       "spec_json:$spec})-[:IN_RUN]->(run) MERGE (f:Footprint {key:$key}) CREATE (m)-[:TOUCHES]->(f)",
                       {"id": m["id"], "op": m["op"], "class": m["class"], "eq": m["equivalent"],
                        "spec": json.dumps(m["spec"]), "key": m["touches"][0]})


def run_checks(store, suite):
    with relate.connect(str(store), read_only=True) as db:
        results = {}
        for c in suite["checks"]:
            rows = db.execute(c["cypher"], suite["params"])
            if rows.columns != ["v"]:
                raise AssertionError(f"check {c['id']} returned columns {rows.columns!r}")
            values = [row["v"] for row in rows]
            results[c["id"]] = sorted(str(v).lower() if isinstance(v, bool) else str(v) for v in values)
        return results


class TestSynthesis(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.store = self.tmp / "source" / "stock.rl"
        self.store.parent.mkdir()
        with relate.connect(str(self.store)) as db:
            db.execute(SEED)
        self.source_hash = hashlib.sha256(self.store.read_bytes()).hexdigest()
        self.addCleanup(self.assert_source_untouched)
        self.report = make_report()
        self.checks = copy.deepcopy(CHECKS)

    def assert_source_untouched(self):
        self.assertEqual([self.store], list(self.store.parent.iterdir()), "unexpected source sidecars")
        self.assertEqual(self.source_hash, hashlib.sha256(self.store.read_bytes()).hexdigest())

    def test_report_order_and_persisted_ledger_produce_identical_suite(self):
        ledger = self.tmp / "ledger"
        make_ledger(ledger, self.report, self.source_hash)
        self.assertTrue((ledger / "graph.json").is_file())
        expected = synthesize(self.store, self.checks, report=self.report)
        shuffled = copy.deepcopy(self.report)
        random.Random(7).shuffle(shuffled["mutants"])
        for source in ({"report": shuffled}, {"ledger": ledger}, {"report": self.report}):
            with self.subTest(source=next(iter(source))):
                self.assertEqual(expected, synthesize(self.store, self.checks, **source))
        self.assertEqual(CHECKS, self.checks)

    def test_augmented_rules_detect_corruptions_but_ignore_equivalent_edits(self):
        suite = synthesize(self.store, self.checks, report=self.report)
        self.assertEqual(CHECKS, self.checks)
        self.assertEqual(1, suite["params"]["minimum"])
        self.assertIn(CHECKS["checks"][0], suite["checks"])
        by_id = {c["id"]: c for c in suite["checks"]}
        self.assertEqual(len(suite["checks"]), len(by_id), "duplicate rule ID")
        for c in suite["checks"]:
            self.assertLessEqual({"id", "suite", "clause", "cypher", "reads"}, c.keys())
        clean = run_checks(self.store, suite)
        self.assertEqual(self.report["clean"]["positive-capacity"], clean["positive-capacity"])
        for cls, key, spec, cypher in CASES:
            with self.subTest(mutant=spec["id"]):
                clone = self.tmp / (spec["id"] + ".rl")
                subprocess.run(["relate", "clone", str(self.store), str(clone)], check=True, capture_output=True)
                with relate.connect(str(clone)) as db:
                    db.execute(cypher).single()  # Exactly one edit matched.
                changed = {cid for cid, rows in run_checks(clone, suite).items() if rows != clean[cid]}
                self.assertNotIn("positive-capacity", changed, "invalid fixture: baseline killed a survivor/control")
                if cls == "EQUIVALENT_OK":
                    self.assertFalse(changed, f"false alarm from {changed}")
                else:
                    self.assertTrue(any(by_id[cid]["suite"] == "graph" and key in by_id[cid]["reads"]
                                        for cid in changed), f"no new graph check detected the change to {key}")


if __name__ == "__main__":
    unittest.main()
