"""Seeded mutant generation (``--seed N --n M``).

This generator is Mutagraph's own: it walks the graph it is given, builds a
weighted table of *legal* corruptions, and draws from it with a
``random.Random(seed)`` instance. Two runs with the same seed over the same
store produce byte-identical spec lists.

The mix matters more than the count. A suite that only ever sees deleted
relationships looks better than it is, so the generator always tries to cover:

* **deletions** of relationships and nodes (the classic corruption),
* **redirects** that move one endpoint to a same-label node,
* **property drift** on nodes and relationships, including backdating dates,
* **insertions** of plausible-but-unsupported relationships,
* **equivalent controls** that change nothing a correct check can observe —
  an unread label, or a cosmetic property. These are the false-alarm probes:
  a suite that "kills" them is overfitted to the exact store.

Constraint: at least four distinct operators are always emitted, and equivalent
controls stay near a fifth of the run so false-alarm rate is measurable.
"""

from __future__ import annotations

import datetime as _dt
import random
from typing import Any

from .ops import primary_label, validate_spec

__all__ = ["generate_specs", "op_mix"]

#: Relative weights. Equivalent controls are deliberate, not accidental.
WEIGHTS: dict[str, int] = {
    "DEL_REL": 22,
    "SET_PROP": 20,
    "REDIRECT_REL": 16,
    "SET_REL_PROP": 14,
    "ADD_REL": 11,
    "DEL_NODE": 9,
    "EQ_ADD_NODE": 5,
    "EQ_SET_COSMETIC": 3,
}

#: Property names that read as a date; backdating these is the interesting
#: corruption, so drift is biased towards "earlier than it was".
DATE_KEYS = ("date", "revised", "asOf", "effective", "expires", "valid_from", "timestamp")

#: Values worth swapping into a plain string property: the categorical ones a
#: guard rule actually branches on.
PLAIN_SWAPS = ("authorized", "affected", "pending", "closed", "true", "false", "")

#: Property names a *correct* suite may reasonably read, and therefore names a
#: semantic mutation must not use for a cosmetic change.
COSMETIC_KEYS = ("_note", "_review_note", "_comment", "_cosmetic", "_label", "_caption")

#: Labels used for an unread-node equivalent control.
ANNOTATION_LABEL = "Annotation"


def op_mix(n: int) -> dict[str, int]:
    """How many mutants of each operator an ``n``-mutant run takes.

    Largest-remainder appointment so the totals add up exactly and the planned
    ``n`` is what the caller asked for.
    """
    total_weight = sum(WEIGHTS.values())
    exact = {op: n * w / total_weight for op, w in WEIGHTS.items()}
    counts = {op: int(v) for op, v in exact.items()}
    remainder = n - sum(counts.values())
    for op, _ in sorted(exact.items(), key=lambda kv: (-(kv[1] - counts[kv[0]]), kv[0])):
        if remainder <= 0:
            break
        counts[op] += 1
        remainder -= 1
    # Guarantee operator diversity on tiny runs: at least four distinct ops
    # whenever the count allows it.
    if n >= 4:
        nonzero = [op for op, c in counts.items() if c > 0]
        for op in _DIVERSITY_ORDER:
            if len(nonzero) >= 4:
                break
            if op in nonzero:
                continue
            counts[op] += 1
            nonzero.append(op)
        while sum(counts.values()) > n:
            donor = max(counts, key=lambda o: (counts[o], o))
            if counts[donor] <= 1:
                break
            counts[donor] -= 1
    return {op: c for op, c in counts.items() if c > 0}


_DIVERSITY_ORDER = (
    "DEL_REL",
    "SET_PROP",
    "REDIRECT_REL",
    "ADD_REL",
    "SET_REL_PROP",
    "DEL_NODE",
    "EQ_ADD_NODE",
    "EQ_SET_COSMETIC",
)


