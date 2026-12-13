# chess-learning

Goal: help chess.com user `martin9987` cross 1500 rapid (current ~1280, peak 1414).

Layout (filled in by each slice):
- `scripts/fetch_chesscom_games.py` — stdlib scraper for the chess.com public API (also shipped as the `chesscom-games` Claude skill).
- `chess_learning/` — Stockfish game review, weakness stats, critical-position extraction, report.
- `queen/` — lair setup + batch runner for the `princeton-nlp/queen_pawn-8` model (natural-language explanations of critical positions).

Code moves between machines via git: remote `lair` = `lair:/data/user/demistry/git/chess-learning.git`,
working copy on lair = `/data/user/demistry/chess-learning`.
