#!/usr/bin/env python3
"""Register MAX (max-computer-use-1) as an OpenCode model and make it the Ghost operator's model.

  opencode_setup.py            # add provider + set model (backups written first)
  opencode_setup.py --revert   # restore the backups
  opencode_setup.py --check    # show what is configured
  opencode_setup.py --project /path/to/project   # add local provider without changing its default
"""

import json
import re
import shutil
import sys
from pathlib import Path

AGENT_DIR = Path.home() / ".ghostpointer/agent"
PROJECT = AGENT_DIR / "opencode.json"
AGENT_MD = AGENT_DIR / ".opencode/agents/ghost-operator.md"
MODEL_REF = "maxos/max-computer-use-1"

PROVIDER = {
    "npm": "@ai-sdk/openai-compatible",
    "name": "MAX OS (local)",
    "options": {"baseURL": "http://127.0.0.1:8080/v1", "apiKey": "local", "timeout": 600000},
    "models": {
        "max-computer-use-1": {
            "name": "MAX Computer Use 1 (local Qwen3-VL 30B-A3B)",
            "attachment": True, "tool_call": True, "temperature": True, "reasoning": False,
            "modalities": {"input": ["text", "image"], "output": ["text"]},
            "limit": {"context": 65536, "output": 2048},
            "cost": {"input": 0, "output": 0},
        },
        "max-fast": {
            "name": "MAX Fast (local Qwen3-VL 8B)",
            "attachment": True, "tool_call": True, "temperature": True, "reasoning": False,
            "modalities": {"input": ["text", "image"], "output": ["text"]},
            "limit": {"context": 65536, "output": 2048},
            "cost": {"input": 0, "output": 0},
        },
    },
}


def backup(path):
    dst = path.with_name(path.name + ".bak-maxos")
    if path.exists() and not dst.exists():
        shutil.copy2(path, dst)
    return dst


def check():
    cfg = json.loads(PROJECT.read_text()) if PROJECT.exists() else {}
    print("project config:", PROJECT)
    print("  provider maxos:", "yes" if "maxos" in cfg.get("provider", {}) else "no")
    print("  model:", cfg.get("model"))
    m = re.search(r"^model:\s*(.+)$", AGENT_MD.read_text(), re.M) if AGENT_MD.exists() else None
    print("ghost-operator agent model:", m.group(1).strip() if m else None)


def apply():
    if not PROJECT.exists():
        sys.exit("Ghost OpenCode project not found at %s" % PROJECT)
    b1, b2 = backup(PROJECT), backup(AGENT_MD)
    cfg = json.loads(PROJECT.read_text())
    cfg.setdefault("provider", {})["maxos"] = PROVIDER
    cfg["model"] = MODEL_REF
    tmp = PROJECT.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    tmp.replace(PROJECT)
    text = AGENT_MD.read_text()
    text, n = re.subn(r"^model:\s*.+$", "model: " + MODEL_REF, text, count=1, flags=re.M)
    if not n:
        text = text.replace("---\n", "---\nmodel: %s\n" % MODEL_REF, 1)
    AGENT_MD.write_text(text)
    print("Updated %s and %s (backups: %s, %s)" % (PROJECT, AGENT_MD, b1.name, b2.name))
    print("Restart OpenCode so it loads the provider:  ~/.opencode/bin/opencode service restart")
    check()


def setup_project(directory):
    """Register only the existing loopback provider in an opted-in coding project."""
    import os
    import urllib.parse
    path = Path(directory).expanduser().resolve()
    if not path.is_dir():
        sys.exit("Project directory not found")
    if not PROJECT.exists():
        sys.exit("Configure the Max agent provider first.")
    provider=json.loads(PROJECT.read_text()).get("provider",{}).get("maxos")
    if not isinstance(provider,dict):
        sys.exit("Max local provider is not configured.")
    options=provider.get("options",{})
    url=urllib.parse.urlparse(options.get("baseURL",""))
    if url.hostname not in ("localhost","127.0.0.1","::1") or url.username or url.password or options.get("apiKey")!="local":
        sys.exit("Refusing to copy non-local provider credentials into a project.")
    target=path/"opencode.json"
    if target.is_symlink() or (path/"opencode.jsonc").exists():
        sys.exit("Review existing project config; no files were changed.")
    data=json.loads(target.read_text()) if target.exists() else {"$schema":"https://opencode.ai/config.json"}
    existing=data.setdefault("provider",{}).get("maxos")
    if existing is not None:
        if existing==provider:print("Project provider already configured");return
        sys.exit("Existing project maxos provider differs; no files were changed.")
    backup(target)
    data["provider"]["maxos"]=provider
    import tempfile
    fd,tmp=tempfile.mkstemp(dir=path,prefix=".opencode-maxos-")
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,"w") as f:json.dump(data,f,indent=2);f.write("\n")
        os.replace(tmp,target)
    finally:
        Path(tmp).unlink(missing_ok=True)
    print("Local Max provider registered; existing project default unchanged.")

def revert():
    for path in (PROJECT, AGENT_MD):
        bak = path.with_name(path.name + ".bak-maxos")
        if bak.exists():
            shutil.copy2(bak, path)
            print("restored", path)
    check()


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--project":
        if len(sys.argv)!=3:sys.exit("Pass one project directory")
        setup_project(sys.argv[2])
    else:
        {"--revert": revert, "--check": check}.get(arg, apply)()
