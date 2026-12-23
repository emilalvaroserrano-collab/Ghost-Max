# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Ghost-Max ("Max OS", formerly "Ghost Operator") is a local macOS AI agent that controls the real mouse, keyboard and browser from a web UI, by chat (OpenCode) or voice (Gemini Live). `knowledge.md` has more notes; `MAX-OS-ROADMAP.md` tracks what is verified, partial or planned. Do not describe roadmap items as shipped beyond what it records.

## Commands

Run from the repo root unless noted. There is no lint or typecheck setup, and no frontend build step.

```sh
# Setup and run (UI at http://127.0.0.1:8765/ and /operator.html)
python3 -m venv .live-env && .live-env/bin/pip install -r requirements.txt
.live-env/bin/python server.py

# Tests (stdlib unittest, offline)
.live-env/bin/python -m unittest discover -p 'test_*.py'
.live-env/bin/python -m unittest test_upgrades                                              # one file
.live-env/bin/python -m unittest test_upgrades.RunToolTest.test_allowed_runs_and_ends       # one test
node macapp/chrome-extension/policy-test.cjs

# maxos (separate package, pytest)
cd maxos && python3.12 -m venv .venv-dev && .venv-dev/bin/pip install fastapi httpx jsonschema pydantic uvicorn pytest
.venv-dev/bin/python -m pytest -q tests

# Native builds
cd ghostd && swiftc -O -swift-version 5 -o ghostd main.swift   # then ghostd/install.sh
macapp/build.sh                                                # -> macapp/dist/Max-OS-macOS-arm64.dmg
```

- Anything that imports `server.py` or `gemini_live.py` needs `websockets` and `google-genai`. With plain `python3`, only `test_focus`, `test_git_workspace`, `test_max_artifacts`, `test_personalization`, `test_safety` and `test_upgrades` load.
- `test_safety` builds ghostd and runs it headless; those cases skip without `swiftc` or unix sockets.
- Some tests take the real desktop lock in `~/.ghostpointer`; set `GHOST_DESKTOP_LOCK` to a temp path if that is not writable. Set `GHOST_DATA_DIR` to a temp dir to keep runtime data out of the repo.
- `e2e_safety.py` and `e2e_live_concurrency.py` drive the real pointer and keyboard. Do not run them as part of routine testing.

## Source versus installed copy

The repo is the source, but the live system runs from `~/.ghostpointer/agent`. `Ghost.command` starts that installed copy, so repo edits have no effect there until deployed.

`install-upgrades.sh` deploys, and it also **disables sleep, the screen saver and the lock-screen password** using sudo, so do not run it just to copy files. It has a hardcoded file list: add any new module imported by `server.py` to it. It copies `web/*` non-recursively, so keep `web/` flat.

## Architecture

```
web/ (vanilla JS) ──HTTP/SSE──► server.py :8765 ──► OpenCode (chat, coding sessions)
       └──WebSocket PCM──► gemini_live.py ──► Gemini Live         │ spawns
                               │ live_tasks.py queue              ▼
                               └──────────► mcp_ghost.run_tool ◄── mcp_ghost.py (MCP stdio)
                                              │ ActionCenter gate → desktop lock
                                              ▼
                                    ghostd (Swift, ~/.ghostpointer/ghost.sock)
```

**Tool pipeline.** `mcp_ghost.py` defines the desktop tools, and every caller (OpenCode, voice, routines) goes through `mcp_ghost.run_tool`: `ActionCenter.begin()` (risk assessment, approval, screenshot), emergency-stop check, cross-process `desktop_lock`, handler, then `ActionCenter.end()` (audit log). The module runs in two contexts: inside `server.py`, where `BACKEND` is `InProcessBackend`, and as an OpenCode-spawned process, where `HttpBackend` calls the same operations over loopback HTTP. A new backend operation needs both implementations plus the HTTP route. Never call ghostd directly for a mutating action.

**Emergency stop.** ghostd latches a stop on Escape, user mouse/keyboard takeover, focus loss or the stop button, and refuses input while latched. `safety.py` polls that latch and `_stop_workers` in `server.py` cancels everything: voice tasks, routines, approvals, chat turns, coding jobs, project terminals and maxos. Any new kind of background worker must be added to `_stop_workers` and, where relevant, to `SAFETY.add_busy_check`. Resuming only lifts the block; cancelled work must never restart by itself, and halted input must not be retried.

**Server wiring.** `server.py` builds all services as module-level singletons (`ACTIONS`, `ROUTINES`, `SAFETY`, `CODING`, `PROJECTS`, ...) and injects some into `gemini_live` by assigning its module globals. Routing is a long chain of path checks in `Handler.do_GET`/`do_POST`.

**Projects.** `project_registry.py` holds the Git roots the user has authorized. The project services (Git, terminal, artifacts, images, IDE context) take `PROJECTS.root` as a resolver and must only work within those roots. `CodingWorker` runs delegated OpenCode jobs in them: `read-only` uses the `plan` agent, `edit` uses `build` and requires approval first.

**Voice.** `gemini_live.py` contains the turn gating that decides whether speech was addressed to Max, echo rejection, and reconnect logic. Desktop actions are queued in `live_tasks.py` so the voice relay never blocks on them.

**Other components**
- `maxos/`: independent local vision-model gateway on port 8080 (OpenAI-compatible API over Ollama/MLX, plus its own agent loop). It imports `mcp_ghost` from the *installed* agent folder and uses the same approval gate. See `maxos/README.md`.
- `macapp/`: SwiftUI shell around the web workspace, with a Peekaboo bridge and a Chrome extension. It does not bundle the server.
- `ide-extension/`: VS Code extension for pairing registered projects.
- `.opencode/agents/ghost-operator.md`: the operator's system prompt. Keep it in step with changes to tool names or safety behavior.

## Constraints

- The Python backend is stdlib-only except `gemini_live.py`. `maxos/` has its own dependencies.
- Keyboard tools pass the expected app (`expect_app` to ghostd), and ghostd refuses to type if another app is in front. Keep focus binding on new input tools.
- The server binds only to `127.0.0.1` and checks Host, Origin and Sec-Fetch-Site. The CSP allows only same-origin scripts, so no inline scripts or CDNs in `web/`.
- Routes exposing project files, Git, the terminal or credentials must stay local-only: reject when `self.is_public` or the `X-Max-Public-Gateway: 1` header is set, as existing routes do.
- `ghost-remote.sh` opens an ngrok tunnel with **no login** unless `GHOST_NGROK_POLICY` is set; anyone with the URL can control the Mac.
- ghostd must be started from Terminal (`launch.command`) to inherit its Accessibility and Screen Recording grants.
- `memory.py` scrubs secrets before storing; clipboard history stays in memory and is never written to disk.
- `operator.html` loads many scripts and styles with `?v=N`; bump the number when changing one of those files.
