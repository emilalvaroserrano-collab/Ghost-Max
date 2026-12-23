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
args=("$repo/.venv/bin/python" -m zonos3_mlx "$model" --zac "$models/zac-keep2.gguf" --spk-encoder "$models/spk-encoder.gguf" --host 127.0.0.1 --port 7453 --batch 2 --tts-default-voices-dir "$repo/assets/default_voices")
if [[ "${1:-}" != "--install-service" ]]; then exec "${args[@]}"; fi
# Only install the Max-owned launch agent; never kill a pre-existing server.
label=com.maxos.ergo-tts
plist="$HOME/Library/LaunchAgents/$label.plist"
if [[ -e "$plist" ]]; then echo "Ergo service definition already exists; keeping it."; exit 0; fi
if /usr/sbin/lsof -nP -iTCP:7453 -sTCP:LISTEN >/dev/null 2>&1; then echo "Port 7453 is already in use. Stop only your own existing Ergo server before installing the service." >&2; exit 1; fi
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.ghostpointer/ergo"
python3 - "$plist" "$repo" "${args[@]}" <<'PLIST'
import pathlib,plistlib,sys
p=pathlib.Path(sys.argv[1]);logs=pathlib.Path.home()/".ghostpointer/ergo"
cfg={"Label":"com.maxos.ergo-tts","ProgramArguments":sys.argv[3:],"WorkingDirectory":sys.argv[2],"RunAtLoad":True,"KeepAlive":{"SuccessfulExit":False},"ThrottleInterval":10,"StandardOutPath":str(logs/"stdout.log"),"StandardErrorPath":str(logs/"stderr.log")}
with p.open("xb") as f:plistlib.dump(cfg,f)
p.chmod(0o600)
PLIST
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Ergo launch agent installed. API: http://127.0.0.1:7453"
