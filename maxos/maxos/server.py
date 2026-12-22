"""MAX OS gateway: OpenAI-compatible API, agent tasks, tools and metrics on 127.0.0.1:8080."""

import base64
import json
import threading
import time
import uuid

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import config, context, registry, system
from .agent import TaskRunner
from .db import DB
from .providers import ProviderError, Router

STATS = {"requests": 0, "errors": 0, "last": None, "started": time.time()}
TEST_FORM = """<!doctype html><title>MAX test form</title>
<h1>MAX test form</h1>
<form id="f" onsubmit="event.preventDefault();document.getElementById('out').textContent=
'Submitted: '+this.name.value+' / '+this.email.value+' / '+this.plan.value+(this.terms.checked?' / terms':'');">
<label>Full name <input name="name" id="name"></label><br>
<label>Email <input name="email" id="email" type="email"></label><br>
<label>Plan <select name="plan" id="plan"><option>Basic</option><option>Pro</option><option>Team</option></select></label><br>
<label><input type="checkbox" name="terms" id="terms"> I agree to the terms</label><br>
<button type="submit">Submit form</button></form><p id="out"></p>"""


def create_app(router=None, db=None, start_background=True):
    config.ensure_dirs()
    router = router or Router()
    db = db or DB(config.DB_PATH)
    runner = TaskRunner(db, router)
    app = FastAPI(title="MAX OS", version="1.0")
    app.state.router, app.state.db, app.state.runner = router, db, runner
    http = httpx.Client(timeout=20)

    if start_background:
        @app.on_event("startup")
        def _startup():
            runner.resume_interrupted()
            runner.watch_ghost_stop()
            threading.Thread(target=_warm, args=(router,), daemon=True).start()

    # -- health / models / metrics ----------------------------------------------

    @app.get("/health")
    def health():
        ghost_ok = False
        try:
            ghost_ok = http.get(config.GHOST_URL + "/api/health", timeout=3).status_code == 200
        except Exception:
            pass
        providers = {"ollama": router.ollama.health(), "mlx": router.mlx.health()}
        active, _ = router.resolve(config.SERVICE_MODEL)
        return {"ok": providers[active.name].get("ok", False), "service": config.SERVICE_MODEL,
                "active_model": router.active, "providers": providers, "ghost": ghost_ok,
                "uptime_s": int(time.time() - STATS["started"])}

    @app.get("/v1/models")
    def models():
        now = int(time.time())
        return {"object": "list", "data": [{"id": m, "object": "model", "created": now, "owned_by": "maxos"}
                                           for m in router.list_models()]}

    @app.post("/v1/models/switch")
    async def switch(req: Request):
        body = await req.json()
        name = body.get("model", "")
        if name in (config.FALLBACK, "max-accurate") or "32b" in name:
            if not system.budget()["allow_large_models"]:
                raise HTTPException(409, "Not enough free memory to load a large model right now.")
        return {"ok": True, "active": router.switch(name)}

    @app.get("/v1/system/metrics")
    def metrics():
        snap = system.snapshot()
        return {**snap, "budget": system.budget(snap["memory"]), "gateway": STATS,
                "providers": {"ollama": router.ollama.health(), "mlx": router.mlx.health()},
                "active_model": router.active}

    @app.get("/v1/tools")
    def tools():
        return {"object": "list", "data": registry.openai_tools()}

    @app.get("/test/form", response_class=HTMLResponse)
    def test_form():
        return TEST_FORM

    # -- chat completions ----------------------------------------------------------

    @app.post("/v1/chat/completions")
    async def chat(req: Request):
        body = await req.json()
        STATS["requests"] += 1
        requested = body.get("model") or config.SERVICE_MODEL
        provider, model = router.resolve(requested)
        messages = _inline_images(body.get("messages") or [], http)
        budget = system.budget()
        limit = int(body.get("max_context") or budget["context"])
        tools = body.get("tools")
        if not tools and body.get("max_tools"):
            tools = registry.openai_tools()
        kwargs = dict(tools=tools, temperature=body.get("temperature", config.TEMPERATURE),
                      max_tokens=body.get("max_tokens") or body.get("max_completion_tokens"))
        reserve = int(kwargs["max_tokens"] or config.ACTION_TOKENS)
        messages = context.fit(messages, int(limit * 0.92), budget["max_images"], tools=tools, reserve=reserve)
        extra = {k: body[k] for k in ("tool_choice", "top_p", "stop", "response_format", "seed") if k in body}
        if limit > config.CONTEXT:
            if limit > config.CONTEXT_EXTENDED + 4096 or not budget["allow_large_models"]:
                raise HTTPException(409, "Context %d exceeds what memory allows now (max %d)." % (
                    limit, config.CONTEXT_EXTENDED if budget["allow_large_models"] else budget["context"]))
        if provider.name == "ollama":
            extra["num_ctx"] = limit
        conv = req.headers.get("x-conversation-id") or body.get("conversation_id")
        if conv and messages:
            db.save_message(conv, messages[-1].get("role"), _text_only(messages[-1]))
        started = time.time()
        if not body.get("stream"):
            try:
                out = provider.chat(model, messages, stream=False, extra=extra, **kwargs)
            except ProviderError as e:
                STATS["errors"] += 1
                raise HTTPException(502, str(e))
            out["model"] = requested
            _record(started, out.get("usage") or {}, None)
            if conv:
                db.save_message(conv, "assistant", out["choices"][0]["message"])
            return JSONResponse(out)

        def stream():
            first, usage, text = None, {}, []
            try:
                for ch in provider.chat(model, messages, stream=True, extra=extra, **kwargs):
                    if first is None:
                        first = time.time()
                    ch["model"] = requested
                    usage = ch.get("usage") or usage
                    for c in ch.get("choices") or []:
                        text.append((c.get("delta") or {}).get("content") or "")
                    yield "data: %s\n\n" % json.dumps(ch, ensure_ascii=False)
            except ProviderError as e:
                STATS["errors"] += 1
                yield "data: %s\n\n" % json.dumps({"error": {"message": str(e)}})
            yield "data: [DONE]\n\n"
            _record(started, usage, first)
            if conv:
                db.save_message(conv, "assistant", "".join(text))
        return StreamingResponse(stream(), media_type="text/event-stream")

    # -- agent tasks ------------------------------------------------------------------

    @app.post("/v1/agent/tasks")
    async def create_task(req: Request):
        body = await req.json()
        objective = (body.get("objective") or body.get("input") or "").strip()
        if not objective:
            raise HTTPException(400, "objective is required")
        tid = runner.start(objective, body.get("model"), body.get("max_steps"))
        return {"id": tid, "status": "queued"}

    @app.get("/v1/agent/tasks")
    def list_tasks(status: str = None, limit: int = 30):
        return {"data": db.tasks(status, limit)}

    @app.get("/v1/agent/tasks/{tid}")
    def get_task(tid: str, events: int = 40):
        t = db.task(tid)
        if not t:
            raise HTTPException(404, "no such task")
        t["events"] = db.events(tid, events)
        return t

    @app.post("/v1/agent/tasks/{tid}/cancel")
    def cancel_task(tid: str):
        if not runner.cancel(tid):
            raise HTTPException(404, "no such task")
        return {"id": tid, "status": "cancelled"}

    @app.post("/v1/agent/stop-all")
    def stop_all(req: Request):
        # Ghost's Stop button: cancel every task and kill every shell command. Loopback only.
        if req.client and req.client.host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(403, "local only")
        return {"ok": True, **runner.stop_all("emergency stop (Ghost Stop button)")}

    @app.post("/v1/agent/tasks/{tid}/pause")
    def pause_task(tid: str):
        return {"id": tid, "paused": runner.pause(tid)}

    @app.post("/v1/agent/tasks/{tid}/resume")
    def resume_task(tid: str):
        return {"id": tid, "resumed": runner.resume(tid)}

    return app


