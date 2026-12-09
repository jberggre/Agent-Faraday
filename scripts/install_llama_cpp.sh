#!/usr/bin/env bash
set -euo pipefail

# Install a prebuilt llama.cpp (Ubuntu CUDA 12.8 x64 + cudart) and
# llama-swap side-by-side under ~/.local/opt without requiring nvcc.
# Unpinned by default: with LLAMA_TAG and SWAP_TAG unset it installs the latest releases.
# Set LLAMA_TAG=b13056 (the build measured in config/model_catalog.yaml) to reproduce it.

LLAMA_TAG="${LLAMA_TAG:-}"
CUDA_FLAVOR="${CUDA_FLAVOR:-12.8}"
SWAP_TAG="${SWAP_TAG:-}"
OPT_ROOT="${FARADAY_OPT_ROOT:-$HOME/.local/opt}"
BIN_DIR="${FARADAY_BIN_DIR:-$HOME/.local/bin}"

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "error: required command '$1' not found" >&2
    exit 1
  fi
}

require_cmd curl
require_cmd python3
require_cmd tar

mkdir -p "$OPT_ROOT/llama.cpp" "$OPT_ROOT/llama-swap" "$BIN_DIR"

resolve_llama_release() {
  python3 - "$LLAMA_TAG" "$CUDA_FLAVOR" <<'PY'
import json
import re
import sys
import urllib.request

wanted_tag = sys.argv[1].strip()
cuda_flavor = sys.argv[2].strip()

url = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15"
req = urllib.request.Request(url, headers={"User-Agent": "faraday-install"})
with urllib.request.urlopen(req, timeout=20) as resp:
    releases = json.loads(resp.read().decode("utf-8"))

for rel in releases:
    tag = str(rel.get("tag_name") or "")
    if wanted_tag:
        if tag != wanted_tag:
            continue
    elif not re.fullmatch(r"b\d+", tag):
        continue
    assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
    main_name = f"llama-{tag}-bin-ubuntu-cuda-{cuda_flavor}-x64.tar.gz"
    cudart_name = f"cudart-llama-{tag}-bin-ubuntu-cuda-{cuda_flavor}-x64.tar.gz"
    if main_name in assets and cudart_name in assets:
        print(tag)
        print(assets[main_name])
        print(assets[cudart_name])
        sys.exit(0)

raise SystemExit(
    f"error: no matching bNNNNN llama.cpp release found for cuda={cuda_flavor} tag={wanted_tag or 'latest'}"
)
PY
}

resolve_swap_release() {
  python3 - "$SWAP_TAG" <<'PY'
import json
import sys
import urllib.request

wanted_tag = sys.argv[1].strip()
url = "https://api.github.com/repos/mostlygeek/llama-swap/releases?per_page=10"
req = urllib.request.Request(url, headers={"User-Agent": "faraday-install"})
with urllib.request.urlopen(req, timeout=20) as resp:
    releases = json.loads(resp.read().decode("utf-8"))

for rel in releases:
    tag = str(rel.get("tag_name") or "")
    if wanted_tag and tag != wanted_tag:
        continue
    for asset in rel.get("assets", []):
        name = str(asset.get("name") or "")
        if name.endswith("_linux_amd64.tar.gz"):
            print(tag)
            print(asset["browser_download_url"])
            sys.exit(0)

raise SystemExit(f"error: no matching llama-swap linux_amd64 release found for tag={wanted_tag or 'latest'}")
PY
}

mapfile -t LLAMA_INFO < <(resolve_llama_release)
RESOLVED_LLAMA_TAG="${LLAMA_INFO[0]}"
LLAMA_URL="${LLAMA_INFO[1]}"
CUDART_URL="${LLAMA_INFO[2]}"

LLAMA_DEST="$OPT_ROOT/llama.cpp/$RESOLVED_LLAMA_TAG"
if [[ -z "$(find "$LLAMA_DEST" -maxdepth 4 -type f -name llama-server 2>/dev/null | head -n1)" ]]; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "$TMP_DIR"' EXIT
  echo "Downloading llama.cpp $RESOLVED_LLAMA_TAG (CUDA $CUDA_FLAVOR)..."
  curl -fL --retry 3 -o "$TMP_DIR/llama.tar.gz" "$LLAMA_URL"
  curl -fL --retry 3 -o "$TMP_DIR/cudart.tar.gz" "$CUDART_URL"
  mkdir -p "$LLAMA_DEST"
  tar -xzf "$TMP_DIR/llama.tar.gz" -C "$LLAMA_DEST"
  tar -xzf "$TMP_DIR/cudart.tar.gz" -C "$LLAMA_DEST"
  rm -rf "$TMP_DIR"
  trap - EXIT
