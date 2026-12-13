"""Make queen_pawn-8 explain STOCKFISH's move for each critical position (one model load).

Run with the MODEL venv python on a GPU node (see guided.sbatch):
    queen/qpython.sh queen/guided_explain.py \
        --input work/critical_positions.jsonl --output work/queen_guided.jsonl

The model is steered, not trusted: Stockfish's `best_uci` from the input is the target.
Each position runs through a schedule of sampling stages (`--schedule`, default
"hint:4,hint:8,native:8"; see README for the pilot that chose it):

  native:k   k samples with the model's own prompt (inference_config.json), distinct
             seeds; best-of-k rejection sampling on the parsed BEST_MOVE.
  hint:k     k samples with a prompt naming the target move in the model's POV tokens
             ("... explain why <PIECE_MK><SQUARE_36><SQUARE_45> is the best move ...").
  hintb:k    the native prompt + " The best move is <tokens>." (pilot only; weaker prose)

A position moves on to the next stage only while it has no sample whose BEST_MOVE equals
the target and that also mentions the player's move (`--until exact_played`, default), or
no exact sample at all (`--until exact`). `--no-early-stop` runs every stage for every position (pilot).
The chosen sample is ranked by: tier (exact > near > none), mentions of the played move,
finish_reason == "stop", lower win% gap, then generation order.

Tiers (Stockfish 19, MultiPV 3 at --sf-depth, from the side to move):
  exact  parsed BEST_MOVE == target_uci (input best_uci)
  near   BEST_MOVE is one of the MultiPV moves and within --near-win (3) win% of the best
  none   neither; explanation fields are null/empty, the frontend shows Stockfish only

Output: every input key, plus target_uci, target_san, match, explained_uci, explained_san,
explained_win_gap, samples_tried, method, mentions_played, sections, sections_san,
critical_line_san, text, raw_text, finish_reason, generated_tokens, request_seed. Bad input
lines get {..., "error"}. Results are appended + fsynced per --chunk positions; a rerun skips
ids already in the output.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from batch_explain import DEFAULT_MODEL_DIR, load_done_ids, parse_input  # noqa: E402

DEFAULT_STOCKFISH = Path('/data/user/demistry/chess-learning/bin/stockfish')
SECTION_NAMES = {'ANALYSIS': 'analysis', 'BEST_MOVE': 'best_move', 'CRITICAL_LINE': 'critical_line',
                 'PROMISING_MOVES': 'promising_moves', 'EVALUATION': 'evaluation'}
METHOD_LABEL = {'native': 'best_of_k', 'hint': 'prompt_hint', 'hintb': 'prompt_hint_suffix'}
HINT_PROMPTS = {
    'hint': 'Analyze the position carefully and explain why {move} is the best move for player.',
    'hintb': '{native} The best move is {move}.',
}
TIER_RANK = {'exact': 2, 'near': 1, 'none': 0}
MATE_CP = 100_000
# Phrases that introduce a root candidate ("The alternative 1...", "The best move is 1.").
# Move numbers are not a usable cue: in native output the player's SECOND move is also
# numbered "1...", while hinted output numbers moves normally.
ROOT_CUE = re.compile(r'(?i)(?:alternative|candidate|best move is|instead of|rather than)'
                      r'\s*(?:\d+\.(?:\.\.)?\s*)?$')
BEST_IS = re.compile(r'best move is\s*(?:\d+\.(?:\.\.)?\s*)?$', re.I)


def log(msg):
    print(f'[guided {time.strftime("%H:%M:%S")}] {msg}', file=sys.stderr, flush=True)


def winp(cp):
    """Win% for the side the score is from (lichess model, same as chess_learning.analysis)."""
    import math
    if cp >= MATE_CP - 1000:
        return 100.0
    if cp <= -(MATE_CP - 1000):
        return 0.0
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def sample_seed(base_seed, rec, ply, method, i):
    """native sample 0 uses batch_explain's seed exactly; the others extend its key."""
    key = rec['game_id'] if isinstance(rec.get('game_id'), int) else rec['id']
    if not (method == 'native' and i == 0):
        key = f'{key}#{method}{i}'
    digest = hashlib.blake2b(f'{base_seed}|{key}|{ply}'.encode(), digest_size=8).digest()
    return int.from_bytes(digest, 'big') % (2**31 - 1)


