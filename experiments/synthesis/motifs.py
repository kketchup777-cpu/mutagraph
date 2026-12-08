"""Mine simple, endpoint-selective two-hop implications from a clean edge list."""
from collections import defaultdict


_MAX_JOINS = 50_000  # Before expanding any middle node, including parallel typed paths.
_MAX_GUARDS = 3


def _quote(name):
    return '`' + name.replace('`', '``') + '`'


def _hop(typ, forward):
    rel = '[:' + _quote(typ) + ']'
    return '-' + rel + '->' if forward else '<-' + rel + '-'


def path_guards(typ, edges):
    """Yield up to three distinct R(a,b) => path(a,m,b) guards for this type.

    Rank by fewest *other* feasible pairs reached. For the contrast, use the
    observed R sources × R destinations, excluding loops and actual R pairs;
    labels and properties aren't inputs. Require at least one contrast and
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
    # Parallel copies of an edge don't supply independent evidence.
    left, right = defaultdict(set), defaultdict(set)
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
    reached = defaultdict(set)
    for m in middles:
        for a, t1, f1 in left[m]:
            for b, t2, f2 in right[m]:
                if a != b:  # The index already excludes a == m and m == b.
                    reached[t1, f1, t2, f2].add((a, b))

    ranked = sorted((len(pairs) - len(targets), motif) for motif, pairs in reached.items()
                    if targets <= pairs and 2 * (len(pairs) - len(targets)) <= contrasts)
    for _, (t1, f1, t2, f2) in ranked[:_MAX_GUARDS]:
        query = (f'MATCH (a)-[r:{_quote(typ)}]->(b) WHERE NOT EXISTS {{ '
                 f'MATCH (a){_hop(t1, f1)}(m){_hop(t2, f2)}(b) '
                 'WHERE a <> b AND a <> m AND m <> b } RETURN r.rid AS v')
        reads = sorted({f'R:{typ}', f'R:{t1}', f'R:{t2}', f'RP:{typ}.rid'})
        yield 'path', query, reads
