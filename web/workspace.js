/* Desktop workspace helpers: project + real sessions, coding progress, minimized orb strip,
   captions and the live activity summary feed. All lines come from real server/worker events. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const isMobile = () => matchMedia("(max-width: 760px)").matches;

  // ---------------------------------------------------------------------
  // Project + real OpenCode sessions
  // ---------------------------------------------------------------------
  let currentSessionId = null;
  try { currentSessionId = localStorage.getItem("ghost.session.v1"); } catch (_) {}

  async function loadProject() {
    try {
      const r = await fetch("/api/health", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok || !j || !j.location) throw new Error("unavailable");
      const loc = String(j.location);
      const parts = loc.split("/").filter(Boolean);
      const name = $("projectName");
      const path = $("projectPath");
      if (name) name.textContent = parts[parts.length - 1] || "Workspace";
      if (path) { path.textContent = loc; path.title = loc; }
    } catch (_) {
      const name = $("projectName");
      const path = $("projectPath");
      if (name) name.textContent = "Workspace";
      if (path) path.textContent = "Status unavailable";
    }
  }

  let sessions = [];
  let sessionsLoading = false;
  const fmtDate = (t) => {
    const n = Number(t);
    const ms = Number.isFinite(n) && n > 0 ? (n < 1e12 ? n * 1000 : n) : (Date.parse(t) || 0);
    if (!ms) return "";
    const d = new Date(ms);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    return sameDay
      ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : d.toLocaleDateString([], { month: "short", day: "numeric" });
  };

  function renderSessions() {
    const box = $("sessionList");
    if (!box) return;
    box.replaceChildren();
    if (!sessions.length) {
      const empty = document.createElement("div");
      empty.className = "side-empty";
      empty.textContent = "No saved sessions yet.";
      box.appendChild(empty);
      return;
    }
    for (const s of sessions) {
      const wrap = document.createElement("div");
      wrap.className = "session-row-wrap";
      wrap.setAttribute("role", "listitem");
      const b = document.createElement("button");
      b.type = "button";
      b.className = "session-row" + (s.id === currentSessionId ? " active" : "");
      b.dataset.sessionId = s.id;
      b.title = s.title || "Untitled";
      const strong = document.createElement("strong");
      strong.textContent = s.title || "Untitled";
      const meta = document.createElement("small");
      const model = s.model && (s.model.name || s.model.id || s.model.modelID);
      meta.textContent = [model, fmtDate(s.time && (s.time.updated || s.time.created))].filter(Boolean).join(" · ") || "OpenCode session";
      b.append(strong, meta);
      b.addEventListener("click", () => {
        if (window.MaxApp && typeof window.MaxApp.openSession === "function") {
          window.MaxApp.openSession(s.id);
        }
      });
      wrap.appendChild(b);
      box.appendChild(wrap);
    }
  }

  async function loadSessions() {
    if (sessionsLoading) return;
    sessionsLoading = true;
    try {
      const r = await fetch("/api/sessions?limit=30", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok || (j && j.ok === false)) throw new Error((j && j.error) || "Unavailable");
      sessions = Array.isArray(j.data) ? j.data : [];
      renderSessions();
    } catch (_) {
      const box = $("sessionList");
      if (box) {
        box.replaceChildren();
        const empty = document.createElement("div");
        empty.className = "side-empty";
        empty.textContent = "Could not load sessions.";
        box.appendChild(empty);
      }
    } finally {
      sessionsLoading = false;
    }
  }

  window.addEventListener("max:session-changed", (e) => {
    const id = e.detail && e.detail.id;
    if (id) currentSessionId = id;
    loadSessions();
  });
  $("refreshSessions")?.addEventListener("click", loadSessions);

  // ---------------------------------------------------------------------
  // Coding tasks panel (real /api/coding/status data)
  // ---------------------------------------------------------------------
  let codingTimer = null;
  let codingLastFocus = null;

  function codingItemLabel(item) {
    if (!item || typeof item !== "object") return "";
    const type = String(item.type || "");
    if (type === "tool") {
      const name = String(item.name || "").toLowerCase();
      if (/read|glob|grep|list|search|find/.test(name)) return "Reading files";
      if (/edit|write|patch|create/.test(name)) return "Editing files";
      if (/test/.test(name)) return "Running tests";
      if (/bash|shell|terminal|exec|command/.test(name)) return "Running command";
      if (name) return "Using " + name.replace(/[_-]+/g, " ");
      return "Coding step";
    }
    if (type === "assistant") return "Coding worker update";
    if (type === "timeout") return "Coding task timed out";
    if (type === "poll_error") return "Coding status check failed";
    if (type.startsWith("session.")) {
      const text = String(item.text || "");
      if (text) return "Session: " + text.replace(/[_-]+/g, " ").slice(0, 80);
      return "Coding session step";
    }
    return item.text ? String(item.text).slice(0, 120) : "Coding progress";
  }

  function renderCoding(data) {
    const body = $("codingBody");
    if (!body) return;
    const tasks = (data && data.tasks) || [];
    body.replaceChildren();
    if (!tasks.length) {
      const empty = document.createElement("div");
      empty.className = "side-empty";
      empty.textContent = "No coding tasks yet.";
      body.appendChild(empty);
      return;
    }
    for (const t of tasks.slice().reverse()) {
      const card = document.createElement("article");
      card.className = "coding-card state-" + (t.status || "unknown");
      const head = document.createElement("div");
      head.className = "coding-head";
      const id = document.createElement("strong");
      id.textContent = (t.task_id || t.id || "task") + " · " + (t.mode || "read-only");
      const badge = document.createElement("span");
      badge.className = "coding-badge " + (t.status || "unknown");
      badge.textContent = t.status || "unknown";
      head.append(id, badge);
      card.appendChild(head);
      const obj = document.createElement("p");
      obj.className = "coding-objective";
      obj.textContent = t.objective || "";
      card.appendChild(obj);
      const meta = document.createElement("div");
      meta.className = "coding-meta";
      const bits = [];
      if (t.session_id) bits.push("session " + t.session_id);
      if (t.elapsed_s != null) bits.push("elapsed " + Number(t.elapsed_s).toFixed(1) + "s");
      const workerModel = t.worker_model || t.model || t.model_ref || t.model_name;
      if (workerModel) {
        bits.push("worker model " + (typeof workerModel === "string" ? workerModel : (workerModel.name || workerModel.id || JSON.stringify(workerModel))));
      }
      meta.textContent = bits.join(" · ");
      if (bits.length) card.appendChild(meta);
      if (t.error) {
        const err = document.createElement("div");
        err.className = "coding-error";
        err.textContent = String(t.error).split("\n")[0].slice(0, 240);
        card.appendChild(err);
      }
      if (t.result && t.status === "completed") {
        const res = document.createElement("div");
        res.className = "coding-result";
        res.textContent = String(t.result).slice(0, 600);
        card.appendChild(res);
      }
      const prog = Array.isArray(t.progress) ? t.progress : [];
      if (prog.length) {
        const list = document.createElement("ul");
        list.className = "coding-progress";
        for (const item of prog.slice(-6)) {
          const li = document.createElement("li");
          li.textContent = codingItemLabel(item);
          list.appendChild(li);
        }
        card.appendChild(list);
      }
      body.appendChild(card);
    }
  }

  async function loadCoding() {
    try {
      const r = await fetch("/api/coding/status", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok || (j && j.ok === false)) throw new Error((j && j.error) || "Unavailable");
      renderCoding(j);
    } catch (e) {
      const body = $("codingBody");
      if (body) {
        body.replaceChildren();
        const err = document.createElement("div");
        err.className = "side-empty";
        err.textContent = "Could not load coding tasks: " + e.message;
        body.appendChild(err);
      }
    }
  }

  function openCoding() {
    const panel = $("codingPanel");
    if (!panel) return;
    codingLastFocus = document.activeElement;
    panel.classList.remove("hidden");
    loadCoding();
    clearInterval(codingTimer);
    codingTimer = setInterval(() => { if (!panel.classList.contains("hidden")) loadCoding(); }, 3000);
    $("closeCoding")?.focus({ preventScroll: true });
  }

  function closeCoding() {
    const panel = $("codingPanel");
    if (!panel) return;
    panel.classList.add("hidden");
    clearInterval(codingTimer);
    codingTimer = null;
    if (codingLastFocus && codingLastFocus.focus) codingLastFocus.focus({ preventScroll: true });
  }

  document.addEventListener("click", (e) => {
    const trigger = e.target.closest("[data-workspace-panel]");
    if (!trigger) return;
    e.preventDefault();
    if (trigger.dataset.workspacePanel === "coding") openCoding();
  });
  $("closeCoding")?.addEventListener("click", closeCoding);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("codingPanel") && !$("codingPanel").classList.contains("hidden")) {
      closeCoding();
    }
  });

  // ---------------------------------------------------------------------
  // Minimized desktop orb strip + draggable position
  // ---------------------------------------------------------------------
  const strip = $("orbStrip");
  let workspaceLastFocus = null;

  function clampStrip() {
    if (!strip) return;
    if (!strip.style.left) return;
    const r = strip.getBoundingClientRect();
    const maxL = Math.max(8, innerWidth - r.width - 8);
    const maxT = Math.max(8, innerHeight - r.height - 8);
    strip.style.left = Math.min(Math.max(8, parseFloat(strip.style.left)), maxL) + "px";
    strip.style.top = Math.min(Math.max(8, parseFloat(strip.style.top)), maxT) + "px";
  }

  function applySavedStripPos() {
    if (!strip) return;
    try {
      const pos = JSON.parse(localStorage.getItem("max.strip.pos.v1") || "null");
      if (pos && Number.isFinite(pos.left) && Number.isFinite(pos.top)) {
        strip.style.left = Math.max(8, pos.left) + "px";
        strip.style.top = Math.max(8, pos.top) + "px";
        strip.style.right = "auto";
        strip.style.bottom = "auto";
        clampStrip();
      }
    } catch (_) {}
  }

  function minimizeWorkspace() {
    if (!strip || isMobile()) return;
    workspaceLastFocus = document.activeElement;
    document.body.classList.add("workspace-minimized");
    strip.classList.remove("hidden");
    applySavedStripPos();
    updateStripLive(window.MaxLiveState || {});
    strip.focus({ preventScroll: true });
  }

  function restoreWorkspace() {
    if (!strip) return;
    document.body.classList.remove("workspace-minimized");
    strip.classList.add("hidden");
    if (workspaceLastFocus && workspaceLastFocus.isConnected) workspaceLastFocus.focus({ preventScroll: true });
    else $("input")?.focus({ preventScroll: true });
  }

  $("minimizeOrb")?.addEventListener("click", minimizeWorkspace);
  $("stripOrb")?.addEventListener("click", restoreWorkspace);

  if (strip) {
    let drag = null;
    strip.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button")) return;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      const r = strip.getBoundingClientRect();
      drag = { id: e.pointerId, dx: e.clientX - r.left, dy: e.clientY - r.top };
      strip.style.left = r.left + "px";
      strip.style.top = r.top + "px";
      strip.style.right = "auto";
      strip.style.bottom = "auto";
      strip.classList.add("dragging");
      try { strip.setPointerCapture(e.pointerId); } catch (_) {}
      e.preventDefault();
    });
    strip.addEventListener("pointermove", (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      const r = strip.getBoundingClientRect();
      const left = Math.max(8, Math.min(innerWidth - r.width - 8, e.clientX - drag.dx));
      const top = Math.max(8, Math.min(innerHeight - r.height - 8, e.clientY - drag.dy));
      strip.style.left = left + "px";
      strip.style.top = top + "px";
    });
    const endDrag = (e) => {
      if (!drag || e.pointerId !== drag.id) return;
      drag = null;
      strip.classList.remove("dragging");
      clampStrip();
      try { localStorage.setItem("max.strip.pos.v1", JSON.stringify({ left: parseFloat(strip.style.left), top: parseFloat(strip.style.top) })); } catch (_) {}
    };
    strip.addEventListener("pointerup", endDrag);
    strip.addEventListener("pointercancel", endDrag);
    window.addEventListener("resize", clampStrip);
  }

  // Strip live controls reflect actual live state; restored by live.js when the session changes.
  function updateStripLive(s) {
    if (!strip) return;
    const stripMic = $("stripMic");
    const speakerOn = !!s.speakerOn;
    const liveActive = !!s.active;
    const micOn = !!(s.micWanted && s.micOn);
    if (stripMic) {
      stripMic.disabled = !liveActive;
      stripMic.setAttribute("aria-pressed", String(micOn));
      stripMic.setAttribute("aria-label", micOn ? "Mute microphone" : "Unmute microphone");
      stripMic.title = !liveActive ? "Microphone (no live session)" : micOn ? "Mute microphone" : "Unmute microphone";
    }
    const stripSpeaker = $("stripSpeaker");
    if (stripSpeaker) {
      stripSpeaker.disabled = !liveActive;
      stripSpeaker.title = !liveActive ? "Speaker (no live session)" : (speakerOn ? "Mute Max" : "Unmute Max");
    }
  }

  $("stripMic")?.addEventListener("click", () => {
    const btn = $("micButton");
    if (btn && !btn.disabled) btn.click();
  });
  window.addEventListener("max:live-state", (e) => updateStripLive(e.detail || {}));
  window.addEventListener("max:live-event", () => {});

  // ---------------------------------------------------------------------
  // Captions (plain subtitles from real transcript chunks; karaoke only with real word timing)
  // ---------------------------------------------------------------------
  const CAP_KEY = "ghost.captions.v1";
  let captionsOn = false;
  try { captionsOn = localStorage.getItem(CAP_KEY) === "1"; } catch (_) {}
  let caption = null;
  let captionClear = null;
  let captionTick = null;

  function renderCaption() {
    const layer = $("captionLayer");
    const textEl = $("captionText");
    const metaEl = $("captionMeta");
    if (!layer || !textEl || !metaEl) return;
    if (!captionsOn || !caption || !String(caption.text || "").trim()) {
      layer.classList.add("hidden");
      return;
    }
    layer.classList.remove("hidden");
    textEl.replaceChildren();
    const words = Array.isArray(caption.words) ? caption.words : null;
    const live = window.MaxLiveState || {};
    if (words && words.length && live.startedAt) {
      const elapsed = Date.now() - live.startedAt;
      for (const w of words) {
        if (!w || typeof w !== "object") continue;
        const start = Number(w.start_ms);
        const end = Number(w.end_ms);
        const span = document.createElement("span");
        span.textContent = String(w.text || w.word || "");
        if (Number.isFinite(start) && Number.isFinite(end) && elapsed >= start && elapsed < end) {
          span.className = "caption-word active";
        } else {
          span.className = "caption-word";
        }
        textEl.appendChild(span);
      }
    } else {
      // No timing data was supplied, so show plain subtitles without fake karaoke sync.
      textEl.textContent = caption.text;
    }
    metaEl.textContent = (caption.role === "user" ? "You" : "Max") + (words && words.length ? " · timed" : "");
  }

  function appendCaption(role, msg) {
    const text = String((msg && msg.text) || "");
    if (!text) return;
    if (!caption || caption.role !== role || caption.done) {
      caption = { role, text: "", words: null, done: false };
    }
    caption.text += text;
    if (msg && Array.isArray(msg.words)) caption.words = msg.words;
    caption.done = false;
    clearTimeout(captionClear);
    renderCaption();
    if (caption.words && !captionTick) {
      captionTick = setInterval(renderCaption, 100);
    }
    if (!caption.words || !caption.words.length) {
      clearInterval(captionTick);
      captionTick = null;
    }
  }

  function scheduleCaptionClear(ms) {
    if (caption) caption.done = true;
    clearTimeout(captionClear);
    captionClear = setTimeout(() => {
      caption = null;
      clearInterval(captionTick);
      captionTick = null;
      renderCaption();
    }, ms);
  }

  function setCaptions(on) {
    captionsOn = !!on;
    try { localStorage.setItem(CAP_KEY, captionsOn ? "1" : "0"); } catch (_) {}
    const b = $("stripCaptions");
    if (b) {
      b.setAttribute("aria-pressed", String(captionsOn));
      b.setAttribute("aria-label", captionsOn ? "Captions on" : "Captions off");
      b.title = captionsOn ? "Captions on" : "Captions off";
    }
    document.body.classList.toggle("captions-on", captionsOn);
    renderCaption();
  }
  $("stripCaptions")?.addEventListener("click", () => setCaptions(!captionsOn));
  setCaptions(captionsOn);

  // ---------------------------------------------------------------------
  // Live activity summary feed
  // ---------------------------------------------------------------------
  const feed = [];
  let feedSeq = 0;
  let turnRunning = false;

  function shortText(s, n = 64) {
    return String(s || "").split("\n")[0].replace(/\s+/g, " ").trim().slice(0, n);
  }

  function toolLabel(name, input) {
    const n = String(name || "");
    const app = input && input.app ? String(input.app) : "";
    const map = {
      click_text: "Clicking", click: "Clicking", type_text: "Typing", press_key: "Pressing key",
      open_app: app ? "Opening " + app : "Opening app", focus_app: app ? "Switching to " + app : "Switching app",
      scroll: "Scrolling", drag: "Dragging", move_pointer: "Moving pointer",
      screenshot: "Looking at screen", get_ocr: "Reading screen", computer_status: "Checking screen",
      inspect_at: "Inspecting screen", list_windows: "Checking windows", list_apps: "Checking apps",
      wait: "Waiting", delegate_coding: "Starting coding task", coding_status: "Checking coding task",
      coding_cancel: "Cancelling coding task", run_routine: "Running routine", remember: "Remembering",
      recall: "Recalling", forget: "Forgetting", recent_conversation: "Recalling conversation",
    };
    return map[n] || (n ? n.replace(/^ghost[_-]?pointer[_-]?/i, "").replace(/[_-]+/g, " ") : "Working");
  }

  function addFeed(text, state, opts) {
    text = shortText(text, 72);
    if (!text) return null;
    opts = opts || {};
    const now = Date.now();
    if (opts.key) {
      const idx = feed.findIndex((x) => x.key === opts.key);
      if (idx >= 0) {
        feed[idx].text = text;
        feed[idx].state = state;
        feed[idx].at = now;
        renderFeed();
        return feed[idx];
      }
    }
    const item = { id: ++feedSeq, key: opts.key || null, text, state: state || "running", at: now };
    feed.push(item);
    if (feed.length > 6) feed.splice(0, feed.length - 6);
    renderFeed();
    return item;
  }

  function renderFeed() {
    const list = $("stripActivity");
    if (list) {
      list.replaceChildren();
      const shown = feed.slice(-5);
      shown.forEach((item, idx) => {
        const li = document.createElement("li");
        li.className = "strip-feed-item state-" + item.state + (idx < shown.length - 3 ? " old" : "");
        const dot = document.createElement("i");
        dot.setAttribute("aria-hidden", "true");
        const span = document.createElement("span");
        span.textContent = item.text;
        li.append(dot, span);
        list.appendChild(li);
      });
    }
    updateAgentActivity();
  }

  function latestRunning() {
    for (let i = feed.length - 1; i >= 0; i--) {
      if (feed[i].state === "running" || feed[i].state === "error" || feed[i].state === "paused") return feed[i];
    }
    return null;
  }

  function updateAgentActivity() {
    const el = $("agentActivity");
    if (!el) return;
    const label = el.querySelector("span");
    const s = window.MaxLiveState || {};
    let text = "Ready";
    let state = "idle";
    if (document.body.classList.contains("gx-is-stopped")) {
      text = "Stopped"; state = "paused";
    } else if (s.voiceCall && s.active) {
      state = "live";
      text = s.phase === "reconnecting" ? "Reconnecting voice" : (s.phase === "connecting" ? "Connecting voice" : (s.micWanted && s.micOn ? "On voice call" : "Voice call · muted"));
    } else {
      const last = latestRunning();
      if (last && (last.state === "running" || last.state === "paused" || last.state === "error")) {
        text = last.text; state = last.state;
      } else if (feed.length) {
        text = "Completed"; state = "ok";
      }
    }
    if (label) label.textContent = text;
    el.dataset.state = state;
  }

  window.addEventListener("max:live-event", (e) => {
    const msg = e.detail || {};
    const kind = msg.kind;
    if (kind === "sent") {
      turnRunning = true;
      addFeed("Working on your request", "running", { key: "turn" });
    } else if (kind === "user") {
      appendCaption("user", msg);
      addFeed("Listening to you", "running", { key: "listen" });
    } else if (kind === "assistant") {
      appendCaption("assistant", msg);
      addFeed("Max is speaking", "running", { key: "speak" });
    } else if (kind === "tool") {
      const label = toolLabel(msg.name, msg.input);
      const key = "tool:" + (msg.id || msg.name);
      if (msg.status === "error") addFeed(label + " failed", "error", { key });
      else if (msg.status === "success") addFeed(label, "ok", { key });
      else addFeed(label, "running", { key });
      turnRunning = true;
    } else if (kind === "task") {
      const ev = msg.event || "";
      const t = msg.task || {};
      const label = toolLabel(msg.tool || "task", {});
      if (ev === "step_started") addFeed(label, "running", { key: "task:" + (t.id || "") + ":" + (msg.index || 0) });
      else if (ev === "step_done") addFeed(label, "ok", { key: "task:" + (t.id || "") + ":" + (msg.index || 0) });
      else if (ev === "step_failed") addFeed(label + " failed", "error", { key: "task:" + (t.id || "") + ":" + (msg.index || 0) });
      else if (ev === "failed") addFeed("Task failed", "error", { key: "turn" });
      else if (ev === "cancelled") addFeed("Stopped", "paused", { key: "turn" });
    } else if (kind === "coding") {
      const ev = msg.event || "";
      const t = msg.task || {};
      const tid = t.task_id || t.id || "coding";
      if (ev === "coding_started") {
        addFeed("Coding task started", "running", { key: "coding:" + tid });
      } else if (ev === "coding_progress") {
        const item = msg.item || {};
        const label = codingItemLabel(item) || "Coding progress";
        addFeed(label, "running", { key: "coding:" + tid + ":" + (item.at || Date.now()) });
      } else if (ev === "coding_completed") {
        addFeed("Coding task completed", "ok", { key: "coding:" + tid });
        addFeed("Completed", "ok", { key: "turn" });
      } else if (ev === "coding_failed") {
        addFeed("Coding task failed", "error", { key: "coding:" + tid });
      } else if (ev === "coding_cancelled") {
        addFeed("Coding task stopped", "paused", { key: "coding:" + tid });
      }
    } else if (kind === "interrupt") {
      turnRunning = false;
      scheduleCaptionClear(900);
      addFeed("Stopped", "paused", { key: "turn" });
    } else if (kind === "done") {
      if (turnRunning) addFeed("Completed", "ok", { key: "turn" });
      turnRunning = false;
      scheduleCaptionClear(6500);
      updateAgentActivity();
    } else if (kind === "error") {
      addFeed("Failed: " + shortText(msg.text || "error"), "error");
      turnRunning = false;
      updateAgentActivity();
    } else if (kind === "safety") {
      if (msg.event === "stopped") addFeed("Paused by emergency stop", "paused", { key: "safety" });
      else if (msg.event === "resumed") addFeed("Resumed", "ok", { key: "safety" });
    } else if (kind === "link") {
      if (msg.state === "reconnecting") addFeed("Reconnecting…", "paused", { key: "link" });
      else addFeed("Reconnected", "ok", { key: "link" });
    }
  });

  let lastVoiceCall = false;
  window.addEventListener("max:live-state", (e) => {
    const s = e.detail || {};
    if (s.voiceCall && s.active) {
      if (s.phase === "reconnecting") addFeed("Reconnecting voice…", "paused", { key: "call" });
      else if (s.phase === "connecting") addFeed("Connecting voice…", "running", { key: "call" });
      else if (!lastVoiceCall && s.phase === "connected") addFeed("Voice call connected", "ok", { key: "call" });
      if (lastVoiceCall) {
        if (s.micOn && s.micWanted) addFeed("Microphone on", "ok", { key: "mic" });
        else if (s.micWanted === false) addFeed("Microphone muted", "paused", { key: "mic" });
      }
    } else if (lastVoiceCall && s.phase === "ended") {
      addFeed(s.reason === "server" ? "Call ended by server" : "Call ended", "ok", { key: "call" });
      scheduleCaptionClear(2500);
    }
    lastVoiceCall = !!(s.voiceCall && s.active);
    updateStripLive(s);
    updateAgentActivity();
    renderCaption();
  });

  window.addEventListener("max:session-event", (e) => {
    const ev = e.detail || {};
    const type = ev.type || "";
    const d = ev.data && typeof ev.data === "object" ? ev.data : {};
    if (type === "session.execution.started") {
      turnRunning = true;
      addFeed("Working on your request", "running", { key: "turn" });
    } else if (type === "session.text.delta") {
      addFeed("Writing response", "running", { key: "write" });
    } else if (type === "session.tool.input.started" || type === "session.tool.called") {
      const label = toolLabel(d.name, d.input || {});
      addFeed(label, "running", { key: "tool:" + (d.id || d.name) });
      turnRunning = true;
    } else if (type === "session.tool.success") {
      const label = toolLabel(d.name || "", d.input || {});
      addFeed(label, "ok", { key: "tool:" + (d.id || d.name) });
    } else if (type === "session.tool.failed") {
      const label = toolLabel(d.name || "", d.input || {});
      addFeed(label + " failed", "error", { key: "tool:" + (d.id || d.name) });
    } else if (type === "session.execution.succeeded") {
      if (turnRunning) addFeed("Completed", "ok", { key: "turn" });
      turnRunning = false;
    } else if (type === "session.execution.failed") {
      addFeed("Task failed", "error", { key: "turn" });
      turnRunning = false;
    } else if (type === "session.execution.interrupted") {
      addFeed("Stopped", "paused", { key: "turn" });
      turnRunning = false;
    } else if (type === "session.step.failed") {
      addFeed("Step failed", "error");
    } else if (type === "permission.asked") {
      addFeed("Waiting for approval", "paused", { key: "approval" });
    } else if (type === "permission.replied") {
      addFeed("Approval answered", "ok", { key: "approval" });
    } else if (type === "session.idle") {
      updateAgentActivity();
    }
  });

  window.addEventListener("gx:safety", (e) => {
    const s = e.detail || {};
    if (s.stopped) addFeed("Paused by emergency stop", "paused", { key: "safety" });
    else if (s.busy === false) updateAgentActivity();
    updateAgentActivity();
  });
  document.addEventListener("click", (e) => {
    if (e.target.closest("#stripDetails")) {
      if (window.GhostActivity && typeof window.GhostActivity.open === "function") {
        window.GhostActivity.open("activity");
      }
    }
  });

  // Initial load
  loadProject();
  loadSessions();
  renderFeed();
  updateAgentActivity();
})();
