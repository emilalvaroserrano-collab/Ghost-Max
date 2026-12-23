/* Ghost Activity: live screen, approvals, action log and routines.
   Shared by index.html and operator.html. Open with any [data-gx-open="screen|activity|routines"]. */
(() => {
  "use strict";

  const MODES = [
    ["off", "Never ask"],
    ["risky", "Ask if risky"],
    ["all", "Ask every action"],
    ["paused", "Paused"],
  ];

  function h(tag, attrs, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (k === "text") node.textContent = v;
      else node.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return node;
  }

  async function api(path, body) {
    const res = await fetch(path, body === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data = null;
    try { data = await res.json(); } catch (_) {}
    if (!res.ok || (data && data.ok === false)) {
      throw new Error((data && data.error) || `Request failed (${res.status})`);
    }
    return data;
  }

  const fmtTime = (t) => t ? new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  const fmtDate = (t) => t ? new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "never";

  const state = {
    open: false,
    tab: "screen",
    mode: "risky",
    actions: [],
    selected: new Set(),
    routines: [],
    runs: [],
    pending: [],
    editing: null,
    runForm: null,
    saveForm: false,
    fps: "2",
    timers: {},
    baseTitle: document.title,
  };

  // ---------------------------------------------------------------- shell

  const approvals = h("div", { class: "gx-approvals", "aria-live": "assertive" });
  const lightbox = h("div", { class: "gx-lightbox hidden", onclick: () => lightbox.classList.add("hidden") },
    h("img", { alt: "Action screenshot" }));
  const body = h("div", { class: "gx-body" });
  const tabs = h("div", { class: "gx-tabs", role: "tablist" },
    ...[["screen", "Screen"], ["activity", "Activity"], ["routines", "Routines"], ["memory", "Memory"], ["clipboard", "Clipboard"]].map(([id, label]) =>
      h("button", { role: "tab", "data-tab": id, onclick: () => show(id) }, label)));
  const drawer = h("aside", { class: "gx-drawer hidden", "aria-label": "Ghost activity" },
    h("header", { class: "gx-head" },
      h("strong", {}, "Ghost"),
      tabs,
      h("button", { class: "gx-close", "aria-label": "Close", onclick: close }, "×")),
    body);
  document.body.append(drawer, approvals, lightbox);

  function paint(...nodes) {
    const top = body.scrollTop;
    body.replaceChildren(...nodes);
    body.scrollTop = top;
  }

  function zoom(src) {
    lightbox.querySelector("img").src = src;
    lightbox.classList.remove("hidden");
  }

  function open(tab) {
    state.open = true;
    drawer.classList.remove("hidden");
    show(tab || state.tab);
  }

  function close() {
    state.open = false;
    drawer.classList.add("hidden");
    stopScreen();
    clearInterval(state.timers.tab);
  }

  function show(tab) {
    state.tab = tab;
    for (const b of tabs.children) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
    clearInterval(state.timers.tab);
    stopScreen();
    state.editing = null;
    state.runForm = null;
    state.saveForm = false;
    if (tab === "screen") renderScreen();
    if (tab === "activity") {
      refreshActions();
      state.timers.tab = setInterval(refreshActions, 3000);
    }
    if (tab === "routines") {
      refreshRoutines();
      state.timers.tab = setInterval(refreshRoutines, 2500);
    }
    if (tab === "clipboard") {
      refreshClipboard();
      state.timers.tab = setInterval(() => { if (!body.contains(document.activeElement)) refreshClipboard(); }, 3000);
    }
    if (tab === "memory") {
      refreshMemory();
      state.timers.tab = setInterval(() => { if (!body.contains(document.activeElement)) refreshMemory(); }, 4000);
    }
  }

  document.addEventListener("click", (e) => {
    const trigger = e.target.closest("[data-gx-open]");
    if (trigger) {
      e.preventDefault();
      if (state.open && state.tab === trigger.dataset.gxOpen) close();
      else open(trigger.dataset.gxOpen);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!lightbox.classList.contains("hidden")) lightbox.classList.add("hidden");
    else if (state.open) { e.stopImmediatePropagation(); close(); }
  }, true);

  // ---------------------------------------------------------------- screen

  function stopScreen() {
    const img = body.querySelector(".gx-screen img");
    if (img) img.removeAttribute("src");
  }

  function renderScreen() {
    const img = h("img", { alt: "Live Mac screen" });
    const note = h("div", { class: "gx-muted" }, "Connecting…");
    img.onload = () => { note.textContent = "Live · " + state.fps + " fps"; };
    img.onerror = () => { note.textContent = "Screen unavailable. Is Ghost Pointer running?"; };
    const fps = h("select", { "aria-label": "Frames per second", onchange: (e) => { state.fps = e.target.value; renderScreen(); } },
      ...["0.5", "1", "2", "4"].map((v) => h("option", { value: v, selected: v === state.fps }, v + " fps")));
    body.replaceChildren(
      h("div", { class: "gx-screen" }, img),
      h("div", { class: "gx-row" }, note, h("span", { class: "gx-grow" }), fps,
        h("button", { class: "gx-btn", onclick: () => zoom(img.src) }, "Enlarge")));
    img.src = "/api/screen/stream?fps=" + state.fps + "&t=" + Date.now();
  }

  // ---------------------------------------------------------------- activity

  async function setMode(mode) {
    try {
      const res = await api("/api/actions/mode", { mode });
      state.mode = res.mode;
      if (state.tab === "activity") renderActivity();
      pollPending();
    } catch (e) { alert(e.message); }
  }

  function modeBar() {
    return h("div", { class: "gx-modes", role: "radiogroup", "aria-label": "Approval mode" },
      ...MODES.map(([id, label]) => h("button", {
        role: "radio", "aria-checked": String(state.mode === id),
        class: id === "paused" ? "gx-pause" : "", onclick: () => setMode(id),
      }, label)));
  }

  async function refreshActions() {
    try {
      const data = await api("/api/actions?limit=150");
      state.mode = data.mode;
      state.actions = data.actions;
      if (state.tab === "activity" && !state.saveForm) renderActivity();
    } catch (e) {
      if (state.tab === "activity") body.replaceChildren(h("p", { class: "gx-error" }, e.message));
    }
  }

  const replayable = (a) => a.status === "ok" && a.mutating && !a.redacted && a.tool !== "run_routine";

  function actionRow(a) {
    const thumbs = h("div", { class: "gx-thumbs" },
      ...["before", "after"].filter((w) => a[w]).map((w) => {
        const src = `/api/actions/${a.id}/${w}.jpg`;
        return h("button", { class: "gx-thumb", title: w, onclick: () => zoom(src) },
          h("img", { src, alt: w, loading: "lazy" }), h("span", {}, w));
      }));
    const pick = replayable(a) ? h("input", {
      type: "checkbox", "aria-label": "Select for routine", checked: state.selected.has(a.id),
      onchange: (e) => { e.target.checked ? state.selected.add(a.id) : state.selected.delete(a.id); renderActivity(); },
    }) : h("span", { class: "gx-nopick" });
    return h("li", { class: "gx-action gx-" + a.status },
      pick,
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-line" },
          h("span", { class: "gx-summary" }, a.summary),
          a.level === "risky" ? h("span", { class: "gx-badge gx-risky" }, "risky") : null,
          h("span", { class: "gx-badge gx-st-" + a.status }, a.status)),
        h("div", { class: "gx-meta" },
          fmtTime(a.started), " · ", a.source, a.frontmost ? " · " + a.frontmost : "",
          a.decided_by ? " · " + (a.decision || "") + " by " + a.decided_by : ""),
        a.reasons && a.reasons.length ? h("div", { class: "gx-reasons" }, a.reasons.join("; ")) : null,
        a.error ? h("div", { class: "gx-error" }, a.error) : null),
      thumbs);
  }

  // Developer mode: show raw tool names, arguments and results in chat (default: plain language).
  const DEV_KEY = "gx-dev-mode";
  function setDevMode(on) {
    try { localStorage.setItem(DEV_KEY, on ? "1" : "0"); } catch (_) {}
    document.documentElement.classList.toggle("gx-dev", on);
    window.dispatchEvent(new CustomEvent("gx:devmode", { detail: on }));
  }
  try { document.documentElement.classList.toggle("gx-dev", localStorage.getItem(DEV_KEY) === "1"); } catch (_) {}

  const ASK_RESUME_KEY = "gx-ask-resume";
  function askResume() {
    try { return localStorage.getItem(ASK_RESUME_KEY) !== "0"; } catch (_) { return true; }
  }
  function setAskResume(on) {
    try { localStorage.setItem(ASK_RESUME_KEY, on ? "1" : "0"); } catch (_) {}
  }

  function resumeToggle() {
    const box = h("input", { type: "checkbox", onchange: (e) => setAskResume(e.target.checked) });
    box.checked = askResume();
    return h("label", { class: "gx-row gx-muted" }, box, "Ask before resuming Max after a stop");
  }

  function devToggle() {
    const box = h("input", { type: "checkbox", onchange: (e) => setDevMode(e.target.checked) });
    box.checked = document.documentElement.classList.contains("gx-dev");
    return h("label", { class: "gx-row gx-muted" }, box, "Developer mode (show tool names, arguments and raw results)");
  }

  function renderActivity() {
    const list = state.actions.filter((a) => a.mutating || a.status !== "ok");
    const footer = state.selected.size ? h("div", { class: "gx-sticky" },
      h("span", {}, state.selected.size + " selected"),
      h("span", { class: "gx-grow" }),
      h("button", { class: "gx-btn", onclick: () => { state.selected.clear(); renderActivity(); } }, "Clear"),
      h("button", { class: "gx-btn gx-primary", onclick: saveForm }, "Save as routine")) : null;
    paint(
      modeBar(),
      devToggle(),
      resumeToggle(),
      h("p", { class: "gx-muted" }, "Desktop actions from chat, voice and routines, with screenshots before and after. Tick actions to turn them into a routine."),
      list.length ? h("ul", { class: "gx-list" }, ...list.map(actionRow)) : h("p", { class: "gx-muted" }, "No actions yet."),
      footer);
  }

  function saveForm() {
    state.saveForm = true;
    const chosen = state.actions.filter((a) => state.selected.has(a.id)).sort((x, y) => x.started - y.started);
    const name = h("input", { placeholder: "Routine name", required: true, maxlength: 80 });
    const desc = h("input", { placeholder: "What it does (optional)", maxlength: 400 });
    const params = h("div", { class: "gx-params" });
    const addParam = () => params.append(h("div", { class: "gx-row" },
      h("input", { placeholder: "Value in the steps, e.g. March", class: "gx-lit" }),
      "→",
      h("input", { placeholder: "param name, e.g. month", class: "gx-pname", pattern: "[A-Za-z_][A-Za-z0-9_]*" })));
    addParam();
    const err = h("p", { class: "gx-error" });
    const form = h("form", {
      class: "gx-form",
      onsubmit: async (e) => {
        e.preventDefault();
        const map = {};
        for (const row of params.children) {
          const lit = row.querySelector(".gx-lit").value;
          const pname = row.querySelector(".gx-pname").value.trim();
          if (lit && pname) map[lit] = pname;
        }
        try {
          await api("/api/routines/from-actions", {
            name: name.value.trim(), description: desc.value.trim(),
            action_ids: chosen.map((a) => a.id), params: map,
          });
          state.selected.clear();
          show("routines");
        } catch (e2) { err.textContent = e2.message; }
      },
    },
      h("h3", {}, "Save " + chosen.length + " actions as a routine"),
      h("ol", { class: "gx-steps" }, ...chosen.map((a) => h("li", {}, a.summary))),
      name, desc,
      h("div", { class: "gx-muted" }, "Parameters: replace a value with a {placeholder} you fill in at run time."),
      params,
      h("button", { type: "button", class: "gx-btn", onclick: addParam }, "+ Parameter"),
      err,
      h("div", { class: "gx-row" },
        h("span", { class: "gx-grow" }),
        h("button", { type: "button", class: "gx-btn", onclick: () => { state.saveForm = false; renderActivity(); } }, "Cancel"),
        h("button", { class: "gx-btn gx-primary" }, "Save routine")));
    body.replaceChildren(form);
    name.focus();
  }

  // ---------------------------------------------------------------- routines

  async function refreshRoutines() {
    if (state.editing || state.runForm) return;
    try {
      const data = await api("/api/routines");
      state.routines = data.routines;
      state.runs = data.runs;
      if (state.tab === "routines") renderRoutines();
    } catch (e) {
      if (state.tab === "routines") body.replaceChildren(h("p", { class: "gx-error" }, e.message));
    }
  }

  function scheduleText(s, runs) {
    if (!s) return "manual";
    const hm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    let text = s.type === "interval" ? "every " + s.minutes + " min"
      : "daily " + s.time + (Array.isArray(s.days) ? " (" + s.days.map((d) => "MTWTFSS"[d]).join("") + ")" : "");
    if (s.start && s.start * 1000 > Date.now()) text += " from " + hm(s.start);
    if (s.until) text += " until " + hm(s.until);
    if (s.max_runs) text += " · max " + s.max_runs;
    if (runs) text += " · " + runs + " run" + (runs === 1 ? "" : "s");
    return s.finished ? text + " · finished" : text;
  }

  async function routineAction(path, body) {
    try { await api(path, body); refreshRoutines(); } catch (e) { alert(e.message); }
  }

  async function startRun(r, params) {
    try {
      await api("/api/routines/run", { ref: r.id, params });
      state.runForm = null;
      refreshRoutines();
    } catch (e) { alert(e.message); }
  }

  function runRoutine(r) {
    if (!(r.params || []).length) return startRun(r, {});
    state.runForm = r.id;
    const inputs = r.params.map((p) => h("label", {}, p.name, h("input", { name: p.name, value: p.default || "" })));
    body.replaceChildren(h("form", {
      class: "gx-form",
      onsubmit: (e) => {
        e.preventDefault();
        const values = {};
        for (const input of e.target.querySelectorAll("input")) values[input.name] = input.value;
        startRun(r, values);
      },
    },
      h("h3", {}, "Run " + r.name), ...inputs,
      h("div", { class: "gx-row" }, h("span", { class: "gx-grow" }),
        h("button", { type: "button", class: "gx-btn", onclick: () => { state.runForm = null; refreshRoutines(); } }, "Cancel"),
        h("button", { class: "gx-btn gx-primary" }, "Run"))));
  }

  function editRoutine(r) {
    state.editing = r ? r.id : "new";
    const draft = r ? { id: r.id, name: r.name, description: r.description, params: r.params, steps: r.steps, schedule: r.schedule }
      : { name: "", description: "", params: [], steps: [{ tool: "open_app", args: { app: "Safari" } }, { tool: "click_text", args: { text: "Address" }, expect: "" }], schedule: null };
    const area = h("textarea", { class: "gx-json", spellcheck: "false", rows: 18 });
    area.value = JSON.stringify(draft, null, 2);
    const err = h("p", { class: "gx-error" });
    body.replaceChildren(h("form", {
      class: "gx-form",
      onsubmit: async (e) => {
        e.preventDefault();
        try {
          const routine = JSON.parse(area.value);
          await api("/api/routines/save", { routine });
          state.editing = null;
          refreshRoutines();
        } catch (e2) { err.textContent = e2.message; }
      },
    },
      h("h3", {}, r ? "Edit " + r.name : "New routine"),
      h("div", { class: "gx-muted" },
        "Steps use the agent tools (click_text, type_text, press_key, open_app, scroll, wait…). ",
        "\"expect\": text that must appear on screen after the step. \"timeout\": seconds to wait (default 8). ",
        "Schedule: {\"type\":\"daily\",\"time\":\"09:00\",\"days\":[0,1,2,3,4]} or {\"type\":\"interval\",\"minutes\":2,\"for_minutes\":60}. ",
        "Optional: \"max_runs\", \"start_in_minutes\". Or just ask Ghost: \"every 2 minutes open VS Code, wait 5 seconds, close it, for an hour\"."),
      area, err,
      h("div", { class: "gx-row" }, h("span", { class: "gx-grow" }),
        h("button", { type: "button", class: "gx-btn", onclick: () => { state.editing = null; refreshRoutines(); } }, "Cancel"),
        h("button", { class: "gx-btn gx-primary" }, "Save"))));
  }

  async function deleteRoutine(r) {
    if (!confirm("Delete routine " + r.name + "?")) return;
    try { await api("/api/routines/delete", { id: r.id }); refreshRoutines(); } catch (e) { alert(e.message); }
  }

  function renderRoutines() {
    const running = state.runs.filter((x) => x.status === "running");
    const rows = state.routines.map((r) => h("li", { class: "gx-routine" },
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-line" }, h("strong", {}, r.name),
          h("span", { class: "gx-badge" }, (r.steps || []).length + " steps"),
          h("span", { class: "gx-badge" + (r.schedule && !r.schedule.finished ? " gx-st-running" : "") },
            scheduleText(r.schedule, r.scheduled_runs)),
          r.trusted ? h("span", { class: "gx-badge", title: "Steps run without approval prompts" }, "trusted") : null),
        r.description ? h("div", { class: "gx-meta" }, r.description) : null,
        h("div", { class: "gx-meta" }, "Last run: ", fmtDate(r.last_run), r.last_status ? " · " + r.last_status : "")),
      h("div", { class: "gx-actions" },
        h("button", { class: "gx-btn gx-primary", disabled: running.length > 0, onclick: () => runRoutine(r) }, "Run"),
        r.schedule && !r.schedule.finished ? h("button", { class: "gx-btn",
          onclick: () => routineAction("/api/routines/stop-schedule", { ref: r.id }) }, "Stop schedule") : null,
        h("button", { class: "gx-btn", title: r.trusted ? "Ask before risky steps again" : "Run steps without approval prompts",
          onclick: () => routineAction("/api/routines/trust", { id: r.id, trusted: !r.trusted }) }, r.trusted ? "Untrust" : "Trust"),
        h("button", { class: "gx-btn", onclick: () => editRoutine(r) }, "Edit"),
        h("button",{class:"gx-btn",onclick:async()=>{if(!confirm("Export this saved workflow as an OpenCode skill? It will not run automatically."))return;try{const result=await api("/api/routines/export-skill",{id:r.id});alert(result.name+" exported. Reload OpenCode config if needed.")}catch(e){alert(e.message)}}},"Export skill"),
        h("button", { class: "gx-btn", onclick: () => deleteRoutine(r) }, "Delete"))));
    const runs = state.runs.slice(0, 8).map((x) => h("li", { class: "gx-action gx-" + x.status },
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-line" }, h("span", { class: "gx-summary" }, x.name),
          h("span", { class: "gx-badge gx-st-" + x.status }, x.status)),
        h("div", { class: "gx-meta" }, fmtTime(x.started), " · ", x.source, " · step ", x.step, "/", x.total),
        x.error ? h("div", { class: "gx-error" }, x.error) : null),
      x.status === "running" ? h("button", { class: "gx-btn", onclick: () => api("/api/routines/cancel", { run_id: x.id }).then(refreshRoutines) }, "Stop") : null));
    paint(
      h("div", { class: "gx-row" },
        h("p", { class: "gx-muted gx-grow" }, "Replay saved tasks. Every step is approval-gated and checked on screen. Agents can run these too."),
        h("button", { class: "gx-btn", onclick: () => editRoutine(null) }, "New")),
      rows.length ? h("ul", { class: "gx-list" }, ...rows)
        : h("p", { class: "gx-muted" }, "No routines yet. In Activity, tick actions that worked and choose Save as routine."),
      runs.length ? h("h3", {}, "Recent runs") : null,
      runs.length ? h("ul", { class: "gx-list" }, ...runs) : null);
  }

  // ---------------------------------------------------------------- clipboard

  const revealed = new Set();

  async function copyToDevice(text, btn) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (_) {
      const t = h("textarea", { style: "position:fixed;opacity:0" });
      t.value = text;
      document.body.append(t);
      t.select();
      document.execCommand("copy");
      t.remove();
    }
    if (btn) {
      const old = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => { btn.textContent = old; }, 1200);
    }
  }

  async function refreshClipboard() {
    try {
      const data = await api("/api/clipboard");
      if (state.tab === "clipboard") renderClipboard(data);
    } catch (e) {
      if (state.tab === "clipboard") body.replaceChildren(h("p", { class: "gx-error" }, e.message));
    }
  }

  function clipText(entry) {
    if (entry.sensitive && !revealed.has(entry.id || "current")) return "•••• hidden (looks like a password or key) ••••";
    return entry.text.length > 600 ? entry.text.slice(0, 600) + "…" : entry.text;
  }

  function renderClipboard(data) {
    const cur = data.current || {};
    const send = h("textarea", { class: "gx-json gx-clip-input", rows: 3, placeholder: "Text to put on the Mac clipboard" });
    const err = h("p", { class: "gx-error" });
    const currentCard = cur.error ? h("p", { class: "gx-error" }, cur.error) : h("div", { class: "gx-action gx-clip" },
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-meta" }, "Mac clipboard now · ", (cur.chars || 0) + " chars", cur.truncated ? " (truncated)" : ""),
        h("div", { class: "gx-turn gx-clip-text" }, cur.text ? clipText(Object.assign({ id: "current" }, cur)) : "(empty)")),
      h("div", { class: "gx-actions" },
        cur.sensitive ? h("button", { class: "gx-btn", onclick: () => { revealed.add("current"); refreshClipboard(); } }, "Show") : null,
        h("button", { class: "gx-btn gx-primary", disabled: !cur.text,
          onclick: (e) => copyToDevice(cur.text || "", e.currentTarget) }, "Copy to this device")));
    const history = data.history.map((x) => h("li", { class: "gx-action gx-clip" },
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-meta" }, fmtTime(x.ts), " · ", x.source === "mac" ? "copied on Mac" : "sent from " + x.source,
          " · ", x.chars, " chars"),
        h("div", { class: "gx-turn gx-clip-text" }, clipText(x))),
      h("div", { class: "gx-actions" },
        x.sensitive && !revealed.has(x.id) ? h("button", { class: "gx-btn", onclick: () => { revealed.add(x.id); refreshClipboard(); } }, "Show") : null,
        h("button", { class: "gx-btn", onclick: (e) => copyToDevice(x.text, e.currentTarget) }, "Copy here"),
        h("button", { class: "gx-btn", onclick: () => api("/api/clipboard/restore", { id: x.id }).then(refreshClipboard) }, "To Mac"),
        h("button", { class: "gx-btn", "aria-label": "Delete", onclick: () => api("/api/clipboard/delete", { id: x.id }).then(refreshClipboard) }, "✕"))));
    paint(
      h("h3", {}, "Clipboard"),
      currentCard,
      h("form", {
        class: "gx-form",
        onsubmit: async (e) => {
          e.preventDefault();
          if (!send.value) return;
          try {
            await api("/api/clipboard/set", { text: send.value });
            send.value = "";
            refreshClipboard();
          } catch (e2) { err.textContent = e2.message; }
        },
      },
        send, err,
        h("div", { class: "gx-row" },
          h("button", {
            type: "button", class: "gx-btn",
            onclick: async () => {
              try { send.value = await navigator.clipboard.readText(); } catch (_) { err.textContent = "This browser blocked clipboard access; paste with a long-press instead."; }
            },
          }, "Paste from this device"),
          h("span", { class: "gx-grow" }),
          h("button", { class: "gx-btn gx-primary" }, "Send to Mac clipboard"))),
      h("div", { class: "gx-row" },
        h("h3", { class: "gx-grow" }, "History"),
        data.history.length ? h("button", { class: "gx-btn", onclick: () => api("/api/clipboard/clear", {}).then(refreshClipboard) }, "Clear") : null),
      h("p", { class: "gx-muted" }, "Recent clipboard text from the Mac and your devices. Kept in memory only, never saved to disk."),
      history.length ? h("ul", { class: "gx-list" }, ...history) : h("p", { class: "gx-muted" }, "Nothing yet."));
  }

  // ---------------------------------------------------------------- memory

  async function refreshMemory() {
    try {
      const data = await api("/api/memory");
      if (state.tab === "memory") renderMemory(data);
    } catch (e) {
      if (state.tab === "memory") body.replaceChildren(h("p", { class: "gx-error" }, e.message));
    }
  }

  function renderMemory(data) {
    const input = h("input", { placeholder: "e.g. I use Safari for banking", maxlength: 500, "aria-label": "New memory" });
    const err = h("p", { class: "gx-error" });
    const add = h("form", {
      class: "gx-row",
      onsubmit: async (e) => {
        e.preventDefault();
        if (!input.value.trim()) return;
        try {
          await api("/api/memory/remember", { text: input.value, source: "user" });
          input.value = "";
          refreshMemory();
        } catch (e2) { err.textContent = e2.message; }
      },
    }, h("div", { class: "gx-grow gx-form" }, input), h("button", { class: "gx-btn gx-primary" }, "Remember"));
    const facts = data.facts.map((f) => h("li", { class: "gx-action" },
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-summary" }, f.text),
        h("div", { class: "gx-meta" }, fmtDate(f.updated), " · ", f.source || "agent",
          (f.tags || []).length ? " · " + f.tags.join(", ") : "")),
      h("button", {class:"gx-btn",onclick:()=>{const edit=h("textarea",{rows:3,maxlength:500});edit.value=f.text;
        body.replaceChildren(h("form",{class:"gx-form",onsubmit:async e=>{e.preventDefault();try{await api("/api/memory/edit",{id:f.id,text:edit.value});refreshMemory()}catch(ex){alert(ex.message)}}},h("h3",{},"Edit memory"),edit,h("div",{class:"gx-row"},h("button",{type:"button",class:"gx-btn",onclick:refreshMemory},"Cancel"),h("button",{type:"submit",class:"gx-btn gx-primary"},"Save correction"))));edit.focus();}},"Edit"),
      h("button", {
        class: "gx-btn",
        onclick: async () => { await api("/api/memory/forget", { id: f.id }).catch(() => {}); refreshMemory(); },
      }, "Forget")));
    const turns = data.recent.slice().reverse().map((t) => h("li", { class: "gx-action" },
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-line" },
          h("span", { class: "gx-badge" }, t.channel === "gemini-live" ? "voice" : "chat"),
          h("strong", {}, t.role === "user" ? "You" : "Ghost"),
          h("span", { class: "gx-meta" }, fmtTime(t.ts))),
        h("div", { class: "gx-meta gx-turn" }, t.text))));
    paint(
      h("h3", {}, "Long-term memory"),
      h("p", { class: "gx-muted" }, "Facts Ghost keeps across sessions, shared by chat and voice. Agents add them when you say \"remember…\". Passwords and keys are refused."),
      add, err,
      facts.length ? h("ul", { class: "gx-list" }, ...facts) : h("p", { class: "gx-muted" }, "Nothing saved yet."),
      h("div", { class: "gx-row" },
        h("h3", { class: "gx-grow" }, "Recent conversation (short-term)"),
        h("button", {
          class: "gx-btn",
          onclick: async () => {
            if (!confirm("Clear Ghost's recent conversation memory?")) return;
            await api("/api/memory/clear-recent", {}).catch(() => {});
            refreshMemory();
          },
        }, "Clear")),
      h("p", { class: "gx-muted" }, "The last 48 hours of chat and voice. Each side sees what you did in the other."),
      turns.length ? h("ul", { class: "gx-list" }, ...turns) : h("p", { class: "gx-muted" }, "No recent conversation."));
  }

  // ---------------------------------------------------------------- approvals

  async function decide(id, approve) {
    try { await api("/api/actions/decide", { id, approve }); } catch (_) {}
    pollPending();
  }

  function renderApprovals() {
    const now = Date.now() / 1000;
    approvals.replaceChildren(...state.pending.map((a) => h("div", { class: "gx-approval", role: "alertdialog", "aria-label": "Approve action" },
      a.before ? h("button", { class: "gx-thumb", onclick: () => zoom(`/api/actions/${a.id}/before.jpg`) },
        h("img", { src: `/api/actions/${a.id}/before.jpg`, alt: "Screen before" })) : null,
      h("div", { class: "gx-grow" },
        h("div", { class: "gx-kicker" }, "Approve this action?"),
        h("div", { class: "gx-summary" }, a.summary),
        h("div", { class: "gx-meta" }, a.source, a.frontmost ? " · in " + a.frontmost : "",
          a.expires ? " · " + Math.max(0, Math.round(a.expires - now)) + "s left" : ""),
        a.reasons && a.reasons.length ? h("div", { class: "gx-reasons" }, a.reasons.join("; ")) : null,
        h("div", { class: "gx-row" },
          h("button", { class: "gx-btn", onclick: () => decide(a.id, false) }, "Deny"),
          h("button", { class: "gx-btn gx-primary", onclick: () => decide(a.id, true) }, "Approve"))))));
    document.title = state.pending.length ? `(${state.pending.length}) Approval needed · ${state.baseTitle}` : state.baseTitle;
  }

  async function pollPending() {
    clearTimeout(state.timers.pending);
    try {
      const data = await api("/api/actions/pending");
      state.pending = data.pending;
      if (data.mode !== state.mode) {
        state.mode = data.mode;
        if (state.open && state.tab === "activity" && !state.saveForm) renderActivity();
      }
      renderApprovals();
      document.querySelectorAll("[data-gx-mode]").forEach((n) => { n.dataset.gxMode = state.mode; });
    } catch (_) {}
    state.timers.pending = setTimeout(pollPending, document.hidden ? 4000 : 1200);
  }

  // ---------------------------------------------------------------- emergency stop
  // Always on screen, on both pages. Stop asks for confirmation, then ends every action at once
  // (typing stops mid-way), cancels every queued task and blocks the mouse and keyboard. When
  // stopped, the same button becomes "Resume Max" (also confirmed) and nothing restarts by itself.
  // No persistent banner is shown. Escape in this page stops too; ghostd catches Escape in every other app.

  const safety = { stopped: false, busy: false, lastStop: "" };
  const stopBtn = h("button", { type: "button", class: "gx-estop", title: "Stop Max now (Esc)",
    "aria-label": "Emergency stop: stop Max now", "aria-haspopup": "dialog", onclick: () => askStop() },
    h("span", { class: "gx-estop-dot", "aria-hidden": "true" }), h("span", { class: "gx-estop-label" }, "Stop"));
  // The dialog drives both actions. The confirm button has focus, so Stop then Enter stops; Escape
  // (an instant stop while Max is working) confirms too. Cancel keeps everything as it is.
  const confirmTitle = h("h2", { id: "gx-confirm-title" }, "Stop Max?");
  const confirmText = h("p", { id: "gx-confirm-text" }, "");
  const confirmBtn = h("button", { type: "submit", value: "stop", class: "gx-btn gx-danger" }, "Stop now");
  // "Don't show this again" (Resume only): later Resume Max clicks resume at once. Turn it back on in Activity.
  const dontAskBox = h("input", { type: "checkbox", id: "gx-confirm-dontask" });
  const dontAsk = h("label", { class: "gx-confirm-dontask", for: "gx-confirm-dontask" }, dontAskBox, "Don't show this again");
  const confirmDlg = h("dialog", { class: "gx-confirm", "aria-labelledby": "gx-confirm-title",
    "aria-describedby": "gx-confirm-text" },
    h("form", { method: "dialog" },
      confirmTitle, confirmText, dontAsk,
      h("div", { class: "gx-row gx-confirm-actions" },
        // type=button: Enter (even with the checkbox focused) submits the confirm button, never Cancel.
        h("button", { type: "button", class: "gx-btn", onclick: () => confirmDlg.close("cancel") }, "Cancel"),
        confirmBtn)));
  confirmDlg.addEventListener("close", () => {
    if (confirmDlg.returnValue === "stop") emergencyStop("stop button");
    else if (confirmDlg.returnValue === "resume") {
      if (dontAskBox.checked) setAskResume(false);
      resumeMax();
    }
    stopBtn.focus({ preventScroll: true });
  });
  confirmDlg.addEventListener("cancel", (e) => {  // Escape inside the dialog
    if (safety.busy && !safety.stopped) { e.preventDefault(); confirmDlg.close("stop"); }
  });
  confirmDlg.addEventListener("click", (e) => { if (e.target === confirmDlg) confirmDlg.close("cancel"); });
  // A page can host the button in its own layout (e.g. a header) with [data-gx-estop-slot]; otherwise it floats.
  (document.querySelector("[data-gx-estop-slot]") || document.body).append(stopBtn);
  document.body.append(confirmDlg);

  function askStop() {
    if (safety.stopped) {
      if (!askResume() || typeof confirmDlg.showModal !== "function") return resumeMax();
      if (confirmDlg.open) return;
      dontAsk.hidden = false;
      dontAskBox.checked = false;
      confirmTitle.textContent = "Resume Max?";
      confirmText.textContent = "The mouse and keyboard become available to Max again. Tasks that were cancelled "
        + "do not restart." + (safety.lastStop ? " Stopped: " + safety.lastStop + "." : "");
      confirmBtn.value = "resume";
      confirmBtn.textContent = "Resume Max";
      confirmBtn.className = "gx-btn gx-primary";
    } else {
      if (typeof confirmDlg.showModal !== "function") return emergencyStop("stop button");
      if (confirmDlg.open) return;
      dontAsk.hidden = true;
      confirmTitle.textContent = "Stop Max?";
      confirmText.textContent = "This stops everything at once: mouse and keyboard input, voice tasks, routines, "
        + "chat turns, MAX tasks and the terminal commands MAX started. Nothing restarts until you resume Max.";
      confirmBtn.value = "stop";
      confirmBtn.textContent = "Stop now";
      confirmBtn.className = "gx-btn gx-danger";
    }
    confirmDlg.returnValue = "";
    confirmDlg.showModal();
    confirmBtn.focus();
  }

  async function emergencyStop(detail) {
    if (confirmDlg.open) confirmDlg.close("done");
    stopBtn.classList.add("gx-estop-on");
    try {
      applySafety(await api("/api/safety/stop", { detail }));
    } catch (e) {
      alert("Stop request failed: " + e.message);
    }
    window.dispatchEvent(new CustomEvent("gx:estop"));
  }

  async function resumeMax(btn) {
    if (btn) btn.disabled = true;
    try { applySafety(await api("/api/safety/resume", {})); }
    catch (_) { if (btn) btn.disabled = false; }
  }

  function applySafety(s) {
    safety.stopped = !!s.stopped;
    safety.busy = !!s.busy;
    safety.lastStop = stopSummary(s.last_stop);
    window.dispatchEvent(new CustomEvent("max:desktop-activity",{detail:{busy:!!s.busy,stopped:!!s.stopped,running:s.running||null}}));
    stopBtn.classList.toggle("gx-estop-on", safety.stopped);
    stopBtn.classList.toggle("gx-estop-busy", safety.busy && !safety.stopped);
    stopBtn.querySelector(".gx-estop-label").textContent = safety.stopped ? "Resume Max" : "Stop";
    const m = s.monitor || {};
    stopBtn.title = safety.stopped ? "Max is stopped — resume Max"
      : !s.daemon_ok ? "Stop Max now (Ghost Pointer is not reachable: no input can run)"
      : m.tap === "none" ? "Stop Max now (Esc). Note: Ghost Pointer cannot watch for your mouse/keyboard; grant it Input Monitoring."
      : "Stop Max now (Esc)";
    stopBtn.setAttribute("aria-label", safety.stopped ? "Max is stopped. Resume Max"
      : "Emergency stop: stop Max now");
    document.body.classList.toggle("gx-is-stopped", safety.stopped);
    document.querySelectorAll("[data-gx-call-stop]").forEach((b) => {
      b.classList.toggle("call-stop-stopped", safety.stopped);
      b.classList.toggle("call-stop-busy", safety.busy && !safety.stopped);
      b.setAttribute("aria-label", safety.stopped ? "Max is stopped. Resume Max" : "Emergency stop: stop Max now");
      b.title = safety.stopped ? "Max is stopped — resume Max" : "Stop Max now (Esc)";
      const lab = b.querySelector(".call-stop-label");
      if (lab) lab.textContent = safety.stopped ? "Resume" : "Stop";
    });
    window.dispatchEvent(new CustomEvent("gx:safety", { detail: { ...safety } }));
    if (confirmDlg.open) {  // state changed elsewhere while the dialog was open
      if (confirmBtn.value === "stop" && safety.stopped) confirmDlg.close("done");
      else if (confirmBtn.value === "resume" && !safety.stopped) confirmDlg.close("done");
    }
  }

  function stopSummary(list) {
    const n = { tasks: 0, routines: 0, approvals_denied: 0, chats: 0, max_tasks: 0, terminal_commands: 0 };
    for (const c of list || []) for (const k of Object.keys(n)) {
      const v = c && c[k];
      n[k] += Array.isArray(v) ? v.length : (typeof v === "number" ? v : 0);
    }
    const plural = (k, one, many) => n[k] ? n[k] + " " + (n[k] === 1 ? one : many) : null;
    return [plural("tasks", "voice task", "voice tasks"), plural("routines", "routine", "routines"),
      plural("chats", "chat turn", "chat turns"), plural("max_tasks", "MAX task", "MAX tasks"),
      plural("terminal_commands", "terminal command", "terminal commands"),
      plural("approvals_denied", "pending approval", "pending approvals")].filter(Boolean).join(" · ");
  }

  async function pollSafety() {
    clearTimeout(state.timers.safety);
    try { applySafety(await api("/api/safety")); } catch (_) {}
    state.timers.safety = setTimeout(pollSafety, document.hidden ? 3000 : 700);
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.repeat && safety.busy && !safety.stopped) emergencyStop("Escape in Ghost");
  }, true);

  document.addEventListener("visibilitychange", () => { if (!document.hidden) { pollPending(); pollSafety(); } });
  window.GhostActivity = { open, close, stop: emergencyStop, askStop };
  pollPending();
  pollSafety();
})();