# --------------------------------------------------------------------------- Stockfish

class StockfishPool:
    """MultiPV analysis from the side to move ([{uci, cp, win}], best first), run on
    `workers` engine processes in the background so it overlaps model load and decoding."""

    def __init__(self, path, depth, multipv, workers, threads):
        import queue
        import chess.engine
        self.limit, self.multipv = chess.engine.Limit(depth=depth), multipv
        self.idle, self.engines = queue.Queue(), []
        for _ in range(max(1, workers)):
            eng = chess.engine.SimpleEngine.popen_uci(str(path))
            eng.configure({'Threads': threads, 'Hash': 256})
            self.engines.append(eng)
            self.idle.put(eng)
        self.ex = ThreadPoolExecutor(len(self.engines))

    def _one(self, board):
        eng = self.idle.get()
        try:
            infos = eng.analyse(board, self.limit, multipv=self.multipv)
        finally:
            self.idle.put(eng)
        rows = []
        for info in infos:
            if not info.get('pv'):
                continue
            cp = info['score'].pov(board.turn).score(mate_score=MATE_CP)
            rows.append({'uci': info['pv'][0].uci(), 'cp': cp, 'win': round(winp(cp), 2)})
        return rows

    def submit(self, board):
        return self.ex.submit(self._one, board.copy(stack=False))

    def close(self):
        self.ex.shutdown()
        for eng in self.engines:
            eng.quit()


# --------------------------------------------------------------------------- parsing

def move_tokens(board, move, Translator):
    return Translator(board.turn).move(board, move).machine


def san_section(raw, root, an):
    """Replace each POV move atom in `raw` with SAN where it replays legally.

    Atoms are replayed on a stack of positions along the current variation: an atom is
    tried at the newest position first, then back towards the root (a sibling or a new
    variation); after "The alternative/candidate", "best move is", "instead of" or
    "rather than" the root is tried first. Unplayable atoms stay as tokens.
    Returns (text, [(fen_before, san), ...]).
    """
    import chess
    pov = root.turn
    stack = [root.copy(stack=False)]
    out, moves, pos = [], [], 0
    for m in an.MOVE.finditer(raw):
        order = list(range(len(stack) - 1, -1, -1))
        if ROOT_CUE.search(raw[max(0, m.start() - 40):m.start()]):
            order = [0] + order[:-1]
        hit = None
        for i in order:
            mv, _ = an.pov_move(m, stack[i], pov)
            if mv is not None:
                hit = (i, mv)
                break
        out.append(raw[pos:m.start()])
        end = m.end()
        if hit is None:
            out.append(m.group(0))
        else:
            i, mv = hit
            board = stack[i]
            san = board.san(mv)
            moves.append((board.fen(), san))
            nxt = board.copy(stack=False)
            nxt.push(mv)
            del stack[i + 1:]
            stack.append(nxt)
            out.append(san)
            if san[-1] in '+#' and raw[end:end + 1] in ('+', '#'):
                end += 1  # the model's own check mark; SAN already carries it
        pos = end
    out.append(raw[pos:])
    return ''.join(out), moves


