"""Measure a paired replay, not a score estimate. Never writes to eval/ or to the target."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

os.environ.update(DO_NOT_TRACK='1', RELATE_TELEMETRY='off')
import relate

if __package__:
    from . import replay, synth
else:
    import replay
    import synth

ROOT = Path(__file__).resolve().parents[2]
MEMORY = ROOT / 'examples/agent_memory'
# Pin the artifact, not just its length: concurrent eval jobs can replace eval/out.
FROZEN_DECK_SHA = '9d79a29537bfe8b003ca8a90831603469e3fd747c1d832ff4922e1b52bad5ceb'


def save(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def metrics(report, checks):
    suites = {c['id']: c['suite'] for c in checks['checks']}
    kills = Counter()
    for m in report['mutants']:
        if not m['equivalent']:
            kills.update({suites[c] for c in m['killed_by']})
    return {**report['summary'], 'graph_killed': kills['graph'], 'naive_killed': kills['naive'],
            'checks': len(checks['checks'])}


def measure(domain, store, checks_path, spec_path, out):
    out.mkdir()
    before_hash = sha(store)
    with TemporaryDirectory(prefix='mutagraph-catalog-') as tmp:
        snapshot = Path(tmp) / 'catalog.rl'
        subprocess.run(['relate', 'clone', str(store.resolve(strict=True)), str(snapshot)],
                       capture_output=True, check=True)
        with relate.connect(str(snapshot), read_only=True) as db:
            graph = {k: db.execute(q).single()['n'] for k, q in (
                ('nodes', 'MATCH (n) RETURN count(n) AS n'),
                ('relationships', 'MATCH ()-[r]->() RETURN count(r) AS n'))}
    deck = spec_path.read_bytes()
    deck_hash = hashlib.sha256(deck).hexdigest()
    if domain == 'loto' and deck_hash != FROZEN_DECK_SHA:
        raise ValueError(f'not the frozen 200-mutant deck (SHA-256: {deck_hash}); use evidence/loto/bench_spec.jsonl')
    specs = [json.loads(line) for line in deck.splitlines() if line.strip()]
    if len({s['id'] for s in specs}) != len(specs):
        raise ValueError('replay deck contains duplicate ids')
    checks = json.loads(checks_path.read_text())
    before = replay.replay(store, checks, specs)
    t0 = perf_counter()
    augmented = synth.synthesize(store, checks, report=before)
    synth_ms = (perf_counter() - t0) * 1000
    after = replay.replay(store, augmented, specs)
    if before_hash != sha(store):
        raise RuntimeError('source store changed during replay or synthesis')
    for m, n in zip(before['mutants'], after['mutants'], strict=True):
        old_ids = before['clean'].keys()
        if (m['touches'] != n['touches'] or m['spec'] != n['spec']
                or set(m['killed_by']) != set(n['killed_by']) & old_ids):
            raise RuntimeError(f'unpaired trial or original check changed at {m["id"]}')
    rules = augmented['checks'][len(checks['checks']):]
    bm, am = metrics(before, checks), metrics(after, augmented)
    # Post-hoc ablation from the exact per-check kill lists (no rule selection).
    graph_ids = {c['id'] for c in augmented['checks'] if c['suite'] == 'graph'}
    floors = {c['id'] for c in rules if c['clause'] in {'observed:label-floor', 'observed:edge-floor'}}
    transitions = Counter((a['class'], b['class']) for a, b in zip(before['mutants'], after['mutants']))
    stats = {'domain': domain, 'graph': graph, 'before': bm, 'after': am,
             'graph_kills_without_new_floors': sum(bool((graph_ids - floors).intersection(m['killed_by']))
                                                   for m in after['mutants'] if not m['equivalent']),
             'transitions': {f'{a} -> {b}': n for (a, b), n in sorted(transitions.items())},
             'deck_sha256': deck_hash, 'checks_sha256': sha(checks_path),
             'source_bytes_unchanged': True, 'relate_version': relate.__version__,
             'rule_families': dict(Counter(c['clause'] for c in rules)),
             'ops': dict(Counter(s['op'] for s in specs))}
    for name, doc in [('before', before), ('after', after), ('augmented', augmented),
                      ('rules', rules), ('metrics', stats)]:
        save(out / (name + '.json'), doc)
    print(f'{domain}: {bm["graph_killed"]}/{bm["semantic"]} → {am["graph_killed"]}/{am["semantic"]} '
          f'graph kills; {len(rules)} proposals; classes {bm["classes"]} → {am["classes"]}')
    print(f'  median replay ms (includes rollback audit): '
          f'{median(before["timings"]["per_mutant_ms"]):.2f} → {median(after["timings"]["per_mutant_ms"]):.2f}; '
          f'synthesis {synth_ms:.1f} ms')
    # A failed gate leaves the per-mutant reports available for inspection.
    if domain == 'loto':
        # The baseline is pinned; the post-synthesis target is the measured one.
        # It is 88.1%, not the 92.3% this file asserted before the profile/type-only
        # rules were replaced with value-pinning ones: those rules killed nothing
        # real, so the honest ceiling is lower. Every unguarded mutant must gain a
        # reader -- that is the guarantee synthesis makes -- but not every one is
        # caught, so the survivors are checked, not wished away.
        if not (bm['mutants'] == 200 and bm['semantic'] == 168 and bm['graph_killed'] == 105
                and bm['classes'].get('SURVIVED_UNGUARDED') == 10
                and am['kill_rate_graph'] >= .88 and not am['classes'].get('SURVIVED_UNGUARDED')):
            raise RuntimeError('LOTO experimental target not met; see metrics.json')
    elif not (bm['mutants'] >= 60 and len(stats['ops']) == 8 and am['graph_killed'] > bm['graph_killed']):
        raise RuntimeError('agent memory lift or sample coverage target not met')
    if any(stage['classes'].get('EQUIVALENT_FALSE_ALARM') for stage in [bm, am]):
        raise RuntimeError('an equivalent control changed a check result')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--domain', choices=['loto', 'agent_memory', 'both'], default='both')
    p.add_argument('--loto-store', type=Path, help='defaults to eval/out/source.rl, otherwise build a fresh temporary seed')
    p.add_argument('--loto-spec', type=Path, default=Path(__file__).parent / 'evidence/loto/bench_spec.jsonl',
                   help='frozen 200-mutant replay deck; defaults to the pinned evidence copy')
    p.add_argument('--out', type=Path, required=True, help='new directory for before/after reports and exact rules')
    args = p.parse_args()
    if relate.__version__ != '1.5.0':
        p.error(f'expected relate-db==1.5.0, got {relate.__version__}')
    if args.domain != 'agent_memory' and not args.loto_spec.is_file():
        p.error('missing frozen replay deck; pass --loto-spec from an existing benchmark output directory')
    args.out.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(prefix='mutagraph-fixtures-') as tmpdir:
        tmp = Path(tmpdir)
        if args.domain != 'agent_memory':
            frozen = ROOT / 'eval/frozen'
            store = args.loto_store or ROOT / 'eval/out/source.rl'
            if args.loto_store is None and not store.exists():
                store = tmp / 'loto.rl'
                with relate.connect(str(store)) as db:
                    db.execute((frozen / 'loto_seed.cypher').read_text())
            measure('loto', store, frozen / 'checks.json', args.loto_spec, args.out / 'loto')
        if args.domain != 'loto':
            store, deck = tmp / 'archive.rl', tmp / 'memory.jsonl'
            subprocess.run([sys.executable, str(MEMORY / 'build_store.py'), '--store', str(store),
                            '--spec', str(deck)], check=True)
            measure('agent_memory', store, MEMORY / 'checks.json', deck, args.out / 'agent_memory')


if __name__ == '__main__':
    main()
