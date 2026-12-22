#!/bin/zsh
# MAX OS recovery helper.
#   ./recover.sh status    # services, ports, models, recent errors
#   ./recover.sh restart   # restart Ollama + gateway LaunchAgents
#   ./recover.sh stop      # stop both (frees GPU memory)
#   ./recover.sh unload    # unload models from memory, keep services up
#   ./recover.sh logs      # tail logs
#   ./recover.sh uninstall # remove LaunchAgents (keeps ~/.maxos data and model weights)
set -u
MAX_HOME="${MAXOS_HOME:-$HOME/.maxos}"
U=$(id -u)
case "${1:-status}" in
  status)
    for s in com.maxos.ollama com.maxos.gateway; do
      launchctl print "gui/$U/$s" >/dev/null 2>&1 && echo "$s: loaded ($(launchctl print gui/$U/$s | awk '/state =/{print $3; exit}'))" || echo "$s: not loaded"
    done
    curl -fs http://127.0.0.1:11434/api/ps && echo || echo "ollama: not responding"
    curl -fs http://127.0.0.1:8080/health && echo || echo "gateway: not responding"
    tail -5 "$MAX_HOME/logs/gateway.err" 2>/dev/null ;;
  restart)
    launchctl kickstart -k "gui/$U/com.maxos.ollama"; sleep 3
    launchctl kickstart -k "gui/$U/com.maxos.gateway"; sleep 5
    curl -fs http://127.0.0.1:8080/health && echo ;;
  stop)
    launchctl bootout "gui/$U/com.maxos.gateway" 2>/dev/null
    launchctl bootout "gui/$U/com.maxos.ollama" 2>/dev/null
    echo stopped ;;
  unload)
    for m in $(curl -fs http://127.0.0.1:11434/api/ps | python3 -c 'import json,sys;print(" ".join(x["name"] for x in json.load(sys.stdin)["models"]))'); do
      curl -fs http://127.0.0.1:11434/api/generate -d "{\"model\":\"$m\",\"keep_alive\":0}" >/dev/null && echo "unloaded $m"
    done ;;
  logs) tail -n 40 -f "$MAX_HOME/logs/gateway.err" "$MAX_HOME/logs/ollama.err" ;;
  uninstall)
    for s in com.maxos.gateway com.maxos.ollama; do
      launchctl bootout "gui/$U/$s" 2>/dev/null; rm -f "$HOME/Library/LaunchAgents/$s.plist"
    done
    echo "LaunchAgents removed. Data kept in $MAX_HOME; models in ~/.ollama (remove with: ollama rm <tag>)." ;;
  *) echo "usage: $0 status|restart|stop|unload|logs|uninstall"; exit 2 ;;
esac
