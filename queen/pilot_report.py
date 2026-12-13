"""Summarize a guided_explain.py --dump-samples file: best-of-k vs prompt hint.

    python3 queen/pilot_report.py work/pilot/pilot_samples.jsonl

Pure stdlib. Per method it reports: P(exact) per sample, positions with an exact sample
within the first k samples, P(mentions played move), and prose-quality proxies (all five
sections present, ANALYSIS "best move is" agrees with BEST_MOVE, critical line starts with
BEST_MOVE and is fully legal, share of move phrases that replay legally, |model win% -
Stockfish win%|, finish_reason == stop, tokens). Quality proxies are reported over all
samples and over exact samples only, so a hint is not credited for merely copying the move.
"""
import json
import sys
from collections import defaultdict
from statistics import mean, median


def pct(xs):
    xs = list(xs)
    return f'{100 * sum(xs) / len(xs):5.1f}%' if xs else '   n/a'


def quality(rows):
    a = [r['assess'] for r in rows]
    gaps = []
    for r in rows:
        mw = r['assess']['model_win']
        if mw is not None and r['sf']:
            gaps.append(abs(mw - r['sf'][0]['win']))
    return {
        'n': len(rows),
        'all5': pct(x['sections_present'] == 5 for x in a),
        'prose=BEST': pct(x['prose_best'] == x['uci'] for x in a if x['uci']),
        'crit[0]=BEST': pct(x['crit_first'] == x['uci'] for x in a if x['uci']),
        'crit legal': pct(x['crit_parsed'] > 0 and x['crit_legal'] == x['crit_parsed'] for x in a),
        'moves replay': f"{100 * sum(x['move_atoms_replayed'] for x in a) / max(1, sum(x['move_atoms'] for x in a)):5.1f}%",
        '|win gap| med': f'{median(gaps):5.1f}' if gaps else 'n/a',
        'stop': pct(r['finish_reason'] == 'stop' for r in rows),
        'tokens': f"{mean(r['generated_tokens'] for r in rows):6.0f}" if rows else 'n/a',
        'mentions played': pct(x['mentions_played'] for x in a),
    }


def main(path):
    by_pos = defaultdict(lambda: defaultdict(list))
    for line in open(path):
        r = json.loads(line)
        by_pos[r['id']][r['method']].append(r)
    methods = sorted({m for p in by_pos.values() for m in p})
    n = len(by_pos)
    print(f'{n} positions; methods {methods}\n')
    print('== hit rates ==')
    for m in methods:
        samples = [s for p in by_pos.values() for s in p.get(m, [])]
        ks = sorted({len(p[m]) for p in by_pos.values() if m in p})
        kmax = max(ks)
        line = [f'{m:6s} per-sample exact {pct(s["assess"]["tier"] == "exact" for s in samples)}',
                f'near {pct(s["assess"]["tier"] == "near" for s in samples)}']
        for k in range(1, kmax + 1):
            hit = sum(any(s['assess']['tier'] == 'exact' for s in sorted(p[m], key=lambda s: s['index'])[:k])
                      for p in by_pos.values())
            hitp = sum(any(s['assess']['tier'] == 'exact' and s['assess']['mentions_played']
                           for s in sorted(p[m], key=lambda s: s['index'])[:k]) for p in by_pos.values())
            line.append(f'k={k}: {hit}/{n} (+played {hitp})')
        print('  ' + '; '.join(line))
    any_exact = sum(any(s['assess']['tier'] == 'exact' for ss in p.values() for s in ss) for p in by_pos.values())
    any_near = sum(any(s['assess']['tier'] in ('exact', 'near') for ss in p.values() for s in ss)
                   for p in by_pos.values())
    print(f'  union of all methods: exact {any_exact}/{n}; exact-or-near {any_near}/{n}')
    print('\n== prose-quality proxies ==')
    cols = None
    for m in methods:
        samples = [s for p in by_pos.values() for s in p.get(m, [])]
        for label, rows in ((f'{m} all', samples),
                            (f'{m} exact', [s for s in samples if s['assess']['tier'] == 'exact'])):
            q = quality(rows)
            if cols is None:
                cols = list(q)
                print(f'{"":14s}' + ''.join(f'{c:>16s}' for c in cols))
            print(f'{label:14s}' + ''.join(f'{str(q[c]):>16s}' for c in cols))


if __name__ == '__main__':
    main(sys.argv[1])
