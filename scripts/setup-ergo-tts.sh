#!/bin/bash
# Restore the actual Ergo-V3 MLX TTS service with only its required cached weights.
set -euo pipefail
repo="${ERGO_REPO_DIR:-$HOME/workstation/ergo}"
if [[ ! -d "$repo/.git" ]]; then
 mkdir -p "$(dirname "$repo")"
 git clone https://github.com/emilalvaroserrano-collab/ergo.git "$repo"
fi
cd "$repo"
git submodule update --init third_party/fusealign-multilingual
uv sync --locked --package zonos3-mlx
cache="${HF_HOME:-$HOME/.cache/huggingface}/hub/models--Zyphra--ZONOS3-Mini/snapshots"
model="$(find "$cache" -name backbone-ptq.gguf 2>/dev/null | head -1 || true)"
if [[ -z "$model" || ! -s "$model" || ! -s "$(dirname "$model")/zac-keep2.gguf" || ! -s "$(dirname "$model")/spk-encoder.gguf" ]]; then
 hf download Zyphra/ZONOS3-Mini gguf/backbone-ptq.gguf gguf/zac-keep2.gguf gguf/spk-encoder.gguf
 model="$(find "$cache" -name backbone-ptq.gguf | head -1)"
fi
models="$(dirname "$model")"
exec "$repo/.venv/bin/python" -m zonos3_mlx "$model" --zac "$models/zac-keep2.gguf" --spk-encoder "$models/spk-encoder.gguf" --host 127.0.0.1 --port 7453 --batch 2 --tts-default-voices-dir "$repo/assets/default_voices"
