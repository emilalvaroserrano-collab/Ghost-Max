#!/bin/zsh
# Install the upgraded Ghost files into ~/.ghostpointer/agent and keep the Mac awake/unlocked.
set -eu
SRC="${0:A:h}"
DEST="$HOME/.ghostpointer/agent"
BACKUP="$HOME/.ghostpointer/agent.bak-$(date +%Y%m%d-%H%M%S)"

[[ -d "$DEST" ]] || { echo "No install at $DEST"; exit 1; }

echo "Backing up $DEST -> $BACKUP"
cp -R "$DEST" "$BACKUP"

echo "Copying upgraded files"
# Every module server.py imports must be listed here.
cp "$SRC"/{server.py,model_integrations.py,skill_imports.py,app_connectors.py,scheduled_tasks.py,project_registry.py,project_tools.py,project_images.py,project_ide.py,git_workspace.py,max_artifacts.py,max_personalization.py,mcp_ghost.py,gemini_live.py,action_center.py,control_hold.py,routines.py,safety.py,desktop_lock.py,live_tasks.py,memory.py,clipboard_center.py,ghost-remote.sh,test_upgrades.py,test_safety.py,e2e_safety.py,CLAUDE.md} "$DEST"/
mkdir -p "$DEST/web" "$DEST/.opencode/agents"
cp "$SRC"/web/* "$DEST/web/"
cp "$SRC/.opencode/agents/ghost-operator.md" "$DEST/.opencode/agents/"
chmod +x "$DEST/ghost-remote.sh"

echo "Disabling screen saver"
defaults -currentHost write com.apple.screensaver idleTime 0

echo "Disabling sleep (asks for your password)"
sudo pmset -a sleep 0 displaysleep 0 disksleep 0

echo "Turning off the lock-screen password after sleep/screen saver (asks for your login password)"
sysadminctl -screenLock off -password - || echo "screenLock change failed; set it in System Settings > Lock Screen"

echo
echo "Done. Backup: $BACKUP"
echo "Restart OpenCode (~/.opencode/bin/opencode service restart) and Ghost so the new MCP server loads."
echo "The emergency stop needs the new ghostd too: run ghostd/install.sh (it rebuilds nothing; build first with"
echo "  cd ghostd && swiftc -O -swift-version 5 -o ghostd main.swift)"
