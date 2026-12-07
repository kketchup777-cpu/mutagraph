"""Two-fold holdout of mutant IDs on one clean graph; not a new graph or held-out seeds."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

os.environ.update(DO_NOT_TRACK='1', RELATE_TELEMETRY='off')

if __package__:
    from . import replay, synth
else:
    import replay
    import synth


def _split(specs):
    folds = [[], []]
    ids = set()
    for spec in specs:
        mid = spec['id']
        if not isinstance(mid, str) or not mid or mid in ids:
            raise ValueError(f'expected a nonempty unique mutant ID, got {mid!r}')
        ids.add(mid)
        fold = hashlib.sha256(mid.encode('utf-8')).digest()[0] >> 7
        folds[fold].append(spec)
    if not all(folds):
        raise ValueError('both hash folds must contain at least one mutant')
    return folds


def _counts(rows, checks):
    classes = Counter(m['class'] for m in rows)
    graph = {c['id'] for c in checks['checks'] if c['suite'] == 'graph'}
    controls = classes['EQUIVALENT_OK'] + classes['EQUIVALENT_FALSE_ALARM']
    return {'mutants': len(rows), 'semantic': len(rows) - controls,
            'graph_killed': sum(not m['equivalent'] and not graph.isdisjoint(m['killed_by']) for m in rows),
            'union_killed': classes['KILLED'], 'survived_guarded': classes['SURVIVED_GUARDED'],
            'survived_unguarded': classes['SURVIVED_UNGUARDED'], 'controls': controls,
            'control_false_alarms': classes['EQUIVALENT_FALSE_ALARM']}


def crosscheck(store, checks: dict, specs: list) -> dict:
    """Return exact per-fold and pooled counts. Only training footprints feed synthesis."""
    decks = _split(specs)
    folds = []
    pooled = {'before': Counter(), 'after': Counter()}
    with TemporaryDirectory(prefix='mutagraph-crosscheck-') as tmp:
        # Pin one clean graph for every replay and synthesis, even if the live store advances.
        snapshot = Path(tmp) / 'clean.rl'
        subprocess.run(['relate', 'clone', str(Path(store).resolve(strict=True)), str(snapshot)],
                       check=True, stdout=subprocess.DEVNULL)
        baseline = replay.replay(snapshot, checks, specs)
        rows = {m['id']: m for m in baseline['mutants']}
        for fold, heldout in enumerate(decks):
            training = decks[1 - fold]
            # No IDs, spec payloads, full-deck summaries, or held-out results reach the miner.
            evidence = [{k: rows[s['id']][k] for k in ('class', 'op', 'touches')} for s in training]
            augmented = synth.synthesize(snapshot, checks, report={'mutants': evidence})
            trial = replay.replay(snapshot, augmented, heldout)
            old_clean = baseline['clean']
            if any(trial['clean'][cid] != clean for cid, clean in old_clean.items()):
                raise RuntimeError('original checks changed on the clean graph')
            before = [rows[s['id']] for s in heldout]
            after = trial['mutants']
            for m, n in zip(before, after, strict=True):
                if (m['spec'] != n['spec'] or m['touches'] != n['touches']
                        or set(m['killed_by']) != old_clean.keys() & n['killed_by']):
                    raise RuntimeError(f'unpaired result for mutant {m["id"]!r}')
            result = {'heldout_fold': fold, 'training_size': len(training), 'heldout_size': len(heldout),
                      'heldout_ids': [s['id'] for s in heldout],
                      'proposal_count': len(augmented['checks']) - len(checks['checks']),
                      'before': _counts(before, checks), 'after': _counts(after, augmented)}
            folds.append(result)
            for stage, total in pooled.items():
                total.update(result[stage])
    return {'scope': __doc__, 'split': 'high bit of SHA-256(UTF-8 mutant ID)',
            'relate_version': baseline['relate_version'], 'folds': folds,
            'pooled': {stage: dict(total) for stage, total in pooled.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', required=True, type=Path)
    parser.add_argument('--checks', required=True, type=Path, help='baseline checks.json')
    parser.add_argument('--spec', required=True, type=Path, help='mutant deck in JSON Lines format')
    parser.add_argument('--out', required=True, type=Path, help='new output JSON file; never overwritten')
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink() or args.out.resolve().is_relative_to(args.store.resolve()):
        parser.error('--out must be a new file outside the source store')
    checks = json.loads(args.checks.read_text(encoding='utf-8'))
    specs = [json.loads(line) for line in args.spec.read_text(encoding='utf-8').splitlines() if line.strip()]
    report = crosscheck(args.store, checks, specs)
    with args.out.open('x', encoding='utf-8') as f:
        json.dump(report, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write('\n')


if __name__ == '__main__':
    main()