def _record(started, usage, first):
    done = time.time()
    tokens = usage.get("completion_tokens") or 0
    STATS["last"] = {"latency_s": round(done - started, 3),
                     "ttft_s": round(first - started, 3) if first else None,
                     "completion_tokens": tokens, "prompt_tokens": usage.get("prompt_tokens"),
                     "tokens_per_s": round(tokens / max(done - (first or started), 1e-3), 1) if tokens else None}


def _text_only(msg):
    c = msg.get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "[image]") if p.get("type") == "text" else "[image]" for p in c)
    return c


def _inline_images(messages, http):
    """Fetch http(s) image_url parts and inline them as data URIs (Ollama needs base64)."""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            parts = []
            for p in c:
                url = (p.get("image_url") or {}).get("url", "") if p.get("type") == "image_url" else ""
                if url.startswith(("http://", "https://")):
                    r = http.get(url, timeout=20)
                    mime = r.headers.get("content-type", "image/png").split(";")[0]
                    p = {"type": "image_url", "image_url": {
                        "url": "data:%s;base64,%s" % (mime, base64.b64encode(r.content[:15_000_000]).decode())}}
                parts.append(p)
            m = dict(m, content=parts)
        out.append(m)
    return out


def _warm(router):
    provider, model = router.resolve(config.SERVICE_MODEL)
    try:
        if provider.name == "ollama":
            provider.warm(model)
    except Exception:
        pass


def main():
    import uvicorn
    uvicorn.run(create_app(), host=config.HOST, port=config.PORT, log_level="info")


if __name__ == "__main__":
    main()
