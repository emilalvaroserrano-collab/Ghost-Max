"""Context management: token estimates, image pruning, screenshot dedupe and summarisation."""

import hashlib
import json

CHARS_PER_TOKEN = 3.5
IMAGE_TOKENS = 1100  # conservative per-screenshot estimate for Qwen3-VL at ~1280px


def estimate_tokens(messages, tools=None):
    total = 0
    if tools:
        total += len(json.dumps(tools)) / CHARS_PER_TOKEN
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            total += len(c) / CHARS_PER_TOKEN
        elif isinstance(c, list):
            for p in c:
                if p.get("type") == "text":
                    total += len(p.get("text", "")) / CHARS_PER_TOKEN
                elif p.get("type") == "image_url":
                    total += IMAGE_TOKENS
        if m.get("tool_calls"):
            total += len(json.dumps(m["tool_calls"])) / CHARS_PER_TOKEN
        total += 4
    return int(total)


def image_digest(url):
    return hashlib.sha1(url.encode() if isinstance(url, str) else url).hexdigest()[:16]


def prune_images(messages, keep=3):
    """Keep only the newest `keep` images; older (or duplicate) ones become a short text note."""
    seen, kept, out = set(), 0, []
    for m in reversed(messages):
        c = m.get("content")
        if not isinstance(c, list):
            out.append(m)
            continue
        parts = []
        for p in reversed(c):
            if p.get("type") != "image_url":
                parts.append(p)
                continue
            d = image_digest((p.get("image_url") or {}).get("url", ""))
            if d in seen:
                parts.append({"type": "text", "text": "[same screenshot as later]"})
            elif kept < keep:
                parts.append(p)
                kept += 1
            else:
                parts.append({"type": "text", "text": "[older screenshot removed to save context]"})
            seen.add(d)
        out.append(dict(m, content=list(reversed(parts))))
    return list(reversed(out))


def fit(messages, max_tokens, keep_images=3, summarize=None, tools=None, reserve=0):
    """Shrink messages to fit max_tokens: prune images, then summarise (or drop) the oldest turns.

    `max_tokens` is the whole window: the tool schemas and `reserve` tokens of generated
    output are subtracted so the prompt plus the reply never exceeds the served context.
    The system message and the first user message (the objective) are always kept, and
    assistant tool_calls stay paired with their tool results.
    """
    budget = int(max_tokens) - int(reserve)
    if tools:
        budget -= int(len(json.dumps(tools)) / CHARS_PER_TOKEN)
    budget = max(1024, budget)
    messages = prune_images(messages, keep_images)
    if estimate_tokens(messages) <= budget:
        return messages
    head = [m for m in messages[:2] if m.get("role") in ("system", "user")]
    body = messages[len(head):]
    # Cut at a boundary that does not split a tool_call from its results.
    cut = 0
    while body and estimate_tokens(head + body[cut:]) > budget * 0.8 and cut < len(body) - 2:
        cut += 1
        while cut < len(body) and body[cut].get("role") == "tool":
            cut += 1
    dropped, rest = body[:cut], body[cut:]
    if not dropped:
        return messages
    note = None
    if summarize:
        try:
            note = summarize(dropped)
        except Exception:
            note = None
    if not note:
        actions = [c["function"]["name"] for m in dropped for c in (m.get("tool_calls") or [])]
        note = "%d earlier steps omitted. Tools used: %s." % (len(dropped), ", ".join(actions[-25:]) or "none")
    return head + [{"role": "user", "content": "[Summary of earlier progress]\n" + note}] + rest


def transcript(messages, limit=12000):
    """Plain-text rendering of messages for summarisation prompts."""
    lines = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(p.get("text", "[image]") if p.get("type") == "text" else "[image]" for p in c)
        if m.get("tool_calls"):
            c = (c or "") + " CALLS " + "; ".join("%s(%s)" % (t["function"]["name"], t["function"]["arguments"][:200])
                                                  for t in m["tool_calls"])
        lines.append("%s: %s" % (m.get("role"), (c or "")[:800]))
    return "\n".join(lines)[-limit:]
