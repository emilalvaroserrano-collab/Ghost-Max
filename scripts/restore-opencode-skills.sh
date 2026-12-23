#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
dest="${OPENCODE_SKILLS_DIR:-$HOME/.config/opencode/skills}"
for name in max-visible-browser-use max-live-task-reporting; do
 src="$root/portable-skills/$name/SKILL.md"
 [[ -f "$src" ]] || src="$root/.opencode/skills/$name/SKILL.md"
 target="$dest/$name/SKILL.md"
 mkdir -p "$dest/$name"
 if [[ -L "$target" || -L "$dest/$name" ]]; then echo "Unsafe skill path: $name" >&2; exit 1; fi
 if [[ -e "$target" ]]; then
  if ! cmp -s "$src" "$target"; then echo "Existing $name differs; preserving it."; fi
 else cp "$src" "$target"; fi
done
echo "OpenCode skills restored; reopen or reload OpenCode when its sessions are idle."
