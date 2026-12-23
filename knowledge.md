# Project knowledge

## What this is
Ghost Operator: a local macOS AI control agent. A browser UI drives the Mac through a
Swift daemon (`ghostd`), an OpenCode chat backend, and a Gemini Live voice bridge.
It runs from `~/.ghostpointer/agent` (install copy) and only binds to `127.0.0.1`.

## Where key code lives
- `server.py` — dependency-free HTTP server on port 8765 (`GHOST_AGENT_PORT`). Serves `web/`,
  proxies OpenCode and ghostd, runs SSE event hub, memory/routines/action APIs.
- `mcp_ghost.py` — MCP stdio server of desktop tools for OpenCode; talks to ghostd over
  `~/.ghostpointer/ghost.sock`.
- `gemini_live.py` — WebSocket bridge between browser PCM audio and Gemini Live; needs
  `google-genai` and `websockets` (see `requirements.txt`).
- `action_center.py` — approval gate and action log for every desktop action.
- `routines.py` — saved replayable desktop routines and scheduler.
- `safety.py` — emergency-stop watchdog (follows ghostd's latch; cancels tasks/routines/MAX).
- `live_tasks.py` — background task queue for voice tasks.
- `memory.py` — long/short-term memory shared across conversations; scrubs secrets.
- `desktop_lock.py` — cross-process mouse/keyboard lock (`~/.ghostpointer/desktop.lock`).
- `clipboard_center.py` — clipboard history (memory only, never written to disk).
- `ghostd/main.swift`, `ghostd/install.sh` — Swift daemon; holds Accessibility and Screen
  Recording grants, must be started from Terminal via `launch.command`.
- `web/` — static UI (`index.html`, `operator.html`, JS modules, CSS).
- `maxos/` — separate local vision-language model gateway on 127.0.0.1:8080 (`maxos/maxos/`
  package, own `README.md`, install via `maxos/scripts/install.sh`).
- Install/deploy scripts: `Ghost.command` (launch server + Chrome), `install-upgrades.sh`
  (copy files into `~/.ghostpointer/agent` with backup), `ghost-remote.sh` (ngrok tunnel).

## Commands
- Install deps into the served env: `python3 -m venv .live-env && .live-env/bin/pip install -r requirements.txt`.
- Run server directly: `.live-env/bin/python server.py` (UI at http://127.0.0.1:8765/).
- Deploy to install dir: `./install-upgrades.sh`; rebuild ghostd:
  `cd ghostd && swiftc -O -swift-version 5 -o ghostd main.swift`, then `ghostd/install.sh`.
- Offline tests (stdlib `unittest`, from repo root):
  - `python3 -m unittest test_safety` (builds/runs ghostd headless; skips if no swiftc or no unix sockets)
  - `python3 -m unittest test_upgrades`
  - `python3 -m unittest test_live` (needs `websockets`, `google-genai`)
  - `python3 -m unittest test_live_concurrency`
- Real-Mac acceptance (needs running ghostd/server; read each file header first):
  `python3 e2e_safety.py [--auto]`, `python3 e2e_live_concurrency.py [--gemini]`.
- MAX OS tests (from `maxos/`): `.venv-dev/bin/python -m pytest -q tests` (offline; fakes stand in).

## Conventions and gotchas
- Keep the backend dependency-free except `gemini_live.py` (`requirements.txt`); stdlib only for the rest.
- Every desktop tool call must pass through `ActionCenter.begin()/end()` (approval + audit log);
  routines run steps through `mcp_ghost.run_tool`, never directly to ghostd.
- Safety is P0: user stop (Escape, mouse/keyboard takeover, focus loss, stop button) latches in
  ghostd and must cancel all workers. Never auto-resume cancelled tasks or retry halted input.
- Keyboard tools must pass `expect_app`; ghostd refuses to type unless the app matches.
- Secrets are scrubbed by `memory.py` before storage; clipboard history stays in memory.
- Server enforces Host/Origin checks; `GHOST_PUBLIC_HOST` only for an authenticated tunnel.
  Never bind to 0.0.0.0.
- When adding a module that `server.py` imports, also add it to the `cp` list in `install-upgrades.sh`.
- Runtime data defaults to the app dir; override with env vars `GHOST_DATA_DIR`,
  `GHOST_DESKTOP_LOCK`, `GHOST_AGENT_PORT`, `GHOST_MAX_URL` (MAX gateway URL).
- Scratch/offline tests must not touch the real pointer or keyboard; use temp dirs and fakes.
