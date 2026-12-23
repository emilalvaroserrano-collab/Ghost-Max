# Max OS macOS companion · v1.0

This Apple Silicon (arm64) DMG installs the Max OS native workspace companion for macOS 13 or later. The SwiftUI app provides a single window for the existing Ghost-Max web workspace and a unified permission panel. The responsive desktop UI, mobile PWA install prompt and conversation history live in the Ghost-Max backend's `web/` directory.

## Requirements

- An existing Ghost-Max installation serving the workspace at `http://127.0.0.1:8765/operator.html` with its Python runtime, provider settings and OpenCode configured.
- Peekaboo installed at `/opt/homebrew/bin/peekaboo` for the native bridge.
- The user must approve the relevant macOS Accessibility, Screen Recording, Microphone, Automation and event permissions. App-level Full Access does not replace macOS system permission grants.

Drag Max OS into Applications and open it. The installer is locally/ad-hoc signed, not Apple Developer ID signed or notarized. It contains the native app only; it does not install or bundle the Ghost-Max server, Peekaboo, OpenCode, model weights or account credentials. Do not expose the local control API directly to the internet.

The native Peekaboo bridge is included; the complete OpenCode-to-Peekaboo worker handoff remains integration work and is not represented as fully tested in this release.

## Build

On Apple Silicon macOS with the Xcode Command Line Tools, run `macapp/build.sh` from the repository. The resulting `macapp/dist/Max-OS-macOS-arm64.dmg` uses the checked-in Max icon.
