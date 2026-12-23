"""Allowlisted, shared Max voice-personality preference. No free-form system prompt."""
from pathlib import Path
import os, tempfile

PRESETS = {
    "friendly": (
        "\nCommunication preference: Friendly. Use a warm, natural conversational tone,"
        " concise responses, and adapt to the user's language. Use light humor only where"
        " welcome. Do not use generic assistant greetings. Respect silence and turn-gating,"
        " user instructions, verification, safety and tool permissions.\n"
    ),
    "pragmatic": (
        "\nCommunication preference: Pragmatic. Be direct, concise, practical and"
        " outcome-oriented. Report verified results and blockers without fillers."
        " Adapt to the user's language. Do not use generic assistant greetings."
        " Respect silence and turn-gating, user instructions, verification, safety"
        " and tool permissions.\n"
    ),
}
DEFAULT = "friendly"
PREFERENCE_PATH = Path.home() / ".ghostpointer" / "max-personality"

def selected_personality(path=None):
    path = Path(path) if path is not None else PREFERENCE_PATH
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return DEFAULT
    return value if value in PRESETS else DEFAULT

def save_personality(value, path=None):
    if not isinstance(value, str) or value not in PRESETS:
        raise ValueError("Choose Friendly or Pragmatic.")
    path = Path(path) if path is not None else PREFERENCE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".max-personality-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(value + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return value

def voice_guidance(path=None):
    return PRESETS[selected_personality(path)]

def payload(path=None):
    return {"ok": True, "personality": selected_personality(path), "presets": list(PRESETS),
            "applies": "next_voice_session"}
