// applyUci: play one move on a FEN (the trainer shows the position after your move). Run: node --test web/tests/
// Expected FENs come from python-chess (`board.push_uci(u); board.fen()`), so they match the bundle's pv_fens/played_fen.
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { applyUci, fenKey } from "../static/study.js";

const CASES = {
  "pawn double push (no ep square: no enemy pawn beside it)": ["rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "e2e4", "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"],
  "knight move (halfmove clock, fullmove after black)": ["rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "g8f6", "rnbqkb1r/pppppppp/5n2/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 1 2"],
  "pawn capture": ["rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "e4d5", "rnbqkbnr/ppp1pppp/8/3P4/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 2"],
  "white castles kingside": ["r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 4 10", "e1g1", "r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R4RK1 b kq - 5 10"],
  "white castles queenside": ["r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 4 10", "e1c1", "r3k2r/pppppppp/8/8/8/8/PPPPPPPP/2KR3R b kq - 5 10"],
  "black castles kingside": ["r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R b KQkq - 4 10", "e8g8", "r4rk1/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQ - 5 11"],
  "black castles queenside": ["r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R b KQkq - 4 10", "e8c8", "2kr3r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQ - 5 11"],
  "rook leaves h1: loses K only": ["r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 4 10", "h1g1", "r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K1R1 b Qkq - 5 10"],
  "king steps (not castling): loses both": ["r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R3K2R w KQkq - 4 10", "e1f1", "r3k2r/pppppppp/8/8/8/8/PPPPPPPP/R4K1R b kq - 5 10"],
  "rook takes rook on a8: both sides lose a queenside right": ["r3k2r/1p5p/8/8/8/8/1P5P/R3K2R w KQkq - 0 1", "a1a8", "R3k2r/1p5p/8/8/8/8/1P5P/4K2R b Kk - 0 1"],
  "white takes en passant": ["rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", "e5f6", "rnbqkbnr/ppp1p1pp/5P2/3p4/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 3"],
  "black takes en passant": ["rnbqkbnr/pppp1ppp/8/8/3Pp3/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 3", "e4d3", "rnbqkbnr/pppp1ppp/8/8/8/3p4/PPP1PPPP/RNBQKBNR w KQkq - 0 4"],
  "double push beside an enemy pawn sets the ep square": ["rnbqkbnr/pppp1ppp/8/8/4p3/8/PPPPPPPP/RNBQKBNR w KQkq - 0 3", "d2d4", "rnbqkbnr/pppp1ppp/8/8/3Pp3/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 3"],
  "promotion to a queen": ["8/4P3/8/8/8/8/8/k6K w - - 0 50", "e7e8q", "4Q3/8/8/8/8/8/8/k6K b - - 0 50"],
  "under-promotion to a knight": ["8/4P3/8/8/8/8/8/k6K w - - 0 50", "e7e8n", "4N3/8/8/8/8/8/8/k6K b - - 0 50"],
  "capture-promotion to a rook": ["3r4/4P3/8/8/8/8/8/k6K w - - 0 50", "e7d8r", "3R4/8/8/8/8/8/8/k6K b - - 0 50"],
  "black capture-under-promotion to a bishop": ["k6K/8/8/8/8/8/3p4/4R3 b - - 0 50", "d2e1b", "k6K/8/8/8/8/8/8/4b3 w - - 0 51"],
};
for (const [name, [fen, uci, want]] of Object.entries(CASES)) {
  test(`applyUci: ${name}`, () => assert.equal(applyUci(fen, uci), want));
}

test("applyUci: no piece on the from square throws", () => {
  assert.throws(() => applyUci("8/8/8/8/8/8/8/k6K w - - 0 1", "e2e4"), /no piece on e2/);
});

// The real bundle (web/dist, built by `chess-learning web build`): applyUci must agree with the pipeline's
// python-chess boards for every study position, for the best move (pv_fens[0]) and the game move (played_fen).
const DIST = fileURLToPath(new URL("../dist/data/", import.meta.url));
test("applyUci agrees with pv_fens[0] and played_fen on every bundled position", { skip: !existsSync(DIST + "index.json") && "web/dist not built" }, () => {
  const index = JSON.parse(readFileSync(DIST + "index.json", "utf8"));
  const games = new Map();
  let best = 0, played = 0;
  const bad = [];
  for (const p of index.positions) {
    if (!games.has(p.uuid)) games.set(p.uuid, JSON.parse(readFileSync(`${DIST}games/${p.uuid}.json`, "utf8")));
    const d = games.get(p.uuid).positions[String(p.ply)];
    assert.ok(d, `position ${p.id} missing from its game file`);
    if (d.best_uci && d.pv_fens?.length) {
      assert.equal(d.pv_uci[0], d.best_uci, `${p.id}: pv starts with the best move`);
      if (fenKey(applyUci(d.fen, d.best_uci)) === fenKey(d.pv_fens[0])) best++; else bad.push(`${p.id} best ${d.best_uci}`);
    }
    if (d.played_uci && d.played_fen) {
      if (fenKey(applyUci(d.fen, d.played_uci)) === fenKey(d.played_fen)) played++; else bad.push(`${p.id} played ${d.played_uci}`);
    }
  }
  console.log(`# applyUci agreement: best ${best}/${index.positions.length}, played ${played}/${index.positions.length}, mismatches ${bad.length}`);
  assert.deepEqual(bad, []);
  assert.equal(best, index.positions.length);
  assert.equal(played, index.positions.length);
});
