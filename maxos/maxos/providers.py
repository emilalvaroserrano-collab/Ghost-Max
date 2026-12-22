"""Inference providers behind one OpenAI-format interface.

OllamaProvider proxies Ollama's OpenAI-compatible endpoint (native tool calls,
images, streaming, Metal). MLXProvider runs mlx-vlm in-process and adapts the
model's <tool_call> output to OpenAI tool_calls.
"""

import base64
import gc
import json
import os
import re
import tempfile
import threading
import time
import uuid

import httpx

from . import config

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)
THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


class ProviderError(RuntimeError):
    pass


def now_id(prefix="chatcmpl"):
    return "%s-%s" % (prefix, uuid.uuid4().hex[:24])


def completion(model, content, tool_calls=None, usage=None, finish=None):
    msg = {"role": "assistant", "content": content or None}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {
        "id": now_id(), "object": "chat.completion", "created": int(time.time()), "model": model,
        "choices": [{"index": 0, "message": msg,
                     "finish_reason": finish or ("tool_calls" if tool_calls else "stop")}],
        "usage": usage or {},
    }


def chunk(model, cid, delta, finish=None):
    return {"id": cid, "object": "chat.completion.chunk", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def parse_tool_calls(text):
    """Extract Qwen-style <tool_call>{json}</tool_call> blocks into OpenAI tool_calls."""
    calls = []
    for raw in TOOL_CALL_RE.findall(text or ""):
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        name = obj.get("name") or (obj.get("function") or {}).get("name")
        args = obj.get("arguments", obj.get("parameters", {}))
        if not name:
            continue
        calls.append({"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                      "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}})
    content = TOOL_CALL_RE.sub("", THINK_RE.sub("", text or "")).strip()
    return content, calls


