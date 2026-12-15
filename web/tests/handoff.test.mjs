import { test } from "node:test";
import assert from "node:assert/strict";
import { buildStudyPgn, chesscomAnalysisUrl, lichessAnalysisUrl, parseGameUrl, ratingLabel, siteLabel } from "../static/study.js";

const white = "4k3/7p/8/8/8/8/4P3/4K3 w - - 0 18";
const black = "4k3/7p/8/8/8/8/4P3/4K3 b - - 0 18";
const movetext = (pgn) => pgn.split("\n\n")[1];

test("rating labels qualify known classes and stay neutral for other bundles", () => {
  for (const timeClass of ["blitz", "rapid", "bullet", "classical", "daily"]) {
    assert.equal(ratingLabel(timeClass), `current ${timeClass} rating`);
    assert.equal(ratingLabel(timeClass, "daily closing"), `daily closing ${timeClass} rating`);
  }
  for (const timeClass of ["all", "mixed", ["rapid", "blitz"], "unknown", null, undefined]) {
    assert.equal(ratingLabel(timeClass), "current rating");
    assert.equal(ratingLabel(timeClass, "daily closing"), "daily closing rating");
  }
});

test("original-game labels use the actual HTTP(S) hostname", () => {
  assert.equal(siteLabel("https://lichess.org/abc123#18"), "Lichess");
  assert.equal(siteLabel("https://www.chess.com/game/live/123"), "Chess.com");
  assert.equal(siteLabel("https://chess.com/game/live/123"), "Chess.com");
  for (const url of ["https://lichess.org.example.net/", "https://example.net/chess.com", "https://lichess.org@example.net/", ""]) {
    assert.equal(siteLabel(url), "Original game");
  }
  for (const url of [null, "", "  ", "not-a-url", "javascript:alert(1)", "data:text/html,foo"]) {
    assert.equal(parseGameUrl(url), null);
  }
  assert.equal(parseGameUrl("https://example.net/game#42").href, "https://example.net/game#42");
});

test("analysis URLs carry the exact FEN and a valid Lichess orientation", () => {
  assert.equal(lichessAnalysisUrl(white, "white"), "https://lichess.org/analysis/4k3/7p/8/8/8/8/4P3/4K3_w_-_-_0_18?color=white");
  assert.equal(lichessAnalysisUrl(white, "black"), "https://lichess.org/analysis/4k3/7p/8/8/8/8/4P3/4K3_w_-_-_0_18?color=black");
  assert.equal(lichessAnalysisUrl(black, "invalid"), "https://lichess.org/analysis/4k3/7p/8/8/8/8/4P3/4K3_b_-_-_0_18?color=black");
  assert.equal(chesscomAnalysisUrl(black), "https://www.chess.com/analysis?fen=4k3%2F7p%2F8%2F8%2F8%2F8%2F4P3%2F4K3%20b%20-%20-%200%2018");
});

test("White study PGN includes a sanitized hint, engine mainline and annotated alternative", () => {
  const pgn = buildStudyPgn({
    fen: white, pv_san: ["e4", "h5"], played_san: "e3", classification: "mistake", win_prob_loss: 10.8,
    hints: { answer: { idea: "Advance {with tempo}\nnow." } }, eval_before: "+0.50",
  });
  assert.ok(pgn.includes(`[Result "*"]\n[SetUp "1"]\n[FEN "${white}"]\n\n`));
  assert.equal(movetext(pgn), "{Study this line: Advance (with tempo) now.} 18. e4 (18. e3? {played in game, -11 points of win chance}) 18... h5 *\n");
});

test("Black study PGN starts with an ellipsis and increments the number for White's reply", () => {
  const pgn = buildStudyPgn({ fen: black, color: "black", pv_san: ["h5", "e4"], played_san: "h6", eval_before: "-0.20" });
  assert.ok(pgn.includes(`[FEN "${black}"]`));
  assert.equal(movetext(pgn), "{Stockfish evaluation for Black: -0.20} 18... h5 (18... h6 {played in game}) 19. e4 *\n");
  assert.equal(movetext(buildStudyPgn({ fen: white, color: "white", eval_before: "+1.10" })),
    "{Stockfish evaluation for White: +1.10} *\n");
  assert.equal(movetext(buildStudyPgn({ fen: white, pv_san: ["e4", "h5"] })), "{Study this position.} 18. e4 h5 *\n");
});

test("study PGN works with only a best move, only a game move, or just a position", () => {
  assert.equal(movetext(buildStudyPgn({ fen: black, pv_san: [], best_san: "h5" })),
    "{Study this position.} 18... h5 *\n");
  assert.equal(movetext(buildStudyPgn({ fen: black, played_san: "h6" })),
    "{Study this position.} 18... h6 {played in game} *\n");
  assert.equal(movetext(buildStudyPgn({ fen: white })), "{Study this position.} *\n");
});

test("a played move that matches Stockfish's first move receives a comment without a duplicate variation", () => {
  assert.equal(movetext(buildStudyPgn({ fen: white, pv_san: ["e4", "h5"], played_san: "e4" })),
    "{Study this position.} 18. e4 {played in game} 18... h5 *\n");
});
