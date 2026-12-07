"""Mine §5.2 guard checks from survivor footprints, on a private clone.

This is the productized port of ``experiments/moonshot_synthesis/synth.py``. The
mining rules are the experiment's, unchanged: the same six families, the same
candidate order, the same ids derived from a hash of the Cypher text. What moved
is the plumbing — store access goes through :mod:`mutagraph.store` so the source
is cloned rather than opened, temporary state is cleaned up on every exit path,
and no import-time ``os.environ`` mutation happens.

Evidence policy (this is the part that makes the output defensible):

* The only mutation input is ``(class, op, footprint key)`` per mutant, read
  either from a §5.4 report or from a §5.5 ledger's
  ``(:Mutant)-[:TOUCHES]->(:Footprint)`` edges. No mutant ids, endpoints, changed
  values, or kill lists are consulted, so a proposal cannot memorise a specific
  corruption.
* Footprints touched by ``EQ_SET_COSMETIC`` are dropped: a cosmetic edit names a
  property that is *supposed* to be unchecked.
* Every candidate query is run against the clean snapshot and **must** return no
  rows. A miner that proposes a rule the clean graph already violates has
  inferred something false, and that is an error, not a result.
* No LLM, no network, no denylist of names to avoid.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterator, Any

import relate

from . import store as store_mod

__all__ = [
    "SURVIVOR_CLASSES",
    "synthesize",
    "synthesize_proposals",
    "targets_from_ledger",
    "targets_from_report",
    "quote",
]

#: Classes that count as evidence of a gap, guarded or not. A guarded survivor
#: is still a footprint worth constraining; it is just less urgent.
SURVIVOR_CLASSES = frozenset({"SURVIVED_UNGUARDED", "SURVIVED_GUARDED"})

#: Families in the order they were measured; used for stable reporting.
FAMILIES = (
    "degree",
    "edge-floor",
    "label-floor",
    "path",
    "profile",
    "reference",
    "role-value",
    "event-order",
)

_MAX_JOINS = 50_000  # Before expanding any middle node, including parallel typed paths.
_MAX_GUARDS = 3


def quote(name: str) -> str:
    """Backtick-quote a Cypher identifier, doubling any embedded backtick."""
    return "`" + str(name).replace("`", "``") + "`"


def _literal(value: Any) -> str:
    if type(value) is date:
        return "date('" + value.isoformat() + "')"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


# ---------------------------------------------------------------------------
# evidence
# ---------------------------------------------------------------------------


def _clean_keys(rows: list[tuple[str, str, str]]) -> list[str]:
    """Survivor footprints, minus the ones a cosmetic edit defined its way into."""
    cosmetic = {key for _, op, key in rows if op == "EQ_SET_COSMETIC"}
    return sorted({key for cls, _, key in rows if cls in SURVIVOR_CLASSES} - cosmetic)


def targets_from_report(report: dict) -> list[str]:
    """Footprints evidenced by a §5.4 report."""
    rows = [
        (mutant["class"], mutant["op"], key)
        for mutant in report["mutants"]
        for key in mutant.get("touches") or []
    ]
    return _clean_keys(rows)


def targets_from_ledger(ledger_path: str) -> list[str]:
    """Footprints evidenced by a §5.5 ledger, read through the graph only."""
    with relate.connect(str(ledger_path), read_only=True) as conn:
        rows = [
            (row["class"], row["op"], row["key"])
            for row in conn.execute(
                "MATCH (m:Mutant)-[:TOUCHES]->(f:Footprint) "
                "RETURN m.class AS class, m.op AS op, f.key AS key"
            )
        ]
    return _clean_keys(rows)


# ---------------------------------------------------------------------------
# the clean graph, in memory
# ---------------------------------------------------------------------------


@dataclass
class Edge:
    a: int
    t: str
    b: int
    props: dict


class Graph:
    """Everything the miner needs, read once from a read-only snapshot."""

    def __init__(self, conn):
        self.props: dict[int, dict] = {}
        self.labels: dict[int, list[str]] = {}
        self.cohorts: dict[str, list[int]] = defaultdict(list)
        for row in conn.execute(
            "MATCH (n) RETURN id(n) AS i, labels(n) AS ls, properties(n) AS p ORDER BY i"
        ):
            index = row["i"]
            self.labels[index] = row["ls"]
            self.props[index] = row["p"]
            for label in row["ls"]:
                self.cohorts[label].append(index)
        self.edges: dict[str, list[Edge]] = defaultdict(list)
        self.triples: list[tuple[int, str, int]] = []
        self.incident: dict[int, set[tuple[str, str]]] = defaultdict(set)
        for row in conn.execute(
            "MATCH (a)-[r]->(b) RETURN id(a) AS a, type(r) AS t, "
            "id(b) AS b, properties(r) AS p ORDER BY a, t, b"
        ):
            edge = Edge(row["a"], row["t"], row["b"], row["p"])
            self.edges[edge.t].append(edge)
            self.triples.append((edge.a, edge.t, edge.b))
            self.incident[edge.a].add(("out", edge.t))
            self.incident[edge.b].add(("in", edge.t))
        self.incident_types = {
            label: sorted({t for i in ids for _, t in self.incident.get(i, ())})
            for label, ids in self.cohorts.items()
        }

    def active(self, var: str, label: str) -> str:
        """Name the observed relationship types, so ``reads`` can describe them.

        Nodes attached solely by a new, unknown type are not evidence, so they
        are excluded from the cohort a rule is applied to.
        """
        types = "|".join(quote(t) for t in self.incident_types[label])
        return f"EXISTS {{ ({var})-[:{types}]-() }}"

    def connected(self, label: str) -> list[int]:
        return [i for i in self.cohorts[label] if self.incident.get(i)]


def _hop(var: str, typ: str, direction: str, rel: str = "") -> str:
    """One hop from ``var``; ``direction`` is ``out`` (``->``) or ``in`` (``<-``)."""
    edge = "[" + rel + ":" + quote(typ) + "]"
    return f"({var})-{edge}->()" if direction == "out" else f"({var})<-{edge}-()"


def _path_hop(typ: str, forward: bool) -> str:
    """The middle-hop form used by path motifs, where there is no node variable."""
    rel = "[" + ":" + quote(typ) + "]"
    return "-" + rel + "->" if forward else "<-" + rel + "-"


# ---------------------------------------------------------------------------
# motif mining (ported from experiments/moonshot_synthesis/motifs.py)
# ---------------------------------------------------------------------------


def path_guards(typ: str, edges: list[tuple[int, str, int]]) -> Iterator[tuple[str, str, list[str]]]:
    """Yield up to three distinct ``R(a,b) => path(a,m,b)`` guards for this type.

    Rank by fewest *other* feasible pairs reached. For the contrast, use the
    observed R sources × R destinations, excluding loops and actual R pairs;
    labels and properties are not inputs. Require at least one contrast and
    reject paths that also hold for more than half of the contrasts.
    """
    targets = {(a, b) for a, t, b in edges if t == typ}
    if len(targets) < 2 or any(a == b for a, b in targets):
        return
    sources = {a for a, _ in targets}
    dests = {b for _, b in targets}
    contrasts = len(sources) * len(dests) - len(sources & dests) - len(targets)
    if not contrasts:
        return

    # Index both possible directions as viewed from source to destination.
    # Parallel copies of an edge do not supply independent evidence.
    left: dict[int, set[tuple[int, str, bool]]] = defaultdict(set)
    right: dict[int, set[tuple[int, str, bool]]] = defaultdict(set)
    for u, t, v in edges:
        if t == typ or u == v:
            continue
        if u in sources:
            left[v].add((u, t, True))
        if v in sources:
            left[u].add((v, t, False))
        if v in dests:
            right[u].add((v, t, True))
        if u in dests:
            right[v].add((u, t, False))

    middles = left.keys() & right.keys()
    if sum(len(left[m]) * len(right[m]) for m in middles) > _MAX_JOINS:
        # Abstain rather than omit a hub and overestimate path selectivity.
        return
    reached: dict[tuple[str, bool, str, bool], set[tuple[int, int]]] = defaultdict(set)
    for m in middles:
        for a, t1, f1 in left[m]:
            for b, t2, f2 in right[m]:
                if a != b:  # The index already excludes a == m and m == b.
                    reached[t1, f1, t2, f2].add((a, b))

    ranked = sorted(
        (len(pairs) - len(targets), motif)
        for motif, pairs in reached.items()
        if targets <= pairs and 2 * (len(pairs) - len(targets)) <= contrasts
    )
    for _, (t1, f1, t2, f2) in ranked[:_MAX_GUARDS]:
        query = (
            f"MATCH (a)-[r:{quote(typ)}]->(b) WHERE NOT EXISTS {{ "
            f"MATCH (a){_path_hop(t1, f1)}(m){_path_hop(t2, f2)}(b) "
            "WHERE a <> b AND a <> m AND m <> b } RETURN r.rid AS v"
        )
        reads = sorted({f"R:{typ}", f"R:{t1}", f"R:{t2}", f"RP:{typ}.rid"})
        yield "path", query, reads


# ---------------------------------------------------------------------------
# guard families
# ---------------------------------------------------------------------------


def _structure(graph: Graph, typ: str) -> Iterator[tuple[str, str, list[str]]]:
    """Bounds on typed degrees by endpoint role; paths constrain *which* target."""
    edges = graph.edges[typ]
    # Even losing the only link (and thus both endpoint roles) must be visible.
    yield (
        "edge-floor",
        f"MATCH ()-[r:{quote(typ)}]->() WITH count(r) AS n "
        f"WHERE n < {len(edges)} RETURN n AS v",
        [f"R:{typ}"],
    )
    for direction in ("out", "in"):
        degrees = Counter(e.a if direction == "out" else e.b for e in edges)
        for label in sorted({label for i in degrees for label in graph.labels[i]}):
            degs = [degrees[i] for i in graph.connected(label)]
            low, high = min(degs), max(degs)
            prefix = (
                f"MATCH (x:{quote(label)}) WHERE {graph.active('x', label)} "
                f"OPTIONAL MATCH {_hop('x', typ, direction, 'r')} WITH x, count(r) AS n "
            )
            guard = (
                f"n <> {low}"
                if low == high
                else (f"n < {low} OR n > {high}" if low else f"n > {high}")
            )
            yield (
                "degree",
                prefix + f"WHERE {guard} RETURN x.uid AS v",
                [
                    f"L:{label}",
                    f"P:{label}.uid",
                    *(f"R:{t}" for t in graph.incident_types[label]),
                ],
            )
    yield from path_guards(typ, graph.triples)


def _scalar_kind(values: list) -> str | None:
    if not values or len({type(v) for v in values}) != 1:
        return None
    return {
        str: "STRING",
        bool: "BOOLEAN",
        float: "FLOAT",
        int: "INTEGER",
        date: "DATE",
        datetime: "ZONED DATETIME",
    }.get(type(values[0]))


def _category(values: list) -> bool:
    """Require repeated evidence; never pin free text or ids into an enum."""
    return (
        all(type(v) is bool or (type(v) is str and len(v) <= 40) for v in values)
        and len(set(values)) <= min(8, len(values) // 2)
    )


def _property_guards(
    graph: Graph, owner: str, key: str, on_edge: bool
) -> Iterator[tuple[str, str, list[str]]]:
    """Type, presence, envelope, reference, or conditional-value constraints."""
    typ = quote(owner)
    field = ("r." if on_edge else "x.") + quote(key)
    if on_edge:
        members = graph.edges[owner]
        samples = [e.props.get(key) for e in members]
        start = f"MATCH (a)-[r:{typ}]->(b) WHERE "
        end = " RETURN r.rid AS v"
        reads = [f"R:{owner}", f"RP:{owner}.{key}", f"RP:{owner}.rid"]
    else:
        members = graph.connected(owner)
        samples = [graph.props[i].get(key) for i in members]
        start = f"MATCH (x:{typ}) WHERE {graph.active('x', owner)} AND "
        end = " RETURN x.uid AS v"
        reads = [
            f"L:{owner}",
            f"P:{owner}.{key}",
            f"P:{owner}.uid",
            *(f"R:{t}" for t in graph.incident_types[owner]),
        ]
    vals = [v for v in samples if v is not None]
    kind = _scalar_kind(vals)
    if not vals or kind is None:
        return
    # A profile rule must pin *values*, not just presence and type. A
    # `valueType(...) <> "STRING NOT NULL"` test passes on `'RED-0001' ->
    # 'drift-836'`, so such a rule reads the footprint and still catches nothing:
    # on the quickstart deck that turned 20 of 23 blind spots into
    # SURVIVED_GUARDED and killed none of them. Only emit a predicate that a
    # realistic drift can actually violate.
    if kind in ("DATE", "INTEGER", "FLOAT") and (
        kind != "FLOAT" or all(map(math.isfinite, vals))
    ):
        # An observed range. Any out-of-range write is a genuine change, and a
        # monotone series (a date, a count) legitimately stays inside it.
        body = f"{field} < {_literal(min(vals))} OR {field} > {_literal(max(vals))}"
    elif kind == "STRING" and _category(vals):
        # A small, repeated set of values is an enum; pin it.
        body = f"NOT ({field} IN {_literal(sorted(set(vals)))})"
    elif kind == "BOOLEAN" and len(set(vals)) == 1:
        body = f"NOT ({field} = {_literal(vals[0])})"
    else:
        # High-cardinality strings (names, serials, prose) have no honest
        # allowed-set, and a type test proves nothing. Abstain.
        return
    # When every observed member has the property, its absence is also a change
    # worth reporting. It must live *inside* the same parenthesised group as the
    # value predicate: the query is `... WHERE EXISTS {...} AND <body>`, so a
    # trailing `OR field IS NULL` would escape the cohort guard and fire on any
    # disconnected node -- which is exactly what an EQ_ADD_NODE control is.
    required = len(samples) == len(vals)
    parts = [body] + ([f"{field} IS NULL"] if required else [])
    body = "(" + " OR ".join(parts) + ")"
    yield "profile", start + body + end, reads

    if kind == "STRING" and key not in ("uid", "rid"):
        # A consistently resolving reference is more useful than pinning literals.
        distinct = set(vals)
        for target, ids in sorted(graph.cohorts.items()):
            if len(distinct) >= 2 and distinct <= {graph.props[i].get("uid") for i in ids}:
                yield (
                    "reference",
                    start + f"{field} IS NOT NULL AND NOT EXISTS {{ "
                    f"(z:{quote(target)}) WHERE z.uid = {field} }}" + end,
                    [*reads, f"L:{target}", f"P:{target}.uid"],
                )
    if not on_edge and kind in ("BOOLEAN", "STRING") and _category(vals):
        # Incident roles can partition an otherwise valid enum (only one role signs).
        roles = sorted({role for i in members for role in graph.incident[i]})
        for direction, reltype in roles:
            group = [
                graph.props[i].get(key)
                for i in members
                if (direction, reltype) in graph.incident[i]
            ]
            if (
                len(group) >= 2
                and len(set(group)) == 1
                and group[0] is not None
                and len(set(vals)) > 1
            ):
                yield (
                    "role-value",
                    start + f"EXISTS {{ {_hop('x', reltype, direction)} }} AND "
                    f"({field} IS NULL OR {field} <> {_literal(group[0])})" + end,
                    [*reads, f"R:{reltype}"],
                )
    if on_edge and kind == "DATE":
        # A typed event date may be bounded by dates on either endpoint, no clock.
        for side in ("a", "b"):
            ids = [getattr(e, side) for e in members]
            labels = {graph.labels[i][0] for i in ids if graph.labels[i]}
            if len(labels) != 1 or any(not graph.labels[i] for i in ids):
                continue
            label, = labels
            common = set.intersection(*(set(graph.props[i]) for i in ids))
            for other in sorted(common):
                pairs = [
                    (v, graph.props[i][other])
                    for v, i in zip(samples, ids)
                    if v is not None
                ]
                if len(pairs) < 2 or not all(type(x) is date for _, x in pairs):
                    continue
                comparison = (
                    "<"
                    if all(v >= x for v, x in pairs)
                    else ">"
                    if all(v <= x for v, x in pairs)
                    else None
                )
                if comparison:
                    yield (
                        "event-order",
                        start
                        + f"{side}:{quote(label)} AND {field} {comparison} "
                        + f"{side}.{quote(other)}"
                        + end,
                        [*reads, f"L:{label}", f"P:{label}.{other}"],
                    )


def _mine(
    graph: Graph, wanted: list[str], descriptive: set[str] | None = None
) -> Iterator[tuple[str, str, list[str]]]:
    """Yield ``(family, cypher, reads)`` for each wanted footprint.

    Match schema-derived keys rather than parsing dotted names supplied by a
    report: the report says *which* footprint, the graph says what it can mean.

    Footprints the suite declares ``descriptive`` are skipped outright. They are
    unread on purpose, so a rule that guards one cannot be scored as a catch --
    and proposing it anyway was how the quickstart ended up with profile rules
    over clause text and file titles that changed no verdict on any mutant.
    """
    skip = set(descriptive or ())
    wanted_set = set(wanted) - skip
    for label in sorted(graph.cohorts):
        cohort = graph.connected(label)
        if f"L:{label}" in wanted_set:
            # A one-sided low-water mark catches the loss of a real isolated
            # entity without treating an additional isolated draft as a violation.
            yield (
                "label-floor",
                f"MATCH (x:{quote(label)}) WITH count(x) AS n "
                f"WHERE n < {len(graph.cohorts[label])} RETURN n AS v",
                [f"L:{label}"],
            )
        for key in sorted({k for i in cohort for k in graph.props[i]}):
            fp = f"P:{label}.{key}"
            if fp in wanted_set and fp not in skip:
                yield from _property_guards(graph, label, key, False)
    for typ, edges in sorted(graph.edges.items()):
        if f"R:{typ}" in wanted_set:
            yield from _structure(graph, typ)
        for key in sorted({k for e in edges for k in e.props}):
            fp = f"RP:{typ}.{key}"
            if fp in wanted_set and fp not in skip:
                yield from _property_guards(graph, typ, key, True)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def synthesize_proposals(
    store_path: str, checks: dict, *, report: dict | None = None, ledger: str | None = None
) -> tuple[dict, list[dict]]:
    """Return ``(augmented checks document, proposals)``.

    Each proposal is the §5.2 check dict plus a ``guards`` list naming the
    survivor footprints it was mined for, which is what the ledger records as
    ``(:Suggestion)-[:GUARDS]->(:Footprint)``. ``checks`` and ``report`` are
    treated as read-only; the returned document is a deep copy.
    """
    if (report is None) == (ledger is None):
        raise ValueError("supply exactly one of report= or ledger=")
    wanted = targets_from_report(report) if ledger is None else targets_from_ledger(ledger)
    result = deepcopy(checks)
    if not wanted:
        return result, []

    proposals: list[dict] = []
    params = checks.get("params") or {}
    # A private clone: the source is never opened, and the copy dies with the block.
    with store_mod.working_copy(store_path) as snapshot:
        with relate.connect(snapshot, read_only=True) as conn:
            graph = Graph(conn)
            seen = {check["cypher"] for check in checks["checks"]}
            ids = {check["id"] for check in checks["checks"]}
            declared = set((checks.get("descriptive") or ()))
            for family, query, reads in _mine(graph, wanted, declared):
                if query in seen:
                    continue
                guard_keys = sorted(set(reads) & set(wanted))
                if list(conn.execute(query, params)):
                    raise ValueError(
                        f"candidate {family} contradicts its clean evidence "
                        f"(the clean graph already violates it): {query}"
                    )
                digest = hashlib.sha256(query.encode()).hexdigest()[:16]
                cid = f"S-{family}-{digest}"
                if cid in ids:
                    raise ValueError(f"check id collision: {cid}")
                check = {
                    "id": cid,
                    "suite": "graph",
                    "clause": f"observed:{family}",
                    "cypher": query,
                    "reads": sorted(set(reads)),
                }
                result["checks"].append(check)
                proposals.append({**check, "guards": guard_keys, "family": family})
                ids.add(cid)
                seen.add(query)
    return result, proposals


def synthesize(
    store_path: str, checks: dict, *, report: dict | None = None, ledger: str | None = None
) -> dict:
    """Return a deep copy of ``checks`` with clean-validated proposals appended."""
    augmented, _ = synthesize_proposals(store_path, checks, report=report, ledger=ledger)
    return augmented


#: Relative detection yield per family, measured on the quickstart deck (kills
#: attributable to each family across 120 mutants): degree 67, edge 38, path 21,
#: label 9, event 6, and profile 0 — a profile rule over a property the suite
#: declares descriptive can never be scored at all. Used only to break ties
#: inside a greedy pick, so a rule that catches things beats one that merely
#: looks broad.
FAMILY_YIELD = {
    "degree": 67,
    "edge-floor": 38,
    "path": 21,
    "label-floor": 9,
    "event-order": 6,
    "role-value": 3,
    "reference": 2,
    "profile": 0,
}


def select_proposals(
    proposals: list[dict],
    max_rules: int | None,
    weights: dict[str, int] | None = None,
) -> list[dict]:
    """Greedy cover by evidence, not by apparent breadth.

    A ``--max-rules`` budget has to answer one question: which few rules would
    catch what leaked? Breadth is the wrong measure, for two reasons.

    * A degree rule can name four relationship types and still catch almost
      nothing: a corruption that deletes the edge takes the row out of the rule's
      cohort, so the rule never sees it.
    * A lucky-looking rule may guard only properties the suite declares
      descriptive, which by definition are not blind spots, so it cannot count.

    So weight each footprint by its unguarded-survivor count (the caller zeroes
    the ones it cannot score), and order ties by measured family yield. Ties
    still fall back to the id, so the same input always gives the same selection.
    ``max_rules`` of ``None`` keeps every proposal.
    """
    if max_rules is None or max_rules >= len(proposals):
        return list(proposals)
    if max_rules <= 0:
        return []
    weights = weights or {}
    remaining = list(proposals)
    chosen: list[dict] = []
    covered: set[str] = set()

    def gain(proposal: dict) -> int:
        return sum(weights.get(key, 1) for key in set(proposal["guards"]) - covered)

    def rank(proposal: dict) -> tuple[int, int, str]:
        return (
            -gain(proposal),
            -FAMILY_YIELD.get(proposal.get("family", ""), 0),
            proposal["id"],
        )

    while remaining and len(chosen) < max_rules:
        best = min(remaining, key=rank)
        chosen.append(best)
        covered |= set(best["guards"])
        remaining.remove(best)
    return chosen


def prune_checks(augmented: dict, kept_ids: set[str], proposals: list[dict]) -> dict:
    """A copy of the augmented document containing only the kept proposals."""
    result = deepcopy(augmented)
    original = len(result["checks"]) - len(proposals)
    result["checks"] = result["checks"][:original] + [
        check for check in result["checks"][original:] if check["id"] in kept_ids
    ]
    return result
