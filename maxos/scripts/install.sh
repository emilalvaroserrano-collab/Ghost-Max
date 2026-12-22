#!/bin/zsh
# MAX OS installer. Idempotent; run stages individually or `all`.
#   ./install.sh all          # everything below, in order
#   ./install.sh inspect      # Phase 1: hardware/software baseline
#   ./install.sh deps         # Python venv (MLX, mlx-vlm, FastAPI, Playwright...)
#   ./install.sh ollama       # Ollama LaunchAgent tuned for Metal / 64K context / q8 KV cache
#   ./install.sh model [tag]  # pull the primary model (default qwen3-vl:30b-a3b-instruct) and smoke-test it
#   ./install.sh gateway      # install app + LaunchAgent for the gateway on 127.0.0.1:8080
#   ./install.sh opencode     # register max-computer-use-1 in OpenCode (Ghost project)
#   ./install.sh mlx [repo]   # optional: download MLX weights for benchmarking (18 GB for the 30B)
set -eu
SRC="${0:A:h:h}"
MAX_HOME="${MAXOS_HOME:-$HOME/.maxos}"
APP="$MAX_HOME/app"
VENV="$MAX_HOME/venv"
LA="$HOME/Library/LaunchAgents"
PRIMARY_TAG="${2:-qwen3-vl:30b-a3b-instruct}"
OLLAMA_BIN="$(command -v ollama || echo /opt/homebrew/bin/ollama)"
UID_NUM=$(id -u)

say() { print -P "%F{cyan}==>%f $*"; }
warn() { print -P "%F{yellow}WARN%f $*"; }
ok() { print -P "%F{green}PASS%f $*"; }
bad() { print -P "%F{red}FAIL%f $*"; }

mkdir -p "$MAX_HOME/logs" "$MAX_HOME/reports" "$LA"

# Load a LaunchAgent; if launchd won't run it (e.g. from an SSH session), start the command directly.
# usage: start_agent <label> <port-check-url> <fallback command...>
start_agent() {
  local label="$1" url="$2"; shift 2
  local plist="$LA/$label.plist" out
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
  out=$(launchctl bootstrap "gui/$UID_NUM" "$plist" 2>&1) || warn "launchctl bootstrap: $out"
  launchctl kickstart "gui/$UID_NUM/$label" 2>/dev/null || true
  for i in {1..30}; do curl -fs "$url" >/dev/null 2>&1 && { ok "$label running under launchd"; return 0; }; sleep 1; done
  warn "$label did not start under launchd:"
  launchctl print "gui/$UID_NUM/$label" 2>&1 | grep -E "state|last exit|reason|spawn|error" | head -8 || true
  tail -15 "$MAX_HOME/logs/${label#com.maxos.}.err" 2>/dev/null || true
  warn "starting it directly in the background instead (survives logout of SSH, not a reboot)"
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
  nohup "$@" >> "$MAX_HOME/logs/${label#com.maxos.}.log" 2>> "$MAX_HOME/logs/${label#com.maxos.}.err" < /dev/null &!
  for i in {1..60}; do curl -fs "$url" >/dev/null 2>&1 && { ok "$label running (direct). Run './install.sh ${label#com.maxos.}' in Terminal on the Mac later to make it start at login."; return 0; }; sleep 1; done
  bad "$label failed to start"; tail -20 "$MAX_HOME/logs/${label#com.maxos.}.err" 2>/dev/null; return 1
}

copy_app() {
  mkdir -p "$APP"
  rsync -a --delete --exclude '.venv-dev' --exclude '__pycache__' --exclude '.pytest_cache' "$SRC/" "$APP/"
  [[ -f "$MAX_HOME/maxos.env" ]] || cp "$SRC/.env.example" "$MAX_HOME/maxos.env"
  ok "app copied to $APP"
}

inspect() {
  say "Phase 1: environment"
  echo "chip:      $(sysctl -n machdep.cpu.brand_string)  (P-cores $(sysctl -n hw.perflevel0.physicalcpu), E-cores $(sysctl -n hw.perflevel1.physicalcpu))"
  echo "memory:    $(( $(sysctl -n hw.memsize) / 1073741824 )) GB physical; pressure level $(sysctl -n kern.memorystatus_vm_pressure_level) (1=normal)"
  echo "swap:      $(sysctl -n vm.swapusage)"
  system_profiler SPDisplaysDataType 2>/dev/null | grep -E "Chipset|Total Number of Cores|Metal" | sed 's/^ */gpu:       /'
  echo "macOS:     $(sw_vers -productVersion) ($(sw_vers -buildVersion))"
  echo "disk:      $(df -h "$HOME" | awk 'NR==2{print $4" free of "$2}')"
  for b in ollama brew uv python3.12 node peekaboo; do printf "%-10s %s\n" "$b:" "$(command -v $b || echo missing)"; done
  echo "load:      $(sysctl -n vm.loadavg)"
  top -l 1 -n 0 | grep -E "^(CPU usage|PhysMem)" || true
}