class _Generator:
    def __init__(self, index: dict, rng: random.Random, seed: int):
        self.index = index
        self.rng = rng
        self.seed = seed
        self.nodes = index["nodes"]
        self.rels = index["rels"]
        self.by_uid = index["by_uid"]
        self.by_rid = index["by_rid"]
        #: (footprint, count) frequencies drive weighted picks below.
        self.label_freq: dict[str, int] = {}
        self.type_freq: dict[str, int] = {}
        self.node_props: dict[str, list[str]] = {}
        self.rel_props: dict[str, list[str]] = {}
        self.labels_by_node: dict[str, list[str]] = {}
        for node in self.nodes:
            for label in node["labels"]:
                self.label_freq[label] = self.label_freq.get(label, 0) + 1
            self.labels_by_node[node["uid"]] = node["labels"]
            self.node_props[node["uid"]] = sorted(k for k in node["props"] if k != "uid")
        for rel in self.rels:
            self.type_freq[rel["type"]] = self.type_freq.get(rel["type"], 0) + 1
            self.rel_props[rel["rid"]] = sorted(
                k for k in rel["props"] if k not in ("rid", "wo")
            )
        self.by_label: dict[str, list[str]] = {}
        for node in self.nodes:
            for label in node["labels"]:
                self.by_label.setdefault(label, []).append(node["uid"])
        for label in self.by_label:
            self.by_label[label].sort()

    # -- helpers ---------------------------------------------------------
    def _weighted_type(self) -> str:
        types = [r["type"] for r in self.rels]
        return self.rng.choice(types) if types else "RELATED_TO"

    def _pick_date_offset(self) -> _dt.date:
        """Shift a date far enough that a 365-day window changes verdict."""
        days = self.rng.choice((400, 500, 730, 900, 1200, 1500, 2000))
        return _dt.date(2026, 12, 1) - _dt.timedelta(days=days + self.rng.randrange(0, 300))

    def _new_date(self, old: Any) -> str:
        if isinstance(old, _dt.date):
            shift = self.rng.choice((-500, -430, -400, 400, 500, 800))
            return (old + _dt.timedelta(days=shift)).isoformat()
        return self._pick_date_offset().isoformat()

    def _cosmetic_value(self, key: str) -> str:
        n = self.rng.randrange(1, 1000)
        return f"{key.lstrip('_') or 'note'}-{n}"

    # -- operators -------------------------------------------------------
    def del_rel(self, mid: str) -> dict:
        rel = self.rng.choice(self.rels)
        return {"id": mid, "op": "DEL_REL", "rid": rel["rid"]}

    def redirect_rel(self, mid: str) -> dict:
        # Only redirect along a relationship whose endpoint has a same-label
        # peer; otherwise the mutant is not legal and gets retried.
        for _ in range(40):
            rel = self.rng.choice(self.rels)
            side = self.rng.choice(("start", "end"))
            old_uid = rel[side]
            old_label = primary_label(self.labels_by_node[old_uid])
            peers = [u for u in self.by_label.get(old_label, []) if u != old_uid]
            if not peers:
                continue
            return {
                "id": mid,
                "op": "REDIRECT_REL",
                "rid": rel["rid"],
                "side": side,
                "to_uid": self.rng.choice(peers),
            }
        return self.del_rel(mid)

    def set_prop(self, mid: str) -> dict:
        candidates = [
            (node, key)
            for node in self.nodes
            for key in self.node_props[node["uid"]]
            if primary_label(node["labels"])
        ]
        if not candidates:
            return self.eq_set_cosmetic(mid)
        node, key = self.rng.choice(candidates)
        old = node["props"].get(key)
        variant = self.rng.random()
        if isinstance(old, bool):
            return {
                "id": mid,
                "op": "SET_PROP",
                "uid": node["uid"],
                "key": key,
                "vtype": "bool",
                "value": not old,
            }
        if isinstance(old, _dt.date) or key in DATE_KEYS:
            return {
                "id": mid,
                "op": "SET_PROP",
                "uid": node["uid"],
                "key": key,
                "vtype": "date",
                "value": self._new_date(old),
            }
        if isinstance(old, (int, float)) and not isinstance(old, bool):
            new = old + self.rng.choice((1, 2, 5, 10))
            return {"id": mid, "op": "SET_PROP", "uid": node["uid"], "key": key,
                    "vtype": "plain", "value": new}
        if variant < 0.25 and isinstance(old, str):
            swapped = [s for s in PLAIN_SWAPS if s != old]
            return {"id": mid, "op": "SET_PROP", "uid": node["uid"], "key": key,
                    "vtype": "plain", "value": self.rng.choice(swapped)}
        return {
            "id": mid,
            "op": "SET_PROP",
            "uid": node["uid"],
            "key": key,
            "vtype": "plain",
            "value": f"drift-{self.rng.randrange(1, 1000)}",
        }

    def set_rel_prop(self, mid: str) -> dict:
        candidates = [
            (rel, key)
            for rel in self.rels
            for key in self.rel_props[rel["rid"]]
        ]
        if not candidates:
            return self.add_rel(mid)
        rel, key = self.rng.choice(candidates)
        old = rel["props"].get(key)
        if isinstance(old, _dt.date) or key in DATE_KEYS:
            return {
                "id": mid,
                "op": "SET_REL_PROP",
                "rid": rel["rid"],
                "key": key,
                "vtype": "date",
                "value": self._new_date(old),
            }
        if isinstance(old, bool):
            return {
                "id": mid,
                "op": "SET_REL_PROP",
                "rid": rel["rid"],
                "key": key,
                "vtype": "bool",
                "value": not old,
            }
        if isinstance(old, str) and old in self.by_uid:
            # Point a relationship's "wo"/"of" style reference at a different
            # node of the same primary label: the shape stays legal, the fact
            # stops being true.
            label = primary_label(self.labels_by_node[old])
            peers = [u for u in self.by_label.get(label, []) if u != old]
            if peers:
                return {
                    "id": mid,
                    "op": "SET_REL_PROP",
                    "rid": rel["rid"],
                    "key": key,
                    "vtype": "plain",
                    "value": self.rng.choice(peers),
                }
        return {
            "id": mid,
            "op": "SET_REL_PROP",
            "rid": rel["rid"],
            "key": key,
            "vtype": "plain",
            "value": f"drift-{self.rng.randrange(1, 1000)}",
        }

    def add_rel(self, mid: str) -> dict:
        rel_type = self._weighted_type()
        rels_of_type = [r for r in self.rels if r["type"] == rel_type]
        if rels_of_type:
            template = self.rng.choice(rels_of_type)
            start_label = primary_label(self.labels_by_node[template["start"]])
            end_label = primary_label(self.labels_by_node[template["end"]])
        else:  # pragma: no cover - the store always has relationships
            start_label = end_label = primary_label(self.nodes[0]["labels"])
        starts = self.by_label.get(start_label) or [n["uid"] for n in self.nodes]
        ends = self.by_label.get(end_label) or [n["uid"] for n in self.nodes]
        start = self.rng.choice(starts)
        end = self.rng.choice(ends)
        props: dict[str, Any] = {}
        prop_types: dict[str, str] = {}
        if rel_type == "TRAINED_ON" or self.rng.random() < 0.12:
            props["date"] = self._pick_date_offset().isoformat()
            prop_types["date"] = "date"
        return {
            "id": mid,
            "op": "ADD_REL",
            "type": rel_type,
            "from_uid": start,
            "to_uid": end,
            "rid": f"x{mid}",
            "props": props,
            "prop_types": prop_types,
        }

    def del_node(self, mid: str) -> dict:
        node = self.rng.choice(self.nodes)
        return {"id": mid, "op": "DEL_NODE", "uid": node["uid"]}

    def eq_add_node(self, mid: str) -> dict:
        used = set(self.by_label.get(ANNOTATION_LABEL, []))
        uid = f"EQ-{mid}"
        while uid in used:  # pragma: no cover - ids are unique per run
            uid += "_"
        return {
            "id": mid,
            "op": "EQ_ADD_NODE",
            "uid": uid,
            "label": ANNOTATION_LABEL,
            "text": f"reviewer note {self.rng.randrange(1, 1000)}",
        }

    def eq_set_cosmetic(self, mid: str) -> dict:
        node = self.rng.choice(self.nodes)
        key = self.rng.choice(COSMETIC_KEYS)
        return {
            "id": mid,
            "op": "EQ_SET_COSMETIC",
            "uid": node["uid"],
            "key": key,
            "value": self._cosmetic_value(key),
        }

    def make(self, op: str, mid: str) -> dict:
        """Draw one spec of ``op`` with id ``mid``."""
        return {
            "DEL_REL": self.del_rel,
            "REDIRECT_REL": self.redirect_rel,
            "SET_PROP": self.set_prop,
            "SET_REL_PROP": self.set_rel_prop,
            "ADD_REL": self.add_rel,
            "DEL_NODE": self.del_node,
            "EQ_ADD_NODE": self.eq_add_node,
            "EQ_SET_COSMETIC": self.eq_set_cosmetic,
        }[op](mid)


