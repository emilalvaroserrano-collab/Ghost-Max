# Ghost-Max (Max OS)

A local macOS AI agent that sees your screen and controls the real mouse, keyboard and browser. You work with it by chat (through [OpenCode](https://opencode.ai)) or by voice (through Gemini Live), and every desktop action passes one approval gate, one audit log and one emergency stop.

> **Max controls your actual Mac.** Keep the approval mode on `risky` or `all` until you trust a workflow, and read [Safety](#safety) and [Remote access](#remote-access) before exposing it beyond your own machine.

## What it does

- **Desktop control:** click, type, scroll, drag, manage windows and apps, and read the screen with OCR.
- **Voice:** real-time conversation while desktop actions run in a background queue.
- **Coding jobs:** delegates work to OpenCode inside Git projects you have authorized. Edit jobs need your approval first.
- **Routines and schedules:** save action sequences, replay them and run them on a schedule.
- **Project workspace:** Git, artifacts, file editing, a command runner, threads and goals per project.
- **Take Control:** pause Max's desktop input while you use the Mac. Coding jobs keep running.

Some features are partial or still planned. [MAX-OS-ROADMAP.md](MAX-OS-ROADMAP.md) records what has been verified.

## Architecture

```mermaid
flowchart TD
    subgraph clients["Clients"]
        web["Web UI<br/>chat and voice"]
        mac["Max OS Mac app<br/>SwiftUI shell"]
        ide["VS Code extension"]
    end

    subgraph backend["Local backend"]
        server["server.py<br/>127.0.0.1:8765"]
        live["gemini_live.py<br/>voice relay"]
        tasks["live_tasks.py<br/>background queue"]
        routines["routines.py<br/>saved routines"]
        coding["CodingWorker<br/>project jobs"]
        mcp["mcp_ghost.run_tool<br/>shared tool pipeline"]
    end

    subgraph models["AI services"]
        opencode["OpenCode"]
        gemini["Gemini Live"]
        maxos["maxos gateway<br/>127.0.0.1:8080, optional"]
    end

    subgraph desktop["macOS"]
        ghostd["ghostd<br/>Swift daemon"]
        input["Mouse, keyboard, screen"]
    end

    mac --> web
    web -->|"HTTP and SSE"| server
    web -->|"WebSocket audio"| live
    ide --> server
    server --> opencode
    server --> routines
    server --> coding
    coding --> opencode
    live <--> gemini
    live --> tasks
    tasks --> mcp
    routines --> mcp
    opencode -->|"MCP stdio"| mcp
    maxos --> mcp
    mcp -->|"Unix socket"| ghostd
    ghostd --> input
```

## How a desktop action runs

Chat, voice and routines all use this path. Read-only tools such as `screenshot` and `get_ocr` skip the gate.

```mermaid
flowchart TD
    call["Tool call"] --> readonly{"Read-only?"}
    readonly -->|"Yes"| direct["Run and return result"]
    readonly -->|"No"| blocked{"User has control,<br/>paused or stopped?"}
    blocked -->|"Yes"| refuse["Refuse and log"]
    blocked -->|"No"| before["Take before screenshot"]
    before --> approval{"Approval needed?"}
    approval -->|"Yes"| ask["Ask in the web UI"]
    ask -->|"Denied or timed out"| refuse
    ask -->|"Approved"| recheck
    approval -->|"No"| recheck{"Stopped meanwhile?"}
    recheck -->|"Yes"| refuse
    recheck -->|"No"| lock["Wait for desktop lock"]
    lock --> held{"User took control?"}
    held -->|"Yes"| failed["Do not act, log error"]
    held -->|"No"| act["ghostd performs the action"]
    act --> after["Take after screenshot<br/>and write audit log"]
```

## Stop and Take Control

These are separate. **Stop** cancels everything. **Take control** pauses only desktop work.

```mermaid
flowchart LR
    trigger["Escape, mouse or keyboard takeover,<br/>focus loss, Stop button"] --> latch["Stop latched<br/>input refused"]
    latch --> cancel["Cancel voice tasks, routines, approvals,<br/>chats, coding jobs, terminals, maxos"]
    cancel --> resume["Resume Max"]
    resume --> ready["Accepts new requests<br/>cancelled work stays cancelled"]

    take["Take control button"] --> hold["Desktop input on hold<br/>coding jobs continue"]
    hold --> drop["Cancel voice tasks and routines,<br/>deny pending approvals"]
    drop --> give["Give Max control"]
    give --> ready
```

## Requirements

- macOS 13 or later. The Mac app build targets Apple Silicon.
- Python 3.12 and the Xcode Command Line Tools (`swiftc`).
- OpenCode, installed and signed in to a model provider.
- A Gemini API key for voice.
- Accessibility and Screen Recording permission for Terminal, which `ghostd` inherits.

Optional: Peekaboo (native bridge), `qrencode` (phone QR code), `github-mcp-server` (GitHub connector), Ollama or MLX (`maxos`).

## Getting started

Run the server from the repository:

```sh
python3 -m venv .live-env
.live-env/bin/pip install -r requirements.txt
.live-env/bin/python server.py
```

Open <http://127.0.0.1:8765/operator.html>. For voice, add your Gemini key with the **API key** button or set `GEMINI_API_KEY`.

Desktop control also needs `ghostd` running. To build it and update an existing installation in `~/.ghostpointer`:

```sh
cd ghostd
swiftc -O -swift-version 5 -o ghostd main.swift
./install.sh
```

`install.sh` backs up and replaces an existing `ghostd`; it does not set up a new Mac from scratch. Always start `ghostd` from Terminal with `launch.command` so it gets the right permissions.

### Repository and installed copy

Day to day, Max runs from `~/.ghostpointer/agent`, which `Ghost.command` starts. Edits in this repository have no effect there until you deploy them with `install-upgrades.sh`.

> **Warning:** `install-upgrades.sh` also turns off sleep, the screen saver and the lock-screen password. Read it before running it.

### Mac app

```sh
macapp/build.sh    # creates macapp/dist/Max-OS-macOS-arm64.dmg
```

The app is a window onto the local server and does not include it. Its built-in browser opens any HTTPS site by default. Blocked sites always win, and you can switch to an allowed-sites list under its site rules. See [macapp/README.md](macapp/README.md).

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | saved key file | Gemini key; overrides the saved one |
| `GHOST_AGENT_PORT` | `8765` | Server port |
| `GHOST_DATA_DIR` | app folder | Where runtime data is stored |
| `GHOST_CODING_WORKSPACE` | `~/workstation/Ghost-Max` | Default project for coding jobs |
| `GHOST_CODING_TIMEOUT` | `180` | Coding job timeout in seconds |
| `GHOST_MAX_URL` | `http://127.0.0.1:8080` | `maxos` gateway address |
| `GHOST_PUBLIC_HOST` | unset | Hostname of an authenticated tunnel |
| `GHOST_DESKTOP_LOCK` | `~/.ghostpointer/desktop.lock` | Desktop lock file |
| `MAX_DESKTOP_CONTROL_HOLD` | `~/.ghostpointer/max-user-control` | Take Control marker file |

## Safety

| Approval mode | Behavior |
|---|---|
| `off` | Never asks |
| `risky` | Asks for risky actions (default) |
| `all` | Asks for every action that changes the desktop |
| `paused` | Blocks every action that changes the desktop |

- Typing is tied to the expected app. `ghostd` refuses to type if another app is in front.
- Stopped work never restarts by itself.
- Coding jobs, Git and the project terminal work only inside projects you have authorized.
- Memory removes secrets before saving, and clipboard history is never written to disk.

## Remote access

The server listens only on `127.0.0.1`. **Connect to phone** shows a link and QR code when a remote address is configured. Project files, Git, the terminal and Take Control stay local-only.

> **Warning:** `ghost-remote.sh` opens a public ngrok tunnel with **no login** unless `GHOST_NGROK_POLICY` points to a traffic policy file. Without one, anyone who has the URL can control your Mac.

## Tests

```sh
.live-env/bin/python -m unittest discover -p 'test_*.py'
node macapp/chrome-extension/policy-test.cjs
```

These run offline, but they need permission to open local ports. `e2e_safety.py` and `e2e_live_concurrency.py` move the real mouse and keyboard, so read their headers before running them.

## Repository layout

| Path | Contents |
|---|---|
| `server.py` | HTTP server, API routes and service wiring |
| `mcp_ghost.py` | Desktop tools and the shared `run_tool` pipeline |
| `gemini_live.py`, `live_tasks.py` | Voice relay and its background queue |
| `action_center.py`, `safety.py` | Approvals, audit log and emergency stop |
| `control_hold.py`, `desktop_lock.py` | Take Control and the shared input lock |
| `routines.py`, `scheduled_tasks.py` | Saved routines and scheduled tasks |
| `project_*.py`, `git_workspace.py`, `max_artifacts.py` | Project workspace services |
| `model_integrations.py`, `app_connectors.py`, `skill_imports.py` | Model accounts, MCP connectors and skills |
| `web/` | Browser UI in plain JavaScript, with no build step |
| `ghostd/` | Swift daemon for input and screen capture |
| `macapp/` | Mac app and Chrome extension |
| `ide-extension/` | VS Code extension |
| `maxos/` | Optional local vision-model gateway ([README](maxos/README.md)) |

For development notes, see [CLAUDE.md](CLAUDE.md) and [knowledge.md](knowledge.md).


### Visible OpenCode sessions and native orb (v1.1.5)

Max opens the actual OpenCode session in macOS Terminal using the session ID and the built-in mini client. No duplicate task prompt is sent. Foreground desktop jobs attach without requesting Terminal focus; the actual targeted app remains visible. Set `MAX_VISIBLE_TERMINAL=0` in the backend environment to opt out. The separate **OpenCode logs** pane is available on demand, including on the phone.

For a coding workspace that uses the local Max model, run `python3 maxos/scripts/opencode_setup.py --project /path/to/project` to register the existing loopback model provider without changing the project default. The file remains local; reload the project OpenCode location when idle.

Minimize the native workspace (or use Minimize to Max orb) to keep a small floating orb; click it to restore the same window and chat.
