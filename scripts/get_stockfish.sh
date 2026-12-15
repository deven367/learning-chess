#!/usr/bin/env bash
# Download the official Stockfish release binary for Linux or macOS into bin/stockfish.
#   STOCKFISH_TAG=sf_17.1 bash scripts/get_stockfish.sh   # pin a release (default: latest)
#   FORCE=1 bash scripts/get_stockfish.sh                 # re-download
#   bash scripts/get_stockfish.sh --print-asset          # print the selected download URL
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
BIN="${STOCKFISH_BIN:-$repo/bin/stockfish}"
TAG="${STOCKFISH_TAG:-latest}"

print_asset=false
case "$#:${1:-}" in
  0:) ;;
  1:--print-asset) print_asset=true ;;
  *) echo "usage: $0 [--print-asset]" >&2; exit 2 ;;
esac

# Prefer Stockfish 19+ universal builds (runtime CPU dispatch); for pinned older tags (sf_17.1/sf_18),
# fall back to platform-specific AVX2/Apple-Silicon builds.
os="${STOCKFISH_OS:-$(uname -s)}"
arch="${STOCKFISH_ARCH:-$(uname -m)}"
case "$os/$arch" in
  Darwin/arm64)
    patterns=('stockfish-macos-universal\.tar(\.gz)?$'
              'stockfish-macos-m1-apple-silicon\.tar(\.gz)?$'
              'stockfish-macos-.*(arm64|apple-silicon).*\.tar(\.gz)?$') ;;
  Darwin/x86_64)
    patterns=('stockfish-macos-universal\.tar(\.gz)?$'
              'stockfish-macos-x86-64-avx2\.tar(\.gz)?$'
              'stockfish-macos-x86-64\.tar(\.gz)?$') ;;
  Linux/x86_64|Linux/amd64)
    patterns=('stockfish-(ubuntu|linux)-x86-64-avx2\.tar(\.gz)?$'
              'stockfish-linux-x86-64-universal\.tar(\.gz)?$'
              'stockfish-(ubuntu|linux)-x86-64\.tar(\.gz)?$') ;;
  Linux/aarch64|Linux/arm64)
    patterns=('stockfish-linux-arm64-universal\.tar(\.gz)?$'
              'stockfish-(ubuntu|linux)-(arm64|aarch64).*\.tar(\.gz)?$') ;;
  *) echo "unsupported Stockfish platform: $os/$arch" >&2; exit 1 ;;
esac

version() { "$BIN" quit </dev/null | head -1; }

if ! "$print_asset" && [[ -x "$BIN" && -z "${FORCE:-}" ]] && version >/dev/null 2>&1; then
  echo "already installed: bin/stockfish"
  version
  exit 0
fi

python=""
if [[ -n "${PYTHON:-}" ]]; then
  if candidate=$(command -v "$PYTHON" 2>/dev/null) && [[ -f "$candidate" && -x "$candidate" ]]; then
    python="$candidate"
  else
    echo "warning: PYTHON='$PYTHON' is not executable; falling back" >&2
  fi
fi
if [[ -z "$python" ]]; then
  if [[ -x "$repo/.venv/bin/python" ]]; then
    python="$repo/.venv/bin/python"
  elif python3 -c 'import json' >/dev/null 2>&1; then
    python=python3
  else
    echo 'Python 3 is required to read the Stockfish release. Run `uv sync` or set PYTHON to a working Python 3 executable.' >&2
    exit 1
  fi
fi

if [[ -n "${STOCKFISH_RELEASE_JSON:-}" ]]; then
  json=$(cat "$STOCKFISH_RELEASE_JSON")
else
  api=https://api.github.com/repos/official-stockfish/Stockfish/releases
  [[ "$TAG" == latest ]] && url="$api/latest" || url="$api/tags/$TAG"
  curl_args=(-fsSL -A 'unblunder-setup/1.0')
  if [[ -n "${GITHUB_TOKEN:-}" ]]; then
    curl_args+=(-H "Authorization: Bearer $GITHUB_TOKEN")
  fi
  json=$(curl "${curl_args[@]}" "$url")
fi
asset=$("$python" -c '
import json, re, sys

platform, *patterns = sys.argv[1:]
assets = json.load(sys.stdin)["assets"]
for pattern in patterns:
    for asset in assets:
        if re.fullmatch(pattern, asset["name"]):
            print(asset["browser_download_url"])
            sys.exit(0)
sys.exit(f"no Stockfish asset for {platform} in release")
' "$os/$arch" "${patterns[@]}" <<<"$json")

if "$print_asset"; then
  echo "$asset"
  exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
echo "downloading $asset"
curl -fsSL -o "$tmp/sf.tar" "$asset"
tar -xf "$tmp/sf.tar" -C "$tmp"
exe=$(find "$tmp" -type f \( -name stockfish -o -name 'stockfish-*' \) ! -name '*.*' -print | sed -n '1p')
if [[ -z "$exe" ]]; then
  echo "binary not found in archive" >&2
  exit 1
fi
mkdir -p "$(dirname "$BIN")"
install -m 755 "$exe" "$BIN"
if [[ "$os" == Darwin ]]; then
  command -v xattr >/dev/null 2>&1 && xattr -d com.apple.quarantine "$BIN" 2>/dev/null || true
fi
version
