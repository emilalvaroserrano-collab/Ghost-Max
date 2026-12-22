"""Bridge to Ghost: ghostd tools, the approval gate and the action log.

Every desktop-changing call from MAX goes through Ghost's gate (approval modes,
pause switch, before/after screenshots), exactly like Ghost's own agents.
"""

import sys

from . import config

_mcp = None


class Blocked(RuntimeError):
    """The user's approval gate refused the action (denied, paused or no approval server)."""


class Halted(Blocked):
    """Ghost's emergency stop: the user pressed Escape / Stop, took over the mouse or keyboard, or
    focus left the target window. The task must end now and never be retried automatically."""


def mcp():
    global _mcp
    if _mcp is None:
        path = str(config.GHOST_AGENT_DIR)
        if path not in sys.path:
            sys.path.insert(0, path)
        import mcp_ghost  # noqa: E402  (lives in the Ghost agent folder)
        mcp_ghost.SERVER_URL = config.GHOST_URL
        _mcp = mcp_ghost
    return _mcp


def run_tool(name, args):
    """Run a Ghost tool (click, type_text, screenshot, ...) through the gate."""
    m = mcp()
    try:
        return m.run_tool(name, args, source="max")
    except getattr(m, "InputHalted", ()) as e:
        raise Halted(str(e))
    except m.ToolError as e:
        if any(s in str(e) for s in ("Not approved", "paused", "approval server is not running")):
            raise Blocked(str(e))
        raise


def stopped():
    """Ghost's emergency stop reason when it is active (Stop button, Escape, user takeover), else None.
    Reads ghostd directly, so it works even when the Ghost web server is down."""
    m = mcp()
    st = m.safety_state(timeout=1.0) if hasattr(m, "safety_state") else None
    if st and st.get("stopped"):
        return st.get("reason") or "stopped"
    return None


def guarded(gate_name, args, fn):
    """Run fn() for a MAX-only action after Ghost's gate approves `gate_name`."""
    m = mcp()
    st = m.safety_state(timeout=1.5) if hasattr(m, "safety_state") else None
    if st and st.get("stopped"):
        raise Halted("Max is stopped (%s); desktop actions are blocked until the user resumes." % st.get("reason"))
    be = m.backend()
    try:
        rec = be.begin(gate_name, args, "max")
    except ConnectionError:
        raise Blocked("Ghost approval server is not running at %s; start Ghost to allow actions." % config.GHOST_URL)
    if not rec.get("allowed"):
        raise Blocked(rec.get("error") or "Action was not approved.")
    try:
        result = fn()
    except Exception as e:
        if rec.get("mutating"):
            try:
                be.end(rec["id"], False, error=str(e))
            except Exception:
                pass
        raise
    if rec.get("mutating"):
        try:
            be.end(rec["id"], True, result=str(result)[:300])
        except Exception:
            pass
    return result


def status():
    m = mcp()
    return m.need_ok(m.daemon({"cmd": "status"}, timeout=10), "Ghost Pointer status failed")


def main_screen():
    st = status()
    return st, mcp().fmt_screen(st)
