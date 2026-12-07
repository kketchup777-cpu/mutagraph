"""Mine §5.2 guards from a clean Relate graph and survivor footprints (no mutant specs).

Use synthesize(store, checks, report=...) or synthesize(store, checks, ledger=...).
The result is a new, augmented checks document. Nothing writes to either input store.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

os.environ.update(DO_NOT_TRACK="1", RELATE_TELEMETRY="off")
import relate

if __package__:
    from .motifs import path_guards
else:
    from motifs import path_guards


SURVIVORS = {"SURVIVED_UNGUARDED", "SURVIVED_GUARDED"}


def quote(name):
    return "`" + name.replace("`", "``") + "`"


def literal(value):
    if type(value) is date:
        return "date('" + value.isoformat() + "')"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def targets(report, ledger):
    """The only mutation evidence used is (class, op, footprint); not IDs/values."""
    if (report is None) == (ledger is None):
        raise ValueError("supply exactly one report or ledger")
    if ledger is not None:
        with relate.connect(str(ledger), read_only=True) as db:
            rows = [(r['class'], r['op'], r['key']) for r in db.execute(
                'MATCH (m:Mutant)-[:TOUCHES]->(f:Footprint) '
                'RETURN m.class AS class, m.op AS op, f.key AS key')]
    else:
        rows = [(m['class'], m['op'], key) for m in report['mutants'] for key in m['touches']]
    cosmetic = {k for _, op, k in rows if op == 'EQ_SET_COSMETIC'}
    return sorted({k for cls, _, k in rows if cls in SURVIVORS} - cosmetic)


@dataclass
class Edge:
    a: int
    t: str
    b: int
    props: dict


class Graph:
    def __init__(self, db):
        self.props = {}
        self.labels = {}
        self.cohorts = defaultdict(list)
        for row in db.execute('MATCH (n) RETURN id(n) AS i, labels(n) AS ls, properties(n) AS p'):
            i = row['i']
            self.labels[i] = row['ls']
            self.props[i] = row['p']
            for label in row['ls']:
                self.cohorts[label].append(i)
        self.edges = defaultdict(list)
        self.triples = []
        self.incident = defaultdict(set)
        for row in db.execute('MATCH (a)-[r]->(b) RETURN id(a) AS a, type(r) AS t, '
                              'id(b) AS b, properties(r) AS p'):
            edge = Edge(row['a'], row['t'], row['b'], row['p'])
            self.edges[edge.t].append(edge)
            self.triples.append((edge.a, edge.t, edge.b))
            self.incident[edge.a].add(('out', edge.t))
            self.incident[edge.b].add(('in', edge.t))
        self.incident_types = {
            l: sorted({t for i in ids for _, t in self.incident.get(i, ())})
            for l, ids in self.cohorts.items()
        }

    def active(self, var, label):
        # Name the observed relationship types explicitly so `reads` can describe
        # this predicate. Nodes attached solely by a new, unknown type aren't evidence.
        types = '|'.join(quote(t) for t in self.incident_types[label])
        return f'EXISTS {{ ({var})-[:{types}]-() }}'

    def connected(self, label):
        return [i for i in self.cohorts[label] if self.incident.get(i)]


def hop(var, typ, direction, rel=''):
    edge = '[' + rel + ':' + quote(typ) + ']'
    return f'({var})-{edge}->()' if direction == 'out' else f'({var})<-{edge}-()'


def structure(g, typ):
    """Bounds on typed degrees, by endpoint role; paths constrain *which* target."""
    edges = g.edges[typ]
    # Even losing the only link (and thus both endpoint roles) must be visible.
    yield 'edge-floor', (f'MATCH ()-[r:{quote(typ)}]->() WITH count(r) AS n '
                         f'WHERE n < {len(edges)} RETURN n AS v'), [f'R:{typ}']
    for direction in ('out', 'in'):
        degrees = Counter(e.a if direction == 'out' else e.b for e in edges)
        for label in sorted({l for i in degrees for l in g.labels[i]}):
            degs = [degrees[i] for i in g.connected(label)]
            lo, hi = min(degs), max(degs)
            prefix = (f'MATCH (x:{quote(label)}) WHERE {g.active("x", label)} '
                      f'OPTIONAL MATCH {hop("x", typ, direction, "r")} WITH x, count(r) AS n ')
            guard = f'n <> {lo}' if lo == hi else (f'n < {lo} OR n > {hi}' if lo else f'n > {hi}')
            yield 'degree', prefix + f'WHERE {guard} RETURN x.uid AS v', [
                f'L:{label}', f'P:{label}.uid', *(f'R:{t}' for t in g.incident_types[label])]
    yield from path_guards(typ, g.triples)


def scalar_kind(values):
    if not values or len({type(v) for v in values}) != 1:
        return None
    return {str: 'STRING', bool: 'BOOLEAN', float: 'FLOAT', int: 'INTEGER', date: 'DATE',
            datetime: 'ZONED DATETIME'}.get(type(values[0]))


def category(values):
    # Require repeated evidence; never use an unbounded list of IDs/free text as an enum.
    return (all(type(v) is bool or (type(v) is str and len(v) <= 40) for v in values)
            and len(set(values)) <= min(8, len(values) // 2))


def property_guards(g, owner, key, on_edge):
    """Infer type/presence + scalar envelope, foreign key, or conditional value constraints."""
    typ = quote(owner)
    field = ('r.' if on_edge else 'x.') + quote(key)
    if on_edge:
        members = g.edges[owner]
        samples = [e.props.get(key) for e in members]
        start = f'MATCH (a)-[r:{typ}]->(b) WHERE '
        end = ' RETURN r.rid AS v'
        reads = [f'R:{owner}', f'RP:{owner}.{key}', f'RP:{owner}.rid']
    else:
        members = g.connected(owner)
        samples = [g.props[i].get(key) for i in members]
        start = f'MATCH (x:{typ}) WHERE {g.active("x", owner)} AND '
        end = ' RETURN x.uid AS v'
        reads = [f'L:{owner}', f'P:{owner}.{key}', f'P:{owner}.uid',
                 *(f'R:{t}' for t in g.incident_types[owner])]
    vals = [v for v in samples if v is not None]
    kind = scalar_kind(vals)
    if not vals:
        return
    required = len(samples) == len(vals)
    bad = [f'{field} IS NULL'] if required else []
    # valueType spelling for datetimes depends on zone. Do not guess.
    if kind and kind != 'ZONED DATETIME':
        bad.append(f'({field} IS NOT NULL AND valueType({field}) <> {literal(kind + " NOT NULL")})')
    if kind in ('DATE', 'INTEGER', 'FLOAT') and (kind != 'FLOAT' or all(map(math.isfinite, vals))):
        bad.extend([f'{field} < {literal(min(vals))}', f'{field} > {literal(max(vals))}'])
    elif kind == 'STRING' and category(vals):
        bad.append(f'NOT ({field} IN {literal(sorted(set(vals)))})')
    if bad:
        yield 'profile', start + '(' + ' OR '.join(bad) + ')' + end, reads

    if kind == 'STRING' and key not in ('uid', 'rid'):
        # A consistently resolving reference is more useful than pinning string literals.
        distinct = set(vals)
        for target, ids in sorted(g.cohorts.items()):
            if len(distinct) >= 2 and distinct <= {g.props[i].get('uid') for i in ids}:
                yield 'reference', (start + f'{field} IS NOT NULL AND NOT EXISTS {{ '
                                    f'(z:{quote(target)}) WHERE z.uid = {field} }}' + end), [
                    *reads, f'L:{target}', f'P:{target}.uid']
    if not on_edge and kind in ('BOOLEAN', 'STRING') and category(vals):
        # Incident roles can partition an otherwise valid enum (e.g. only one role signs).
        roles = sorted({role for i in members for role in g.incident[i]})
        for direction, reltype in roles:
            group = [g.props[i].get(key) for i in members if (direction, reltype) in g.incident[i]]
            if len(group) >= 2 and len(set(group)) == 1 and group[0] is not None and len(set(vals)) > 1:
                yield 'role-value', (start + f'EXISTS {{ {hop("x", reltype, direction)} }} AND '
                                     f'({field} IS NULL OR {field} <> {literal(group[0])})' + end), [
                    *reads, f'R:{reltype}']
    if on_edge and kind == 'DATE':
        # A typed event date may be bounded by dates on either endpoint, without consulting a clock.
        for side in ('a', 'b'):
            ids = [getattr(e, side) for e in members]
            labels = {g.labels[i][0] for i in ids if g.labels[i]}
            if len(labels) != 1 or any(not g.labels[i] for i in ids):
                continue
            label, = labels
            common = set.intersection(*(set(g.props[i]) for i in ids))
            for k in sorted(common):
                pairs = [(v, g.props[i][k]) for v, i in zip(samples, ids) if v is not None]
                if len(pairs) < 2 or not all(type(x) is date for _, x in pairs):
                    continue
                comp = '<' if all(v >= x for v, x in pairs) else '>' if all(v <= x for v, x in pairs) else None
                if comp:
                    yield 'event-order', start + f'{side}:{quote(label)} AND {field} {comp} {side}.{quote(k)}' + end, [
                        *reads, f'L:{label}', f'P:{label}.{k}']


def mine(g, wanted):
    # Match schema-derived keys rather than parsing dotted names supplied by a report.
    wanted = set(wanted)
    for label in sorted(g.cohorts):
        cohort = g.connected(label)
        if f'L:{label}' in wanted:
            # A one-sided low-water mark catches the loss of a real isolated entity
            # without treating an additional isolated draft as a violation.
            yield 'label-floor', (f'MATCH (x:{quote(label)}) WITH count(x) AS n '
                                  f'WHERE n < {len(g.cohorts[label])} RETURN n AS v'), [f'L:{label}']
        for key in sorted({k for i in cohort for k in g.props[i]}):
            if f'P:{label}.{key}' in wanted:
                yield from property_guards(g, label, key, False)
    for typ, edges in sorted(g.edges.items()):
        if f'R:{typ}' in wanted:
            yield from structure(g, typ)
        for key in sorted({k for e in edges for k in e.props}):
            if f'RP:{typ}.{key}' in wanted:
                yield from property_guards(g, typ, key, True)


def synthesize(store, checks, *, report=None, ledger=None):
    """Return a deep copy of checks with deterministic, clean-validated proposals appended."""
    result = deepcopy(checks)
    wanted = targets(report, ledger)
    if not wanted:
        return result
    with TemporaryDirectory(prefix='mutagraph-synth-') as tmp:
        snapshot = Path(tmp) / 'target.rl'
        subprocess.run(['relate', 'clone', str(Path(store).resolve(strict=True)), str(snapshot)],
                       capture_output=True, check=True)
        with relate.connect(str(snapshot), read_only=True) as db:
            graph = Graph(db)
            seen = {c['cypher'] for c in checks['checks']}
            ids = {c['id'] for c in checks['checks']}
            for family, query, reads in mine(graph, wanted):
                if query in seen:
                    continue
                rows = list(db.execute(query, checks.get('params', {})))
                if rows:
                    raise ValueError(f'candidate {family} contradicts its clean evidence: {query}')
                digest = hashlib.sha256(query.encode()).hexdigest()[:16]
                cid = f'S-{family}-{digest}'
                if cid in ids:
                    raise ValueError(f'check ID collision: {cid}')
                result['checks'].append(dict(id=cid, suite='graph', clause=f'observed:{family}',
                                             cypher=query, reads=sorted(set(reads))))
                ids.add(cid)
                seen.add(query)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, required=True)
    parser.add_argument('--checks', type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--report', type=Path)
    source.add_argument('--ledger', type=Path)
    parser.add_argument('--out', type=Path, help='new augmented checks.json; default: stdout')
    args = parser.parse_args()
    if args.out and any(args.out.resolve().is_relative_to(p.resolve()) for p in
                        (args.store, args.ledger) if p is not None):
        parser.error('--out must be outside the target and ledger stores')
    checks = json.loads(args.checks.read_text())
    report = json.loads(args.report.read_text()) if args.report else None
    augmented = synthesize(args.store, checks, report=report, ledger=args.ledger)
    contents = json.dumps(augmented, indent=2, ensure_ascii=False) + '\n'
    if args.out:
        with args.out.open('x', encoding='utf-8') as f:
            f.write(contents)
    else:
        print(contents, end='')


if __name__ == '__main__':
    main()