def assess(raw, board, target, played, near, an):
    """Parse one generation and score it against Stockfish. Pure function of the text."""
    fen = board.fen()
    best = an.legal_structured_best(fen, raw)
    uci = best.uci() if best else None
    if uci == target:
        tier, gap = 'exact', 0.0
    elif uci in near:
        tier, gap = 'near', near[uci]
    else:
        tier, gap = 'none', None
    fields = an.field_map(raw)
    mentions = False
    if played:
        for name in ('ANALYSIS', 'BEST_MOVE', 'PROMISING_MOVES'):
            for atom in an.MOVE.finditer(fields.get(name, '')):
                mv, _ = an.pov_move(atom, board.copy(stack=False), board.turn)
                if mv is not None and mv.uci() == played:
                    mentions = True
                    break
            if mentions:
                break
    # Prose consistency: the move after "best move is" in ANALYSIS vs BEST_MOVE.
    prose_best = None
    analysis_text = fields.get('ANALYSIS', '')
    for atom in an.MOVE.finditer(analysis_text):
        if BEST_IS.search(analysis_text[max(0, atom.start() - 40):atom.start()]):
            mv, _ = an.pov_move(atom, board.copy(stack=False), board.turn)
            prose_best = mv.uci() if mv else 'illegal'
            break
    crit = an.parse_critical(fen, raw)
    n_atoms = n_san = 0
    for name in SECTION_NAMES:
        body = fields.get(name, '')
        n_atoms += len(list(an.MOVE.finditer(body)))
        n_san += len(san_section(body, board, an)[1])
    ev, _ = an.parse_model_evaluation(raw, board.turn)
    return {'uci': uci, 'tier': tier, 'gap': gap, 'mentions_played': mentions,
            'prose_best': prose_best, 'sections_present': sum(n in fields for n in SECTION_NAMES),
            'crit_parsed': crit['parsed_move_count'], 'crit_legal': len(crit['legal_steps']),
            'crit_first': crit['legal_steps'][0]['uci'] if crit['legal_steps'] else None,
            'move_atoms': n_atoms, 'move_atoms_replayed': n_san,
            'model_win': round(100 * ev['winrate'], 1) if ev else None}


def rank(s):
    a = s['assess']
    return (TIER_RANK[a['tier']], a['mentions_played'], s['finish_reason'] == 'stop',
            -(a['gap'] or 0.0), -s['order'])


def parsed_fields(raw, board, an, Translator):
    """Text-derived output fields: text, sections, sections_san, critical_line_san."""
    tr = Translator(board.turn)
    fields = an.field_map(raw)
    sections = {v: tr.decode_absolute(fields.get(k, '')) for k, v in SECTION_NAMES.items()}
    sections_san = {v: tr.decode_absolute(san_section(fields.get(k, ''), board, an)[0])
                    for k, v in SECTION_NAMES.items()}
    crit_san, b = [], board.copy(stack=False)
    for step in an.parse_critical(board.fen(), raw)['legal_steps']:
        mv = b.parse_uci(step['uci'])
        crit_san.append(b.san(mv))
        b.push(mv)
    return {'text': tr.decode_absolute(raw), 'sections': sections, 'sections_san': sections_san,
            'critical_line_san': crit_san}


def rebuild(path, an, Translator):
    """Re-derive the text fields of an existing output from raw_text (CPU only, atomic)."""
    import chess
    tmp = path.with_name(path.name + '.rebuild.tmp')
    n = changed = 0
    with path.open(encoding='utf-8') as src, tmp.open('w', encoding='utf-8') as dst:
        for line in src:
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get('raw_text') and 'error' not in r:
                new = parsed_fields(r['raw_text'], chess.Board(r['fen']), an, Translator)
                changed += any(r.get(k) != v for k, v in new.items())
                r.update(new)
                n += 1
            dst.write(json.dumps(r, ensure_ascii=False) + '\n')
        dst.flush()
        os.fsync(dst.fileno())
    os.replace(tmp, path)
    log(f'rebuilt {n} records in {path}; {changed} changed')
    print(json.dumps({'rebuilt': n, 'changed': changed}))


