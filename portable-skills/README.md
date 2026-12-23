# Portable OpenCode skills

The original independently verified `max-visible-browser-use` skill is saved
here verbatim for reuse in ordinary OpenCode TUI sessions. Restore it using
`scripts/restore-opencode-skills.sh`; it will not overwrite an existing,
different skill. No provider credentials, personal session history, or
machine-specific tokens are backed up.

Max-delegated tasks use the separate guarded `max-browser-use` skill plus
`max-live-task-reporting` in `.opencode/skills/`. Its foreground-input lease
must not be bypassed using raw Peekaboo or shell commands. Manual TUI skills
remain independent of Max's Stop button.

The local Ergo-V3 operator speech service can be restored with
`scripts/setup-ergo-tts.sh --install-service` on Apple Silicon. That script
uses the existing model cache when present, downloads only the required
GGUF files otherwise, and starts the loopback-only API as a user launch
agent. No public TTS endpoint or credentials are created.