else
  echo "llama.cpp $RESOLVED_LLAMA_TAG already unpacked at $LLAMA_DEST"
fi

# Handle either flat tarball or build/bin layout
if [[ -x "$LLAMA_DEST/llama-server" ]]; then
  LLAMA_BIN_DIR="$LLAMA_DEST"
elif [[ -x "$LLAMA_DEST/build/bin/llama-server" ]]; then
  LLAMA_BIN_DIR="$LLAMA_DEST/build/bin"
else
  LLAMA_BIN_DIR="$(dirname "$(find "$LLAMA_DEST" -maxdepth 4 -type f -name llama-server | head -n1)")"
fi

if [[ -z "$LLAMA_BIN_DIR" ]] || [[ ! -x "$LLAMA_BIN_DIR/llama-server" ]]; then
  echo "error: llama-server binary not found under $LLAMA_DEST" >&2
  exit 1
fi

# cudart tarball unpacks into a sibling directory (e.g. cudart-llama-bNNNNN-...)
# Link its shared libraries into LLAMA_BIN_DIR so $ORIGIN RPATH resolves them.
while IFS= read -r -d '' sofile; do
  target="$LLAMA_BIN_DIR/$(basename "$sofile")"
  if [[ "$sofile" != "$target" ]] && [[ ! -e "$target" ]]; then
    ln -sfn "$sofile" "$target"
  fi
done < <(find "$LLAMA_DEST" -maxdepth 4 -name '*.so*' \( -type f -o -type l \) -print0)

ln -sfn "$LLAMA_BIN_DIR" "$OPT_ROOT/llama.cpp/current"
for tool in llama-server llama-bench llama-cli llama-gguf; do
  if [[ -x "$OPT_ROOT/llama.cpp/current/$tool" ]]; then
    ln -sfn "$OPT_ROOT/llama.cpp/current/$tool" "$BIN_DIR/$tool"
  fi
done

mapfile -t SWAP_INFO < <(resolve_swap_release)
RESOLVED_SWAP_TAG="${SWAP_INFO[0]}"
SWAP_URL="${SWAP_INFO[1]}"
SWAP_DEST="$OPT_ROOT/llama-swap/$RESOLVED_SWAP_TAG"
if [[ ! -x "$SWAP_DEST/llama-swap" ]]; then
  TMP_SWAP="$(mktemp -d)"
  trap 'rm -rf "$TMP_SWAP"' EXIT
  echo "Downloading llama-swap $RESOLVED_SWAP_TAG..."
  curl -fL --retry 3 -o "$TMP_SWAP/llama-swap.tar.gz" "$SWAP_URL"
  mkdir -p "$SWAP_DEST"
  tar -xzf "$TMP_SWAP/llama-swap.tar.gz" -C "$SWAP_DEST"
  rm -rf "$TMP_SWAP"
  trap - EXIT
else
  echo "llama-swap $RESOLVED_SWAP_TAG already unpacked at $SWAP_DEST"
fi

SWAP_BIN="$(find "$SWAP_DEST" -maxdepth 3 -type f -name llama-swap | head -n1)"
if [[ -z "$SWAP_BIN" ]] || [[ ! -x "$SWAP_BIN" ]]; then
  echo "error: llama-swap binary not found under $SWAP_DEST" >&2
  exit 1
fi
ln -sfn "$(dirname "$SWAP_BIN")" "$OPT_ROOT/llama-swap/current"
ln -sfn "$OPT_ROOT/llama-swap/current/llama-swap" "$BIN_DIR/llama-swap"

echo "Installed llama.cpp=$RESOLVED_LLAMA_TAG (cuda=$CUDA_FLAVOR) and llama-swap=$RESOLVED_SWAP_TAG"
"$BIN_DIR/llama-server" --version
"$BIN_DIR/llama-bench" --version
"$BIN_DIR/llama-bench" --list-devices
"$BIN_DIR/llama-swap" --version || true