def build_record(rec, board, target, sel, n_tried, methods_tried, an, Translator):
    tr = Translator(board.turn)
    out = {**rec, 'target_uci': target.uci(), 'target_san': board.san(target)}
    empty = {v: '' for v in SECTION_NAMES.values()}
    if sel is None or sel['assess']['tier'] == 'none':
        out.update({'match': 'none', 'explained_uci': None, 'explained_san': None,
                    'explained_win_gap': None, 'samples_tried': n_tried,
                    'method': '+'.join(METHOD_LABEL[m] for m in methods_tried),
                    'mentions_played': False, 'sections': empty, 'sections_san': dict(empty),
                    'critical_line_san': [], 'text': None, 'raw_text': None,
                    'finish_reason': None, 'generated_tokens': None, 'request_seed': None})
        return out
    a, raw = sel['assess'], sel['text']
    explained = board.parse_uci(a['uci'])
    out.update({'match': a['tier'], 'explained_uci': a['uci'], 'explained_san': board.san(explained),
                'explained_win_gap': a['gap'], 'samples_tried': n_tried,
                'method': METHOD_LABEL[sel['method']], 'mentions_played': a['mentions_played'],
                **parsed_fields(raw, board, an, Translator), 'raw_text': raw,
                'finish_reason': sel['finish_reason'], 'generated_tokens': sel['generated_tokens'],
                'request_seed': sel['seed']})
    return out


def parse_schedule(text):
    stages = []
    for part in text.split(','):
        method, _, k = part.strip().partition(':')
        if method not in METHOD_LABEL or not k.isdigit() or int(k) < 1:
            raise ValueError(f'bad schedule stage {part!r}; use e.g. native:4,native:16')
        stages.append((method, int(k)))
    return stages


