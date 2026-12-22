#!/bin/zsh
set -eu
cd "$HOME/.ghostpointer/agent"
url=http://127.0.0.1:8765
ready() {
  /usr/bin/curl --max-time 2 -fs "$url/api/health" | /usr/bin/grep -q '"agent":"ghost-operator"'
}
if ! ready; then
  nohup .live-env/bin/python server.py </dev/null >/dev/null 2>&1 &!
  for n in {1..40}; do
    ready && break
    sleep 0.5
  done
fi
ready || { echo "Ghost unavailable. Check ~/.ghostpointer/agent/server.log"; exit 1; }
open -a 'Google Chrome' "$url/"