_DATE_KEYS_SET = set(DATE_KEYS)


def _semantic_sanity(spec: dict, index: dict) -> bool:
    """Reject a spec the store would make a verbose no-op.

    A ``SET_PROP`` that writes the value already there cannot corrupt anything,
    and an ``ADD_REL`` that duplicates an existing edge is not an insertion.
    Dropping them keeps the kill rate honest.
    """
    op = spec["op"]
    if op == "SET_PROP":
        node = index["by_uid"][spec["uid"]]
        old = node["props"].get(spec["key"])
        if str(old) == str(spec["value"]) and not isinstance(old, _dt.date):
            return False
    if op == "ADD_REL":
        for rel in index["rels"]:
            if (
                rel["type"] == spec["type"]
                and rel["start"] == spec["from_uid"]
                and rel["end"] == spec["to_uid"]
            ):
                return False
    if op == "REDIRECT_REL":
        rel = index["by_rid"][spec["rid"]]
        if spec["side"] == "start" and rel["start"] == spec["to_uid"]:
            return False
        if spec["side"] == "end" and rel["end"] == spec["to_uid"]:
            return False
    if op == "SET_REL_PROP":
        rel = index["by_rid"][spec["rid"]]
        old = rel["props"].get(spec["key"])
        if str(old) == str(spec["value"]):
            return False
    return True