# --------------------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--model-dir', type=Path, default=DEFAULT_MODEL_DIR)
    p.add_argument('--input', type=Path, help='required unless --rebuild')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--schedule', default='hint:4,hint:8,native:8')
    p.add_argument('--until', choices=['exact', 'exact_played'], default='exact_played',
                   help='stop sampling a position once it has such a sample')
    p.add_argument('--no-early-stop', action='store_true', help='run every stage for every position')
    p.add_argument('--rebuild', action='store_true',
                   help='only re-derive text/sections/sections_san/critical_line_san of --output '
                        'from raw_text (CPU, no model), e.g. after a parser change')
    p.add_argument('--dump-samples', type=Path, help='also append every sample + its assessment here')
    p.add_argument('--stockfish', type=Path, default=DEFAULT_STOCKFISH)
    p.add_argument('--sf-depth', type=int, default=16)
    p.add_argument('--sf-multipv', type=int, default=3)
    p.add_argument('--sf-workers', type=int, default=4)
    p.add_argument('--sf-threads', type=int, default=2)
    p.add_argument('--near-win', type=float, default=3.0, help='max win%% gap for the "near" tier')
    p.add_argument('--max-tokens', type=int, default=2048)
    p.add_argument('--temperature', type=float, default=0.6)
    p.add_argument('--seed', type=int, default=20260823)
    p.add_argument('--gpu-memory-utilization', type=float, default=0.72)
    p.add_argument('--max-num-seqs', type=int, default=128)
    p.add_argument('--chunk', type=int, default=100, help='positions per flush')
    p.add_argument('--batch', type=int, default=512, help='requests per generate() call')
    p.add_argument('--dtype', choices=['bfloat16', 'float16'], default='bfloat16')
    args = p.parse_args()
    stages = parse_schedule(args.schedule)
    t_job = time.perf_counter()

    model_dir = args.model_dir.resolve()
    settings = json.loads((model_dir / 'inference_config.json').read_text())
    native_prompt = settings['prompt']
    # Same as infer.py / batch_explain.py; must precede the vLLM import.
    os.environ['PYTHONPATH'] = str(model_dir) + (os.pathsep + os.environ['PYTHONPATH'] if os.environ.get('PYTHONPATH') else '')
    os.environ['VLLM_ENABLE_V1_MULTIPROCESSING'] = '0'
    os.environ['VLLM_USE_FLASHINFER_SAMPLER'] = '0'
    os.environ['VLLM_DISABLE_REQUEST_ID_RANDOMIZATION'] = '1'
    os.environ.setdefault('TOKENIZERS_PARALLELISM', 'false')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    sys.path.insert(0, str(model_dir))
    import chess
    from utils import analysis as an
    from utils.translate_helpers import Translator

    if args.rebuild:
        rebuild(args.output, an, Translator)
        return
    if args.input is None:
        p.error('--input is required')
    done = load_done_ids(args.output)
    todo, errors, n_in = [], [], 0
    for rec, err in parse_input(args.input, chess):
        n_in += 1
        if rec['id'] in done:
            continue
        if err is None:
            board = chess.Board(rec['fen'])
            try:
                target = chess.Move.from_uci(str(rec.get('best_uci')))
                if target not in board.legal_moves:
                    err = f"best_uci {rec.get('best_uci')!r} is illegal in fen"
            except ValueError:
                err = f"missing or malformed best_uci {rec.get('best_uci')!r}"
        if err:
            errors.append((rec, err))
        else:
            todo.append({'rec': rec, 'board': board, 'target': target})
    log(f'input {n_in}; already done {n_in - len(todo) - len(errors)}; to run {len(todo)}; '
        f'invalid {len(errors)}; schedule {stages}; until {args.until}; early stop {not args.no_early_stop}')

    args.output.parent.mkdir(parents=True, exist_ok=True)
    out = args.output.open('a', encoding='utf-8')
    dump = args.dump_samples.open('a', encoding='utf-8') if args.dump_samples else None

    def emit(fh, records):
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + '\n')
        fh.flush()
        os.fsync(fh.fileno())

    emit(out, [{**rec, 'error': err} for rec, err in errors])
    if not todo:
        log('nothing to generate; processed 0 new positions')
        print(json.dumps({'processed': 0, 'invalid': len(errors), 'skipped_done': n_in - len(errors)}))
        return

    # Stockfish runs on the CPUs while the model loads and decodes; results are awaited
    # only when a position's first samples are assessed.
    sf = StockfishPool(args.stockfish, args.sf_depth, args.sf_multipv, args.sf_workers, args.sf_threads)
    for t in todo:
        t['sf_future'] = sf.submit(t['board'])
        t['samples'] = []

    def near_of(t):
        if 'near' not in t:
            rows = t['sf'] = t.pop('sf_future').result()
            top = rows[0]['win'] if rows else None
            t['near'] = {r['uci']: round(top - r['win'], 2) for r in rows
                         if r['uci'] != t['target'].uci() and top - r['win'] <= args.near_win}
        return t['near']

    import torch
    if not torch.cuda.is_available():
        raise SystemExit('CUDA is unavailable; launch through queen/qpython.sh on a GPU node.')
    from models.vllm.flamingo_generate import ChessFlamingoGenerator
    t0 = time.perf_counter()
    generator = ChessFlamingoGenerator(
        model_dir, model_dir / 'lc0', dtype=args.dtype,
        gpu_memory_utilization=args.gpu_memory_utilization,
        max_model_len=args.max_tokens + 256, max_num_seqs=args.max_num_seqs, seed=args.seed,
        enforce_eager=True, use_v1_vllm=True)
    load_s = time.perf_counter() - t0
    log(f'model loaded in {load_s:.1f}s on {torch.cuda.get_device_name()}')

    def satisfied(t):
        for s in t['samples']:
            a = s['assess']
            if a['tier'] == 'exact' and (args.until == 'exact' or a['mentions_played']):
                return True
        return False

    t_gen = time.perf_counter()
    n_done = n_gens = n_tokens = 0
    tiers = Counter()
    for start in range(0, len(todo), args.chunk):
        chunk = todo[start:start + args.chunk]
        t_c = time.perf_counter()
        for si, (method, k) in enumerate(stages):
            active = [t for t in chunk if args.no_early_stop or not satisfied(t)]
            if not active:
                break
            reqs = []
            for t in active:
                board, rec = t['board'], t['rec']
                if method == 'native':
                    prompt = native_prompt
                else:
                    prompt = HINT_PROMPTS[method].format(
                        move=move_tokens(board, t['target'], Translator), native=native_prompt)
                base = sum(kk for mm, kk in stages[:si] if mm == method)
                t.setdefault('methods', [])
                if method not in t['methods']:
                    t['methods'].append(method)
                for i in range(base, base + k):
                    reqs.append((t, method, i, prompt, sample_seed(args.seed, rec, board.ply(), method, i)))
            for b0 in range(0, len(reqs), args.batch):
                batch = reqs[b0:b0 + args.batch]
                res = generator.generate(
                    [r[0]['board'].fen() for r in batch], [r[3] for r in batch],
                    [list(r[0]['rec'].get('history') or []) for r in batch],
                    max_tokens=args.max_tokens, temperature=args.temperature,
                    top_k=20, top_p=0.95, repetition_penalty=1.0, seeds=[r[4] for r in batch])
                for (t, method, i, prompt, seed), g in zip(batch, res):
                    rec = t['rec']
                    s = {'method': method, 'index': i, 'seed': seed, 'text': g['text'],
                         'finish_reason': g.get('finish_reason'), 'generated_tokens': len(g['token_ids']),
                         'order': len(t['samples'])}
                    s['assess'] = assess(g['text'], t['board'], t['target'].uci(), rec.get('played_uci'),
                                         near_of(t), an)
                    t['samples'].append(s)
                    n_gens += 1
                    n_tokens += s['generated_tokens']
            log(f'chunk {start // args.chunk + 1} stage {si + 1} {method}:{k}: {len(active)} positions, '
                f'{len(reqs)} samples, {time.perf_counter() - t_c:.1f}s into chunk')
        records = []
        for t in chunk:
            sel = max(t['samples'], key=rank) if t['samples'] else None
            r = build_record(t['rec'], t['board'], t['target'], sel, len(t['samples']),
                             t.get('methods', []), an, Translator)
            tiers[r['match']] += 1
            records.append(r)
        emit(out, records)
        if dump:
            emit(dump, [{'id': t['rec']['id'], 'target_uci': t['target'].uci(),
                         'played_uci': t['rec'].get('played_uci'), 'sf': t['sf'],
                         'eval_before': t['rec'].get('eval_before'), 'color': t['rec'].get('color'),
                         'turn_white': t['board'].turn, 'phase': t['rec'].get('phase'),
                         **{k: v for k, v in s.items() if k != 'order'}}
                        for t in chunk for s in t['samples']])
        n_done += len(chunk)
        for t in chunk:
            t.pop('samples', None)  # free memory
        dt = time.perf_counter() - t_c
        log(f'chunk {start // args.chunk + 1}: {len(chunk)} positions in {dt:.1f}s '
            f'({60 * len(chunk) / dt:.1f} pos/min); {n_done}/{len(todo)} done; tiers so far {dict(tiers)}')
    gen_s = time.perf_counter() - t_gen
    sf.close()
    out.close()
    if dump:
        dump.close()
    summary = {'processed': n_done, 'invalid': len(errors), 'skipped_done': n_in - len(todo) - len(errors),
               'tiers': dict(tiers), 'samples': n_gens, 'mean_samples_per_position': round(n_gens / n_done, 2),
               'model_load_s': round(load_s, 1), 'generate_s': round(gen_s, 1),
               'job_python_s': round(time.perf_counter() - t_job, 1),
               'positions_per_min': round(60 * n_done / gen_s, 2), 'generated_tokens': n_tokens,
               'tokens_per_s': round(n_tokens / gen_s, 1), 'gpu': torch.cuda.get_device_name(),
               'schedule': args.schedule, 'until': args.until, 'early_stop': not args.no_early_stop,
               'max_num_seqs': args.max_num_seqs, 'temperature': args.temperature,
               'sf_depth': args.sf_depth, 'near_win': args.near_win}
    log('summary ' + json.dumps(summary))
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
