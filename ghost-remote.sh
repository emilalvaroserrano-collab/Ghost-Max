#!/bin/zsh
# Expose Ghost through ngrok.
# Default: NO login. Anyone with the URL can control this Mac.
# To require Google sign-in again: GHOST_NGROK_POLICY=/path/to/policy.yml ./ghost-remote.sh
set -eu
cd "${0:A:h}"

POLICY="${GHOST_NGROK_POLICY:-}"
PORT="${GHOST_AGENT_PORT:-8765}"
LOG="$(mktemp -t ghost-ngrok)"

POLICY_ARGS=()
if [[ -n "$POLICY" ]]; then
  [[ -f "$POLICY" ]] || { echo "Missing traffic policy: $POLICY"; exit 1; }
  POLICY_ARGS=(--traffic-policy-file "$POLICY")
  AUTH_NOTE="login required by $POLICY"
else
  AUTH_NOTE="NO LOGIN: anyone with this URL controls this Mac"
fi

# Stop an earlier copy (its tunnel holds the ngrok domain, its server holds the port).
# Any ngrok of this user may hold the reserved domain (also ones started by hand on another port).
if pkill -x ngrok 2>/dev/null; then echo "Stopped previous ngrok tunnel(s)"; fi
OLD=$(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null || true)
if [[ -n "$OLD" ]]; then kill $=OLD 2>/dev/null && echo "Stopped previous Ghost server ($OLD)" || true; fi
sleep 2

# Keep display and system awake while this script runs (exits with it).
caffeinate -dimsu -w $$ &

NGROK_PID=""
trap '[[ -n "$NGROK_PID" ]] && kill $NGROK_PID 2>/dev/null || true' EXIT INT TERM

# ngrok needs a few seconds to release the domain after the old tunnel stops (ERR_NGROK_334): retry.
URL=""
for attempt in {1..8}; do
  : > "$LOG"
  ngrok http "$PORT" "${POLICY_ARGS[@]}" --log "$LOG" --log-format json >/dev/null 2>&1 &
  NGROK_PID=$!
  for _ in {1..40}; do
    URL=$(grep -oE '"url":"https://[^"]+"' "$LOG" | head -1 | cut -d'"' -f4 || true)
    [[ -n "$URL" ]] && break
    kill -0 $NGROK_PID 2>/dev/null || break
    sleep 0.5
  done
  [[ -n "$URL" ]] && break
  kill $NGROK_PID 2>/dev/null || true
  if grep -q "ERR_NGROK_334" "$LOG"; then
    echo "Tunnel address still in use, waiting for it to free up ($attempt/8)..."
    sleep 5
    continue
  fi
  echo "ngrok failed:"; grep -oE '"(err|msg)":"[^"]{0,300}' "$LOG" | tail -5; exit 1
done
[[ -n "$URL" ]] || { echo "Tunnel address is still held by another ngrok session (another Mac or terminal?). Stop it, then rerun."; exit 1; }

echo "\n  Remote URL: $URL  ($AUTH_NOTE)\n"

PY=python3
[[ -x .live-env/bin/python ]] && PY=.live-env/bin/python
GHOST_PUBLIC_HOST="${URL#https://}" GHOST_AGENT_PORT="$PORT" "$PY" server.py
