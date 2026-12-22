"""MAX OS configuration: environment variables over defaults (see .env.example)."""

import os
from pathlib import Path


def _env(name: str, default) -> str:
    return str(os.environ.get("MAXOS_" + name, default))


def _int(name, default):
    try:
        return int(_env(name, default))
    except ValueError:
        return default


def _float(name, default):
    try:
        return float(_env(name, default))
    except ValueError:
        return default


HOME = Path(_env("HOME", str(Path.home() / ".maxos"))).expanduser()
DB_PATH = HOME / "maxos.db"
LOG_DIR = HOME / "logs"
REPORT_DIR = HOME / "reports"
BROWSER_PROFILE = HOME / "browser-profile"
DOWNLOAD_DIR = Path(_env("DOWNLOAD_DIR", str(Path.home() / "Downloads"))).expanduser()

HOST = _env("BIND", "127.0.0.1")
PORT = _int("PORT", 8080)
SERVICE_MODEL = "max-computer-use-1"

OLLAMA_URL = _env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
GHOST_URL = _env("GHOST_URL", "http://127.0.0.1:8765").rstrip("/")
GHOST_AGENT_DIR = Path(_env("GHOST_AGENT_DIR", str(Path.home() / ".ghostpointer/agent"))).expanduser()

# Provider routing: "<provider>:<model>". The service model maps to PRIMARY.
PRIMARY = _env("PRIMARY", "ollama:qwen3-vl:30b-a3b-instruct")
FAST = _env("FAST", "ollama:qwen3-vl:8b-instruct")
FALLBACK = _env("FALLBACK", "ollama:qwen3-vl:32b-instruct")
MLX_MODELS = {
    "mlx:qwen3-vl-30b-a3b": "mlx-community/Qwen3-VL-30B-A3B-Instruct-4bit",
    "mlx:qwen3-vl-8b": "mlx-community/Qwen3-VL-8B-Instruct-4bit",
    "mlx:qwen3-vl-32b": "mlx-community/Qwen3-VL-32B-Instruct-4bit",
}

CONTEXT = _int("CONTEXT", 65536)
CONTEXT_EXTENDED = _int("CONTEXT_EXTENDED", 131072)
TEMPERATURE = _float("TEMPERATURE", 0.2)
ACTION_TOKENS = _int("ACTION_TOKENS", 512)
PLAN_TOKENS = _int("PLAN_TOKENS", 2048)
KEEP_ALIVE = _env("KEEP_ALIVE", "30m")
MAX_IMAGES = _int("MAX_IMAGES", 3)          # images kept in a request; older ones become text
SCREEN_WIDTH = _int("SCREEN_WIDTH", 1280)   # default observation width (points), adaptive up to 1600
AGENT_MAX_STEPS = _int("AGENT_MAX_STEPS", 60)
RESUME_TASKS = _env("RESUME_TASKS", "1") == "1"
TAKEOVER_PX = _int("TAKEOVER_PX", 40)       # pointer moved this far by the user -> pause task


def ensure_dirs():
    for d in (HOME, LOG_DIR, REPORT_DIR, BROWSER_PROFILE):
        d.mkdir(parents=True, exist_ok=True)
