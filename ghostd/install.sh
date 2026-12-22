#!/bin/zsh
# Install the patched ghostd (badge text fix) and the auto-restart launcher, then start it.
set -eu
SRC="${0:A:h}"
GP="$HOME/.ghostpointer"
STAMP=$(date +%Y%m%d-%H%M%S)

cp "$GP/bin/ghostd" "$GP/bin/ghostd.bak-$STAMP"
cp "$GP/launch.command" "$GP/launch.command.bak-$STAMP"
cp "$GP/src/main.swift" "$GP/src/main.swift.bak-$STAMP"

pkill -x ghostd 2>/dev/null && echo "Stopped running ghostd" || true
sleep 1

# Replace (not overwrite in place) so macOS doesn't reuse a stale code signature.
rm -f "$GP/bin/ghostd"
cp "$SRC/ghostd" "$GP/bin/ghostd"
cp "$SRC/launch.command" "$GP/launch.command"
cp "$SRC/main.swift" "$GP/src/main.swift"
chmod +x "$GP/bin/ghostd" "$GP/launch.command"

open -a Terminal "$GP/launch.command"
sleep 3
tail -2 "$GP/ghostd.log"
echo "Backups saved with suffix .bak-$STAMP"
