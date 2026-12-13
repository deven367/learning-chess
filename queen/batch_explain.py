"""Batch chess-position explanations with princeton-nlp/queen_pawn-8 (one model load).

Run with the MODEL venv python on a GPU node:
    /data/user/demistry/models/queen_pawn-8/.venv/bin/python queen/batch_explain.py \
        --input in.jsonl --output out.jsonl

Input  (JSONL): {"id": str, "fen": str, "history": [prior FENs, chronological, excluding fen]}
                + any extra keys (passed through to the output unchanged).
                Optional "game_id" (int): request seed then matches infer.py --game-id exactly.
Output (JSONL): {"id", "fen", "best_move_uci", "best_move_san", "move_source", "text",
                 "raw_text", "critical_line", "finish_reason", "generated_tokens",
                 "request_seed", "history_len"} + extra input keys;
                or {"id", "fen", "error", ...} for a line that failed validation.

Mirrors infer.py: same env vars before the vLLM import, same generator arguments,
sampling settings (top_k=20, top_p=0.95, repetition_penalty=1.0), move policy and
Translator decoding. Results are appended and flushed per chunk; rerunning skips ids
already present in the output (error records included: delete those lines to retry).

History: the bundled LC0 encoder (utils/lc0_planes.py) fills 8 board slots from the
current position plus the LAST 7 prior FENs; with no history it synthesizes them from
the current board. The full list is still used for the repetition flags, so it is
passed through untruncated (cost is negligible: history never enters the token
sequence, only the encoder). Every entry must be a FEN: a non-FEN entry would make the
bundled code reinterpret the list as UCI plies replayed from `fen`.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

DEFAULT_MODEL_DIR = Path('/data/user/demistry/models/queen_pawn-8')
CORE_KEYS = ('id', 'fen', 'best_move_uci', 'best_move_san', 'move_source', 'text',
             'raw_text', 'critical_line', 'finish_reason', 'generated_tokens',
             'request_seed', 'history_len')


def log(msg):
    print(f'[batch_explain {time.strftime("%H:%M:%S")}] {msg}', file=sys.stderr, flush=True)


def request_seed(base_seed, rec, ply):
    # infer.py: blake2b(f'{seed}|{game_id}|{ply}'). With an explicit integer game_id we
    # reproduce that exactly; otherwise the record id stands in for the game index.
    key = rec['game_id'] if isinstance(rec.get('game_id'), int) else rec['id']
    digest = hashlib.blake2b(f'{base_seed}|{key}|{ply}'.encode(), digest_size=8).digest()
    return int.from_bytes(digest, 'big') % (2**31 - 1)


def load_done_ids(path):
    """Ids already in the output; drops a torn final line left by a crash mid-write."""
    done = set()
    if not path.exists():
        return done
    raw = path.read_bytes()
    lines = raw.split(b'\n')
    good_len = 0
    for i, line in enumerate(lines):
        if not line.strip():
            good_len += len(line) + (1 if i < len(lines) - 1 else 0)
            continue
        try:
            done.add(json.loads(line)['id'])
        except (ValueError, KeyError, TypeError):
            if i == len(lines) - 1 or not any(l.strip() for l in lines[i + 1:]):
                log(f'truncating torn last line of {path}')
                with path.open('r+b') as f:
                    f.truncate(good_len)
                break
            raise SystemExit(f'{path}: corrupt line {i + 1}; fix or remove it before resuming')
        good_len += len(line) + 1
    return done


def parse_input(path, chess):
    """Yield (record, error) per non-blank line; validated records have error None."""
    seen = set()
    with path.open() as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError as e:
                yield {'id': f'line-{lineno}', 'fen': None}, f'invalid JSON: {e}'
                continue
            if not isinstance(rec, dict):
                yield {'id': f'line-{lineno}', 'fen': None}, 'line is not a JSON object'
                continue
            if rec.get('id') is None:
                rec['id'] = f'line-{lineno}'
            rec['id'] = str(rec['id'])
            if rec['id'] in seen:
                yield dict(rec, id=f"{rec['id']}#dup-line-{lineno}"), f"duplicate id {rec['id']!r}"
                continue
            seen.add(rec['id'])
            yield rec, validate(rec, chess)


def validate(rec, chess):
    fen = rec.get('fen')
    if not isinstance(fen, str) or not fen.strip():
        return 'missing "fen"'
    try:
        board = chess.Board(fen)
    except ValueError as e:
        return f'invalid FEN: {e}'
    if not board.is_valid():
        return f'illegal position: {board.status()!r}'
    hist = rec.get('history') or []
    if not isinstance(hist, list) or any(not isinstance(h, str) or '/' not in h for h in hist):
        return '"history" must be a list of FEN strings'
    for h in hist:
        try:
            chess.Board(h)
        except ValueError as e:
            return f'invalid history FEN {h!r}: {e}'
    return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--model-dir', type=Path, default=DEFAULT_MODEL_DIR)
    p.add_argument('--input', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--prompt', help='default: inference_config.json "prompt"')
    p.add_argument('--max-tokens', type=int, default=2048)
    p.add_argument('--temperature', type=float, default=0.6)
    p.add_argument('--seed', type=int, default=20260823)
    p.add_argument('--gpu-memory-utilization', type=float, default=0.72)
    p.add_argument('--max-num-seqs', type=int, default=32, help='vLLM batch capacity (model default 32)')
    p.add_argument('--chunk', type=int, default=64, help='positions per generate() call / flush')
    p.add_argument('--dtype', choices=['bfloat16', 'float16'], default='bfloat16')
    args = p.parse_args()
    if not 1 <= args.max_tokens <= 8192:
        p.error('--max-tokens must be between 1 and 8192')
    if not 0 < args.gpu_memory_utilization < 1:
        p.error('--gpu-memory-utilization must be between 0 and 1')
    if args.chunk < 1:
        p.error('--chunk must be >= 1')
    model_dir = args.model_dir.resolve()
    settings = json.loads((model_dir / 'inference_config.json').read_text())
    prompt = args.prompt if args.prompt is not None else settings['prompt']

    import chess  # safe before vLLM; everything vLLM-related waits for the env below

    done = load_done_ids(args.output)
    todo, errors, n_in = [], [], 0
    for rec, err in parse_input(args.input, chess):
        n_in += 1
        if rec['id'] in done:
            continue
        (errors if err else todo).append((rec, err))
    log(f'input {n_in} records; already done {n_in - len(todo) - len(errors)}; '
        f'to run {len(todo)}; invalid {len(errors)}')

    args.output.parent.mkdir(parents=True, exist_ok=True)
    out = args.output.open('a', encoding='utf-8')

    def emit(records):
        for r in records:
            out.write(json.dumps(r, ensure_ascii=False) + '\n')
        out.flush()
        os.fsync(out.fileno())

    emit([{**rec, 'id': rec['id'], 'fen': rec.get('fen'), 'error': err} for rec, err in errors])
    if not todo:
        log('nothing to generate; processed 0 new positions')
        print(json.dumps({'processed': 0, 'invalid': len(errors), 'skipped_done': n_in - len(errors)}))
        return

    # Same as infer.py, and it must precede the vLLM import.
    os.environ['PYTHONPATH'] = str(model_dir) + (os.pathsep + os.environ['PYTHONPATH'] if os.environ.get('PYTHONPATH') else '')
    os.environ['VLLM_ENABLE_V1_MULTIPROCESSING'] = '0'
    os.environ['VLLM_USE_FLASHINFER_SAMPLER'] = '0'
    os.environ['VLLM_DISABLE_REQUEST_ID_RANDOMIZATION'] = '1'
    os.environ.setdefault('TOKENIZERS_PARALLELISM', 'false')
    os.environ.setdefault('OMP_NUM_THREADS', '1')
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    sys.path.insert(0, str(model_dir))  # bundled models/ and utils/ packages
    import torch
    if not torch.cuda.is_available():
        raise SystemExit('CUDA is unavailable; CPU inference is not supported.')
    if args.dtype == 'bfloat16' and not torch.cuda.is_bf16_supported():
        raise SystemExit('GPU lacks BF16; try --dtype float16 (not validated).')
    from models.vllm.flamingo_generate import ChessFlamingoGenerator
    from utils.translate_helpers import Translator
    from utils.eval_policy import choose_move

    t0 = time.perf_counter()
    generator = ChessFlamingoGenerator(
        model_dir, model_dir / 'lc0', dtype=args.dtype,
        gpu_memory_utilization=args.gpu_memory_utilization,
        max_model_len=args.max_tokens + 256, max_num_seqs=args.max_num_seqs, seed=args.seed,
        enforce_eager=True, use_v1_vllm=True)
    load_s = time.perf_counter() - t0
    log(f'model loaded in {load_s:.1f}s on {torch.cuda.get_device_name()}')

    t_gen = time.perf_counter()
    n_done = n_tokens = 0
    for start in range(0, len(todo), args.chunk):
        chunk = [rec for rec, _ in todo[start:start + args.chunk]]
        boards = [chess.Board(r['fen']) for r in chunk]
        fens = [b.fen() for b in boards]
        histories = [list(r.get('history') or []) for r in chunk]
        seeds = [request_seed(args.seed, r, b.ply()) for r, b in zip(chunk, boards)]
        t_c = time.perf_counter()
        results = generator.generate(fens, [prompt] * len(chunk), histories,
            max_tokens=args.max_tokens, temperature=args.temperature,
            top_k=20, top_p=0.95, repetition_penalty=1.0, seeds=seeds)
        records = []
        for rec, board, fen, hist, seed, res in zip(chunk, boards, fens, histories, seeds, results):
            raw = res['text']
            best, source, critical = choose_move(fen, raw, seed, settings['move_policy'])
            # Parsing is not validation: never present an illegal move as the answer.
            legal = best if best is not None and best in board.legal_moves else None
            if best is not None and legal is None:
                source = f'{source}_illegal'
            try:
                text = Translator(board.turn).decode_absolute(raw)
            except Exception as e:  # keep raw_text; never lose a generation to decoding
                text, source = None, f'{source}|decode_error:{type(e).__name__}'
            core = {'id': rec['id'], 'fen': fen,
                    'best_move_uci': legal.uci() if legal else None,
                    'best_move_san': board.san(legal) if legal else None,
                    'move_source': source, 'text': text, 'raw_text': raw,
                    'critical_line': critical, 'finish_reason': res.get('finish_reason'),
                    'generated_tokens': len(res['token_ids']), 'request_seed': seed,
                    'history_len': len(hist)}
            extras = {k: v for k, v in rec.items() if k not in CORE_KEYS}
            records.append({**extras, **core})
            n_tokens += core['generated_tokens']
        emit(records)
        n_done += len(chunk)
        dt = time.perf_counter() - t_c
        log(f'chunk {start // args.chunk + 1}: {len(chunk)} positions in {dt:.1f}s '
            f'({60 * len(chunk) / dt:.1f} pos/min); {n_done}/{len(todo)} done')
    gen_s = time.perf_counter() - t_gen
    out.close()
    summary = {'processed': n_done, 'invalid': len(errors), 'skipped_done': n_in - len(todo) - len(errors),
               'model_load_s': round(load_s, 1), 'generate_s': round(gen_s, 1),
               'positions_per_min': round(60 * n_done / gen_s, 2),
               'generated_tokens': n_tokens, 'tokens_per_s': round(n_tokens / gen_s, 1),
               'gpu': torch.cuda.get_device_name(), 'max_num_seqs': args.max_num_seqs,
               'chunk': args.chunk, 'temperature': args.temperature, 'max_tokens': args.max_tokens}
    log('summary ' + json.dumps(summary))
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
