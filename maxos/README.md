# MAX OS — local multimodal computer-use engine

MAX runs a vision-language model (Qwen3-VL) locally on Apple Silicon and exposes it as
`max-computer-use-1` through an OpenAI-compatible API, plus an autonomous agent that sees the
screen and drives the Mac and a browser. It plugs into Ghost: every desktop action passes Ghost's
approval gate and action log, and OpenCode can use MAX as its model.

```
OpenCode / any OpenAI client ──► MAX gateway 127.0.0.1:8080/v1 ──► Ollama 127.0.0.1:11434 (Metal)
                                   │                            └─► MLX / mlx-vlm (in-process, optional)
                                   ├─ /v1/agent/tasks  autonomous loop (observe → plan → act → verify → recover)
                                   ├─ 56-tool registry (JSON Schema validated)
                                   │    ├─ native: Ghost (ghostd) → approval gate → real cursor/keyboard
                                   │    ├─ accessibility: Peekaboo · OCR: Apple Vision via ghostd
                                   │    ├─ browser: Playwright (persistent Chrome profile)
                                   │    └─ terminal / clipboard (gated)
                                   └─ SQLite ~/.maxos/maxos.db (tasks, checkpoints, knowledge, conversations)
```

## Install (run in your own terminal — not from a sandboxed agent)

```sh
cd ~/Desktop/max_extracted/maxos
./scripts/install.sh all        # inspect, deps, Ollama, primary model (~19 GB), gateway, OpenCode
~/.opencode/bin/opencode service restart
```

Stages can be run one at a time: `inspect`, `deps`, `ollama`, `model [tag]`, `gateway`,
`opencode`, `mlx [repo]` (optional MLX weights, only for benchmarking).

Requirements: Ghost running (`~/.ghostpointer/agent/ghost-remote.sh` or `Ghost.command`) with
ghostd started from Terminal, because ghostd holds the Accessibility and Screen Recording permissions.

## Validate and benchmark

```sh
~/.maxos/venv/bin/python ~/.maxos/app/scripts/validate.py          # Phase 11 checklist → ~/.maxos/reports/
~/.maxos/venv/bin/python ~/.maxos/app/scripts/validate.py --offline # with Wi-Fi off
~/.maxos/venv/bin/python ~/.maxos/app/scripts/benchmark.py --apply # compare installed candidates, pick fastest qualified
```

Benchmark thresholds: function-call ≥ 80 %, GUI grounding ≥ 70 %, 32K recall, swap growth ≤ 1 GB.
Other candidates: `ollama pull qwen3-vl:8b-instruct` / `qwen3-vl:32b-instruct`, then rerun.

## API

| Endpoint | Purpose |
|---|---|
| `GET /health` | providers, loaded model, Ghost reachability |
| `GET /v1/models` | `max-computer-use-1`, `max-fast`, `max-accurate`, installed `ollama:*`, `mlx:*` |
| `POST /v1/models/switch` | `{"model": "max-fast"}` (refuses large models under memory pressure) |
| `POST /v1/chat/completions` | OpenAI format: text + `image_url` (data or http), `tools`, `stream`; `x-conversation-id` header persists the conversation; `"max_tools": true` attaches MAX's own tool schemas; `"max_context": 65536` uses the extended window |
| `POST /v1/agent/tasks` | `{"objective": "...", "max_steps": 40}` → task id |
| `GET /v1/agent/tasks/{id}` | status, plan steps, result, recent events |
| `POST /v1/agent/tasks/{id}/cancel` · `/pause` · `/resume` | control |
| `GET /v1/system/metrics` | memory pressure, swap, GPU, thermal, context budget, gateway TTFT / tok/s |
| `GET /v1/tools` | tool registry (OpenAI function format) |

```sh
curl -s localhost:8080/v1/agent/tasks -d '{"objective":"Open Notes and create a note titled Groceries"}'
```

## Behaviour

- **Context:** 64K by default (`OLLAMA_CONTEXT_LENGTH`), 128K on request; the prompt budget subtracts tool
  schemas and output tokens, and `num_ctx` is passed per request (streaming included); q8 KV cache, flash attention,
  one model resident (`OLLAMA_MAX_LOADED_MODELS=1`), keep-alive 30 min, warm-up at start.
- **Memory pressure:** `system.budget()` reads macOS pressure, free memory and swap. Under pressure it
  cuts the context to 16K or 8K, keeps one screenshot, and refuses to load the 32B fallback.
- **Screenshots:** deduplicated by hash, 1280 px by default and 1600 px after failures or for verification,
  `capture_region` for zooming in. Only the newest 3 stay in context; older ones become text notes.
- **Long tasks:** old steps are summarised by the model when the context fills; tool calls stay paired
  with their results; every step is checkpointed to SQLite. Tasks that were running when the gateway
  stopped resume on restart (`MAXOS_RESUME_TASKS=1`).
- **Takeover and stopping:** if the pointer moves more than `MAXOS_TAKEOVER_PX` away from where MAX left
  it, the task pauses. Ghost's Activity → **Paused** blocks every action immediately; the cancel
  endpoint stops a task.
- **Safety:** screen, web and document text are treated as data. Terminal, quitting apps, uploads and
  risky clicks always need approval in Ghost. Secrets are scrubbed before anything is stored, and
  typed text is logged as a character count only.
- **Coordinates:** tools take `x`/`y` in logical points or `nx`/`ny` normalised 0–1000 (Qwen3-VL's
  grounding scale). The benchmark reports which convention the model actually follows.

## Operations

```sh
~/.maxos/app/scripts/recover.sh status|restart|stop|unload|logs|uninstall
~/.maxos/venv/bin/python ~/.maxos/app/scripts/opencode_setup.py --check|--revert
```

Settings: `~/.maxos/maxos.env` (template `.env.example`), then `recover.sh restart`.
Logs: `~/.maxos/logs/`. Data: `~/.maxos/maxos.db`. Reports: `~/.maxos/reports/`.

Remote access: keep the gateway on 127.0.0.1 and expose it privately with Tailscale
(`tailscale serve --bg --https=8443 http://127.0.0.1:8080`). Don't bind it to 0.0.0.0.

## Development

```sh
python3.12 -m venv .venv-dev && .venv-dev/bin/pip install fastapi httpx jsonschema pydantic uvicorn pytest
.venv-dev/bin/python -m pytest -q tests     # offline: fakes stand in for Ollama, MLX and ghostd
```
