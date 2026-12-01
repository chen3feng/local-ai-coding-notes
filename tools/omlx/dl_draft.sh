#!/bin/zsh
# Download a DFlash2 draft model into the oMLX models directory.
#
#   DRAFT_REPO=z-lab/Qwen3.8-27B-DFlash2 ./dl_draft.sh
#
set -euo pipefail

DRAFT_REPO=${DRAFT_REPO:-z-lab/Qwen3.8-27B-DFlash2}
MODELS_DIR=${MODELS_DIR:-$HOME/.omlx/models}
PROXY=${PROXY:-socks5h://127.0.0.1:10808}
DEST="$MODELS_DIR/${DRAFT_REPO#*/}"
BASE="https://huggingface.co/$DRAFT_REPO"

mkdir -p "$DEST"
curl -sS --proxy "$PROXY" -o "$DEST/config.json" "$BASE/raw/main/config.json"
curl -sSL --proxy "$PROXY" -o "$DEST/model.safetensors" "$BASE/resolve/main/model.safetensors"
ls -la "$DEST"
