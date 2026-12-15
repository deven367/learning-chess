"""Stockfish game review, weakness statistics and critical-position extraction for Chess.com and Lichess archives."""

from pathlib import Path


def asset_path(*parts: str) -> Path:
    """Resolve a repo asset in a checkout, falling back to the wheel-bundled copy."""
    pkg = Path(__file__).resolve().parent
    checkout = pkg.parent.joinpath(*parts)
    if checkout.exists():
        return checkout
    bundled = pkg.joinpath("_bundled", *parts)
    if bundled.exists():
        return bundled
    return checkout
