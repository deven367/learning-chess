#!/usr/bin/env bash
# Download the official Stockfish Linux x86-64 release binary into bin/stockfish.
# Idempotent: skips the download when bin/stockfish already runs. Prints the version.
#   STOCKFISH_TAG=sf_17.1 bash scripts/get_stockfish.sh   # pin a release (default: latest)
#   FORCE=1 bash scripts/get_stockfish.sh                 # re-download
# Asset choice: an explicit AVX2 build (sf_17.x: stockfish-ubuntu-x86-64-avx2.tar) if the release
# has one, else the x86-64 "universal" build (sf_19+), which dispatches to AVX2/AVX-512 at runtime.
set -euo pipefail
cd "$(dirname "$0")/.."
BIN=bin/stockfish
TAG="${STOCKFISH_TAG:-latest}"

version() { "$BIN" quit </dev/null | head -1; }

if [[ -x "$BIN" && -z "${FORCE:-}" ]] && version >/dev/null 2>&1; then
  echo "already installed: $BIN"; version; exit 0
fi

api=https://api.github.com/repos/official-stockfish/Stockfish/releases
[[ "$TAG" == latest ]] && url="$api/latest" || url="$api/tags/$TAG"
json=$(curl -fsSL -A 'chess-learning-setup/1.0' "$url")
asset=$(python3 -c '
import json, re, sys
names = {a["name"]: a["browser_download_url"] for a in json.load(sys.stdin)["assets"]}
for pat in (r"(ubuntu|linux)-x86-64-avx2\.tar", r"linux-x86-64-universal\.tar"):
    hit = [u for n, u in names.items() if re.search(pat, n)]
    if hit: print(hit[0]); break
else: sys.exit("no x86-64 avx2/universal Linux asset in release")
' <<<"$json")

tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
echo "downloading $asset"
curl -fsSL -o "$tmp/sf.tar" "$asset"
tar -xf "$tmp/sf.tar" -C "$tmp"
exe=$(find "$tmp" -type f -name 'stockfish-*' ! -name '*.*' | head -1)
[[ -n "$exe" ]] || { echo "binary not found in archive" >&2; exit 1; }
mkdir -p bin
install -m 755 "$exe" "$BIN"
version