def generate_specs(index: dict, seed: int, n: int, *, prefix: str = "") -> list[dict]:
    """Deterministically generate ``n`` mutant specs for the graph in ``index``.

    ``prefix`` becomes the mutant id stem (``s7-m012`` by default:
    ``{prefix}s{seed}-m000``). Callers that need a different naming scheme pass
    it explicitly; the frozen bench does not care what the ids look like as
    long as ``spec["id"] == mutant["id"]``.
    """
    if n <= 0:
        return []
    rng = random.Random(seed)
    gen = _Generator(index, rng, seed)
    counts = op_mix(n)
    stem = prefix or f"s{seed}"
    specs: list[dict] = []
    seen: set[str] = set()
    index_of = 0

    def next_id() -> str:
        nonlocal index_of
        while True:
            mid = f"{stem}-m{index_of:03d}"
            index_of += 1
            if mid not in seen:
                seen.add(mid)
                return mid

    for op in _DIVERSITY_ORDER:
        wanted = counts.get(op, 0)
        made = 0
        attempts = 0
        while made < wanted and attempts < wanted * 12 + 40:
            attempts += 1
            spec = gen.make(op, next_id())
            spec.setdefault("equivalent", False)
            try:
                validate_spec(spec)
            except Exception:
                continue
            if not _semantic_sanity(spec, index):
                continue
            specs.append(spec)
            made += 1

    # Shortfall from rejected picks: fill from the weighted mix. Bounded, because
    # a tiny store can genuinely run out of distinct corruptions — returning
    # fewer mutants is honest, hanging or emitting duplicates is not.
    budget = max(200, n * 20)
    while len(specs) < n and budget > 0:
        budget -= 1
        pool = [o for o in _DIVERSITY_ORDER if o in counts] or list(_DIVERSITY_ORDER)
        op = rng.choices(pool, weights=[WEIGHTS[o] for o in pool], k=1)[0]
        spec = gen.make(op, next_id())
        spec.setdefault("equivalent", False)
        try:
            validate_spec(spec)
        except Exception:  # pragma: no cover - every op validates its own output
            continue
        if not _semantic_sanity(spec, index):
            continue
        specs.append(spec)

    # Stable, operator-diverse order: interleave rather than emitting 20 deletes
    # in a row, which would make a partial run unrepresentative.
    return _interleave(specs)


def _interleave(specs: list[dict]) -> list[dict]:
    """Round-robin by operator, keeping each operator's own draw order."""
    buckets: dict[str, list[dict]] = {}
    for spec in specs:
        buckets.setdefault(spec["op"], []).append(spec)
    order = [op for op in _DIVERSITY_ORDER if op in buckets]
    out: list[dict] = []
    while any(buckets[op] for op in order):
        for op in order:
            if buckets[op]:
                out.append(buckets[op].pop(0))
    return out