class OllamaProvider:
    name = "ollama"

    def __init__(self, base=None, timeout=600.0):
        self.base = base or config.OLLAMA_URL
        self.client = httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0))

    def health(self):
        try:
            r = self.client.get(self.base + "/api/version", timeout=3)
            ps = self.client.get(self.base + "/api/ps", timeout=3).json().get("models", [])
            return {"ok": r.status_code == 200, "version": r.json().get("version"),
                    "loaded": [{"name": m.get("name"), "size_vram": m.get("size_vram"),
                                "context": m.get("context_length"), "expires": m.get("expires_at")} for m in ps]}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    def models(self):
        try:
            tags = self.client.get(self.base + "/api/tags", timeout=5).json().get("models", [])
            return ["ollama:" + m["name"] for m in tags]
        except Exception:
            return []

    def chat(self, model, messages, tools=None, temperature=None, max_tokens=None, stream=False, extra=None):
        body = {"model": model, "messages": messages, "stream": stream}
        if tools:
            body["tools"] = tools
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens:
            body["max_tokens"] = max_tokens
        if stream:
            body["stream_options"] = {"include_usage": True}
        extra = dict(extra or {})
        num_ctx = extra.pop("num_ctx", None)
        if num_ctx:
            if not stream:
                return self._native(model, messages, tools, temperature, max_tokens, int(num_ctx))
            return self._stream_native(model, messages, tools, temperature, max_tokens, int(num_ctx))
        body.update(extra)
        if not stream:
            r = self.client.post(self.base + "/v1/chat/completions", json=body)
            if r.status_code != 200:
                raise ProviderError("ollama %s: %s" % (r.status_code, r.text[:300]))
            return r.json()
        return self._stream(body)

    @staticmethod
    def to_native(messages):
        """OpenAI messages -> Ollama /api/chat messages (images as base64 list, tool args as dicts)."""
        out = []
        for m in messages:
            c = m.get("content")
            text, images = c if isinstance(c, str) else "", []
            for p in c if isinstance(c, list) else []:
                if p.get("type") == "text":
                    text += ("\n" if text else "") + p.get("text", "")
                elif p.get("type") == "image_url":
                    url = (p.get("image_url") or {}).get("url", "")
                    if url.startswith("data:"):
                        images.append(url.split(",", 1)[1])
            msg = {"role": m.get("role"), "content": text or ""}
            if images:
                msg["images"] = images
            if m.get("tool_calls"):
                msg["tool_calls"] = [{"function": {"name": t["function"]["name"],
                                                   "arguments": json.loads(t["function"].get("arguments") or "{}")
                                                   if isinstance(t["function"].get("arguments"), str)
                                                   else t["function"].get("arguments")}} for t in m["tool_calls"]]
            if m.get("role") == "tool" and m.get("name"):
                msg["tool_name"] = m["name"]
            out.append(msg)
        return out

    def _native(self, model, messages, tools, temperature, max_tokens, num_ctx):
        options = {"num_ctx": num_ctx}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens:
            options["num_predict"] = max_tokens
        body = {"model": model, "messages": self.to_native(messages), "stream": False, "options": options,
                "keep_alive": config.KEEP_ALIVE}
        if tools:
            body["tools"] = tools
        r = self.client.post(self.base + "/api/chat", json=body)
        if r.status_code != 200:
            raise ProviderError("ollama %s: %s" % (r.status_code, r.text[:300]))
        d = r.json()
        msg = d.get("message") or {}
        calls = [{"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                  "function": {"name": t["function"]["name"], "arguments": json.dumps(t["function"].get("arguments") or {})}}
                 for t in msg.get("tool_calls") or []]
        return completion(model, msg.get("content"), calls,
                          {"prompt_tokens": d.get("prompt_eval_count"), "completion_tokens": d.get("eval_count"),
                           "num_ctx": num_ctx})

    def _stream_native(self, model, messages, tools, temperature, max_tokens, num_ctx):
        """Stream from /api/chat so per-request num_ctx is honoured (the OpenAI route ignores it)."""
        options = {"num_ctx": num_ctx}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens:
            options["num_predict"] = max_tokens
        body = {"model": model, "messages": self.to_native(messages), "stream": True, "options": options,
                "keep_alive": config.KEEP_ALIVE}
        if tools:
            body["tools"] = tools
        cid = now_id()
        yield chunk(model, cid, {"role": "assistant"})
        calls, usage = [], {}
        with self.client.stream("POST", self.base + "/api/chat", json=body) as r:
            if r.status_code != 200:
                raise ProviderError("ollama %s: %s" % (r.status_code, r.read()[:300]))
            for line in r.iter_lines():
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("error"):
                    raise ProviderError("ollama: %s" % str(d["error"])[:300])
                msg = d.get("message") or {}
                if msg.get("content"):
                    yield chunk(model, cid, {"content": msg["content"]})
                for t in msg.get("tool_calls") or []:
                    fn = t.get("function") or {}
                    args = fn.get("arguments", {})
                    calls.append({"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                                  "function": {"name": fn.get("name"),
                                               "arguments": args if isinstance(args, str) else json.dumps(args or {})}})
                if d.get("done"):
                    usage = {"prompt_tokens": d.get("prompt_eval_count"), "completion_tokens": d.get("eval_count"),
                             "num_ctx": num_ctx}
        for i, c in enumerate(calls):
            yield chunk(model, cid, {"tool_calls": [dict(c, index=i)]})
        last = chunk(model, cid, {}, "tool_calls" if calls else "stop")
        last["usage"] = usage
        yield last

    def _stream(self, body):
        with self.client.stream("POST", self.base + "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                raise ProviderError("ollama %s: %s" % (r.status_code, r.read()[:300]))
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    yield json.loads(data)
                except ValueError:
                    continue

    def unload(self, model):
        try:
            self.client.post(self.base + "/api/generate", json={"model": model, "keep_alive": 0}, timeout=30)
        except Exception:
            pass

    def warm(self, model):
        self.client.post(self.base + "/api/generate", json={"model": model, "prompt": "", "keep_alive": config.KEEP_ALIVE},
                         timeout=600)


class MLXProvider:
    """mlx-vlm in-process. One model resident at a time (unloaded before switching)."""

    name = "mlx"

    def __init__(self):
        self.lock = threading.Lock()
        self.loaded_name = None
        self.model = self.processor = None

    def available(self):
        try:
            import mlx_vlm  # noqa: F401
            return True
        except Exception:
            return False

    def health(self):
        ok = self.available()
        out = {"ok": ok, "loaded": self.loaded_name}
        if ok:
            try:
                import mlx.core as mx
                out["metal"] = bool(mx.metal.is_available())
                out["active_memory_gb"] = round(mx.get_active_memory() / 1e9, 2)
                out["peak_memory_gb"] = round(mx.get_peak_memory() / 1e9, 2)
            except Exception as e:
                out["metal_error"] = str(e)[:200]
        return out

    def models(self):
        return list(config.MLX_MODELS) if self.available() else []

    def unload(self, model=None):
        with self.lock:
            self.model = self.processor = None
            self.loaded_name = None
            gc.collect()
            try:
                import mlx.core as mx
                mx.clear_cache()
            except Exception:
                pass

    def _load(self, name):
        repo = config.MLX_MODELS.get("mlx:" + name, config.MLX_MODELS.get(name, name))
        if self.loaded_name == repo:
            return
        self.unload()
        from mlx_vlm import load
        self.model, self.processor = load(repo)
        self.loaded_name = repo

    @staticmethod
    def _convert(messages, tmpdir):
        """OpenAI messages -> HF chat messages + list of image file paths (in order)."""
        out, images = [], []
        for m in messages:
            role, content = m.get("role"), m.get("content")
            parts = []
            if isinstance(content, str):
                parts.append({"type": "text", "text": content})
            for p in content if isinstance(content, list) else []:
                if p.get("type") == "text":
                    parts.append({"type": "text", "text": p.get("text", "")})
                elif p.get("type") == "image_url":
                    url = (p.get("image_url") or {}).get("url", "")
                    if url.startswith("data:"):
                        header, b64 = url.split(",", 1)
                        ext = ".png" if "png" in header else ".jpg"
                        path = os.path.join(tmpdir, "img%d%s" % (len(images), ext))
                        with open(path, "wb") as f:
                            f.write(base64.b64decode(b64))
                        images.append(path)
                        parts.append({"type": "image"})
            msg = {"role": role, "content": parts if role == "user" else
                   " ".join(p.get("text", "") for p in parts if p["type"] == "text")}
            if m.get("tool_calls"):
                msg["tool_calls"] = [{"type": "function", "function": {
                    "name": c["function"]["name"],
                    "arguments": json.loads(c["function"]["arguments"] or "{}")
                    if isinstance(c["function"].get("arguments"), str) else c["function"].get("arguments")}}
                    for c in m["tool_calls"]]
            if role == "tool":
                msg["content"] = m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
            out.append(msg)
        return out, images

    def _prompt(self, hf_messages, tools):
        proc = self.processor
        tok = getattr(proc, "tokenizer", proc)
        for target in (proc, tok):
            try:
                return target.apply_chat_template(hf_messages, tools=tools or None, tokenize=False,
                                                  add_generation_prompt=True)
            except Exception:
                continue
        raise ProviderError("model chat template could not render these messages")

    def chat(self, model, messages, tools=None, temperature=None, max_tokens=None, stream=False, extra=None):
        from mlx_vlm import generate, stream_generate
        with self.lock:
            self._load(model)
            tmp = tempfile.mkdtemp(prefix="maxos-mlx-")
            hf, images = self._convert(messages, tmp)
            prompt = self._prompt(hf, tools)
            kwargs = dict(max_tokens=max_tokens or config.ACTION_TOKENS,
                          temperature=config.TEMPERATURE if temperature is None else temperature, verbose=False)
            if images:
                kwargs["image"] = images
            if not stream:
                started = time.time()
                res = generate(self.model, self.processor, prompt, **kwargs)
                text = getattr(res, "text", res)
                content, calls = parse_tool_calls(text)
                usage = {"prompt_tokens": getattr(res, "prompt_tokens", 0),
                         "completion_tokens": getattr(res, "generation_tokens", 0),
                         "generation_tps": getattr(res, "generation_tps", None),
                         "latency_s": round(time.time() - started, 3)}
                return completion("mlx:" + model, content, calls, usage)
            return self._stream(model, stream_generate, prompt, kwargs)

    def _stream(self, model, stream_generate, prompt, kwargs):
        cid, buf, name = now_id(), "", "mlx:" + model
        yield chunk(name, cid, {"role": "assistant"})
        emitted = 0
        for piece in stream_generate(self.model, self.processor, prompt, **kwargs):
            buf += getattr(piece, "text", piece) or ""
            # Hold back anything that may become a <tool_call> or <think> block.
            safe = buf.split("<", 1)[0] if "<" in buf[emitted:] else buf
            if len(safe) > emitted:
                yield chunk(name, cid, {"content": safe[emitted:]})
                emitted = len(safe)
        content, calls = parse_tool_calls(buf)
        rest = content[emitted:] if content.startswith(buf[:emitted]) else ""
        if rest:
            yield chunk(name, cid, {"content": rest})
        for i, c in enumerate(calls):
            yield chunk(name, cid, {"tool_calls": [dict(c, index=i)]})
        yield chunk(name, cid, {}, "tool_calls" if calls else "stop")


class Router:
    """Maps requested model names to (provider, model id)."""

    def __init__(self, ollama=None, mlx=None):
        self.ollama = ollama or OllamaProvider()
        self.mlx = mlx or MLXProvider()
        self.active = config.PRIMARY

    def resolve(self, name):
        name = (name or config.SERVICE_MODEL).strip()
        aliases = {config.SERVICE_MODEL: self.active, "max-fast": config.FAST, "max-accurate": config.FALLBACK}
        name = aliases.get(name, name)
        if name.startswith("mlx:"):
            return self.mlx, name[4:]
        if name.startswith("ollama:"):
            return self.ollama, name[7:]
        return self.ollama, name

    def switch(self, name):
        provider, model = self.resolve(name)
        old_provider, old_model = self.resolve(self.active)
        if (old_provider, old_model) != (provider, model):
            old_provider.unload(old_model)
        self.active = ("mlx:" if provider is self.mlx else "ollama:") + model
        return self.active

    def list_models(self):
        return [config.SERVICE_MODEL, "max-fast", "max-accurate"] + self.ollama.models() + self.mlx.models()