deps() {
  say "Phase 2: Python environment at $VENV"
  command -v uv >/dev/null || brew install uv
  [[ -x "$VENV/bin/python" ]] || uv venv --python 3.12 "$VENV"
  uv pip install --python "$VENV/bin/python" -U \
    "mlx>=0.29" "mlx-vlm==0.8.6" mlx-lm huggingface_hub hf_transfer \
    fastapi "uvicorn[standard]" pydantic httpx jsonschema playwright pillow
  if [[ -d "/Applications/Google Chrome.app" ]]; then
    ok "Google Chrome found; Playwright will drive it (no extra browser download)"
  else
    "$VENV/bin/python" -m playwright install chromium
  fi
  "$VENV/bin/python" -c "import mlx.core as mx; print('Metal available:', mx.metal.is_available()); a=mx.ones((2048,2048)); mx.eval(a@a); print('Metal matmul OK on', mx.default_device())"
  "$VENV/bin/python" -c "import mlx_vlm, fastapi, playwright; print('mlx-vlm', mlx_vlm.__version__, '| fastapi', fastapi.__version__)"
  ok "dependencies installed"
}

ollama_setup() {
  say "Ollama service (LaunchAgent com.maxos.ollama)"
  [[ -x "$OLLAMA_BIN" ]] || brew install ollama
  brew services stop ollama >/dev/null 2>&1 || true
  pkill -x ollama 2>/dev/null || true
  mkdir -p "$HOME/.ollama/models"
  sed -e "s#__OLLAMA__#$OLLAMA_BIN#g" -e "s#__HOME__#$HOME#g" -e "s#__MAXHOME__#$MAX_HOME#g" \
    "$SRC/launchd/com.maxos.ollama.plist" > "$LA/com.maxos.ollama.plist"
  start_agent com.maxos.ollama http://127.0.0.1:11434/api/version \
    env OLLAMA_HOST=127.0.0.1:11434 OLLAMA_CONTEXT_LENGTH=65536 OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 \
        OLLAMA_KEEP_ALIVE=30m OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_MODELS="$HOME/.ollama/models" \
        "$OLLAMA_BIN" serve
  curl -fs http://127.0.0.1:11434/api/version && echo
}

model() {
  say "Phase 3: primary model $PRIMARY_TAG"
  "$OLLAMA_BIN" pull "$PRIMARY_TAG"
  "$OLLAMA_BIN" show "$PRIMARY_TAG" | sed -n '1,40p'
  say "Smoke test (text + tool call)"
  curl -s http://127.0.0.1:11434/v1/chat/completions -H 'Content-Type: application/json' -d "{
    \"model\": \"$PRIMARY_TAG\", \"temperature\": 0.1, \"max_tokens\": 200,
    \"messages\": [{\"role\": \"user\", \"content\": \"Open the Notes app.\"}],
    \"tools\": [{\"type\": \"function\", \"function\": {\"name\": \"open_application\", \"description\": \"Open an app\",
      \"parameters\": {\"type\": \"object\", \"properties\": {\"app\": {\"type\": \"string\"}}, \"required\": [\"app\"]}}}]}" \
    | "$VENV/bin/python" -c 'import json,sys; d=json.load(sys.stdin); m=d["choices"][0]["message"]; print("tool_calls:", json.dumps(m.get("tool_calls")), "| content:", (m.get("content") or "")[:200]); print("usage:", d.get("usage"))'
  "$OLLAMA_BIN" ps
}

gateway() {
  say "Phase 9: gateway app + LaunchAgent com.maxos.gateway"
  copy_app
  sed -e "s#__VENV__#$VENV#g" -e "s#__APP__#$APP#g" -e "s#__HOME__#$HOME#g" -e "s#__MAXHOME__#$MAX_HOME#g" \
    "$SRC/launchd/com.maxos.gateway.plist" > "$LA/com.maxos.gateway.plist"
  start_agent com.maxos.gateway http://127.0.0.1:8080/health \
    /bin/zsh -c "cd '$APP' && set -a && . '$MAX_HOME/maxos.env' && set +a && exec '$VENV/bin/python' -m maxos"
  curl -fs http://127.0.0.1:8080/health | "$VENV/bin/python" -m json.tool
}

opencode_setup() {
  say "OpenCode integration"
  "$VENV/bin/python" "$SRC/scripts/opencode_setup.py" "$@"
}

mlx_weights() {
  local repo="${2:-mlx-community/Qwen3-VL-30B-A3B-Instruct-4bit}"
  say "Optional MLX weights: $repo"
  HF_HUB_ENABLE_HF_TRANSFER=1 "$VENV/bin/hf" download "$repo"
}

case "${1:-all}" in
  inspect) inspect ;;
  deps) deps ;;
  ollama) ollama_setup ;;
  model) model ;;
  gateway) gateway ;;
  opencode) shift; opencode_setup "$@" ;;
  mlx) mlx_weights "$@" ;;
  app) copy_app ;;
  all) inspect; copy_app; deps; ollama_setup; model; gateway; opencode_setup ;;
  *) echo "usage: $0 all|inspect|app|deps|ollama|model [tag]|gateway|opencode|mlx [repo]"; exit 2 ;;
esac
