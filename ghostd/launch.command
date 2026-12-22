#!/bin/zsh
# Ghost Pointer agent launcher.
# Must be started by Terminal so ghostd inherits Terminal's Accessibility
# and Screen Recording grants. Restarts ghostd if it crashes; a clean exit
# (the "quit" command) ends the loop.
cd "$HOME/.ghostpointer" || exit 1
printf '\e]1;ghostd\a'
(
  sleep 0.8
  osascript -e 'tell application "Terminal" to set miniaturized of (windows whose name contains "ghostd") to true' >/dev/null 2>&1
) &
crashes=0
while true; do
  started=$SECONDS
  "$HOME/.ghostpointer/bin/ghostd" >/dev/null 2>&1
  code=$?
  [[ $code -eq 0 ]] && exit 0
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] ghostd exited with $code; restarting" >> "$HOME/.ghostpointer/ghostd.log"
  (( SECONDS - started < 10 )) && (( crashes++ )) || crashes=0
  if (( crashes >= 5 )); then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] ghostd keeps crashing; giving up" >> "$HOME/.ghostpointer/ghostd.log"
    exit 1
  fi
  sleep 1
done
