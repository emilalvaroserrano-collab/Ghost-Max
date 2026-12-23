#!/bin/zsh
# Install the upgraded Ghost files into ~/.ghostpointer/agent without changing Mac sleep or security settings.
set -eu
SRC="${0:A:h}"
DEST="$HOME/.ghostpointer/agent"
BACKUP="$HOME/.ghostpointer/agent.bak-$(date +%Y%m%d-%H%M%S)"

[[ -d "$DEST" ]] || { echo "No install at $DEST"; exit 1; }

echo "Backing up $DEST -> $BACKUP"
cp -R "$DEST" "$BACKUP"

echo "Copying upgraded files"
# Every module server.py imports must be listed here.
cp "$SRC"/{server.py,model_integrations.py,skill_imports.py,app_connectors.py,connector_auth_flow.py,connector_extensions.json,visible_terminal.py,plugin_routing.py,operator_reports.py,scheduled_tasks.py,project_registry.py,project_tools.py,project_images.py,project_ide.py,git_workspace.py,max_artifacts.py,max_personalization.py,mcp_ghost.py,gemini_live.py,action_center.py,control_hold.py,peekaboo_bridge.py,guarded_peekaboo_mcp.py,configure_peekaboo.py,routines.py,safety.py,desktop_lock.py,live_tasks.py,memory.py,clipboard_center.py,ghost-remote.sh,test_upgrades.py,test_safety.py,e2e_safety.py,CLAUDE.md} "$DEST"/
mkdir -p "$DEST/web" "$DEST/.opencode/agents"
cp "$SRC"/web/* "$DEST/web/"
cp "$SRC/.opencode/agents/ghost-operator.md" "$SRC/.opencode/agents/max-computer-worker.md" "$SRC/.opencode/agents/max-ghost-worker.md" "$DEST/.opencode/agents/"
for name in max-browser-use max-live-task-reporting; do
 mkdir -p "$DEST/.opencode/skills/$name"
 cp "$SRC/.opencode/skills/$name/SKILL.md" "$DEST/.opencode/skills/$name/"
done
(cd "$DEST" && python3 -c 'import plugin_routing; plugin_routing.ensure_operator_agent(".")')
chmod +x "$DEST/ghost-remote.sh"

echo "Configuring Ghost Max operator; preserving optional Peekaboo disabled"
python3 "$DEST/configure_peekaboo.py"
echo "Mac sleep and screen-lock settings were left unchanged."

echo
echo "Done. Backup: $BACKUP"
echo "Restart OpenCode (~/.opencode/bin/opencode service restart) and Ghost so the new MCP server loads."
echo "The emergency stop needs the new ghostd too: run ghostd/install.sh (it rebuilds nothing; build first with"
echo "  cd ghostd && swiftc -O -swift-version 5 -o ghostd main.swift)"
