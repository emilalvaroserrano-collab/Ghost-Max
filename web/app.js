/* Max — Mac Operator front-end */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const STORE_MODEL = "ghost.model.v2";
  const STORE_MODE = "ghost.mode.v1";
  const liveModel = {providerID:"gemini-live", modelID:"gemini-live-1", name:"Gemini Live", provider:"Google · pick model in the live bar", tools:true, vision:true, audio:true, variants:[]};
  const isLive = () => state.mode === "live";
  const STORE_SESSION = "ghost.session.v1";

  const state = {
    mode: (() => { try { return localStorage.getItem(STORE_MODE) === "text" ? "text" : "live"; } catch (_) { return "live"; } })(),
    models: [],
    capabilityResults: [],
    model: null,
    defaultModel: null,
    recommended: null,
    recent: [],
    session: null,
    sessionID: null,
    items: [],
    busy: false,
    status: null,
    pendingModel: null,
    pendingVariant: null,
    recording: false,
    recorder: null,
    chunks: [],
    stream: null,
    openingMic: false,
    recordStart: 0,
    recordTimer: null,
    eventSource: null,
    eventOpenedOnce: false,
    peekTimer: null,
    statusTimer: null,
    pollTimer: null,
    lastEvent: 0,
    renderQueued: false,
    warnedMax: false,
    warnedOC: false,
    warnedAgent: false,
    lastToast: { text: "", at: 0 },
    statusBusy: false,
    transcribing: false,
  };

  const MAX_ORB_AVATAR = `<img class="max-chat-orb" src="/icon.svg?v=amber-motion" alt="" aria-hidden="true">`;

  // -----------------------------------------------------------------------
  // Utilities
  // -----------------------------------------------------------------------

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function shortToolName(name) {
    const s = String(name || "");
    for (const p of ["ghost-pointer_", "ghost_pointer_"]) {
      if (s.startsWith(p)) return s.slice(p.length);
    }
    return s;
  }

  function formatContext(n) {
    if (!n || n < 0) return "—";
    if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 === 0 ? 0 : 1) + "M";
    if (n >= 1000) return Math.round(n / 1000) + "K";
    return String(n);
  }

  function modelInfo(ref) {
    if (!ref) return null;
    return state.models.find((m) => m.providerID === ref.providerID && m.modelID === ref.id) || null;
  }

  function refOf(model) {
    if (!model) return null;
    const ref = { providerID: model.providerID, id: model.modelID };
    if (model.variant) ref.variant = model.variant;
    return ref;
  }

  function normalizeRef(ref) {
    if (!ref || !ref.providerID || (!ref.id && !ref.modelID)) return null;
    const out = { providerID: ref.providerID, id: ref.id || ref.modelID };
    if (ref.variant) out.variant = ref.variant;
    return out;
  }

  function toast(text, kind = "info", ms = 4500) {
    const now = Date.now();
    if (state.lastToast.text === text && now - state.lastToast.at < 1800) return;
    state.lastToast = { text, at: now };
    const n = el("div", "toast " + (kind === "info" ? "" : kind), text);
    n.addEventListener("click", () => n.remove());
    $("toasts").appendChild(n);
    setTimeout(() => n.remove(), ms);
  }

  async function api(path, opts = {}) {
    const init = { method: opts.method || "GET", headers: {} };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = opts.body;
    }
    const res = await fetch(path, init);
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    if (!res.ok || (data && data.ok === false)) {
      const msg = (data && (data.error || data.message)) || `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return data || {};
  }

  function nearBottom() {
    const c = $("chat");
    return c.scrollHeight - c.scrollTop - c.clientHeight < 140;
  }

  function scrollToBottom() {
    const c = $("chat");
    c.scrollTop = c.scrollHeight;
  }

  // -----------------------------------------------------------------------
  // Startup
  // -----------------------------------------------------------------------

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    init().catch((e) => {
      console.error(e);
      toast("Startup error: " + e.message, "error", 8000);
    });
  });

  let live, fragment;
  let reconcilePending = false;
  let eventRevision = 0;
  function liveEvent(msg) {
    window.dispatchEvent(new CustomEvent("max:live-event", { detail: msg }));
    if (msg.kind === "done" || msg.kind === "interrupt") {
      fragment = null;
      setBusy(false);
    } else if (msg.kind === "sent") {
      state.items.push({kind:"user", text:msg.text});
      if(msg.tool||msg.tools?.length)window.MaxPluginCompose?.clear();
      fragment = null;
      if ($("input").value.trim() === msg.text) $("input").value = "";
      resizeInput();
      setBusy(true);
    } else if (msg.kind === "error") {
      addNotice("error",msg.text);
      setBusy(false);
    } else if (msg.kind === "tool") {
      fragment = null;
      const {kind, id, name, ...patch} = msg;
      upsertTool(id, name, patch);
      setBusy(true);
    } else if (["user","assistant"].includes(msg.kind)) {
      if (fragment?.kind !== msg.kind) {
        fragment = {kind:msg.kind,text:""};
        state.items.push(fragment);
      }
      fragment.text += msg.text;
      setBusy(true);
    }
    scheduleRender();
  }

  async function init() {
    live = window.MaxLive(liveEvent);
    api("/api/live").then(info => $("liveKey").classList.toggle("hidden", info.configured)).catch(()=>{});
    state.models = [];
    updateComposerState();
    resizeInput();
    await refreshStatus();
    try {
      await loadModels();
    } catch (e) {
      toast("Could not load models: " + e.message, "error", 7000);
    }
    await restoreModel();
    if (!isLive()) await restoreSession();
    connectEvents();
    state.statusTimer = setInterval(() => { refreshStatus(); refreshOperatorModel().catch(()=>{}); }, 15000);
    state.pollTimer = setInterval(() => {
      if (state.busy && Date.now() - state.lastEvent > 6000) {
        reconcileMessages(true).catch(() => {});
      }
    }, 4000);
    $("input").focus();
  }

  // -----------------------------------------------------------------------
  // Status
  // -----------------------------------------------------------------------

  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      state.status = s;
      updateStatusUI(s);
    } catch (e) {
      state.status = null;
      setDot("ghostDot", "offline");
      setDot("ocDot", "offline");
      setDot("mcpDot", "offline");
      setDot("agentDot", "offline");
      $("ghostStatus").textContent = "unknown";
      $("ocStatus").textContent = "unknown";
      $("mcpStatus").textContent = "unknown";
      $("agentStatus").textContent = "unknown";
      if (!state.warnedOC) {
        state.warnedOC = true;
        toast("Backend is not responding. Is the Max Operator server running?", "error", 7000);
      }
    }
  }

  function setDot(id, cls) {
    const n = $(id);
    if (!n) return;
    n.className = "dot" + (cls ? " " + cls : "");
  }

  function setStatusText(id, text, cls) {
    const n = $(id);
    if (!n) return;
    n.textContent = text;
    n.className = "status-value" + (cls ? " " + cls : "");
  }

  function updateStatusUI(s) {
    const ghost = s.ghost || {};
    const oc = s.opencode || {};
    const mcp = s.mcp || {};
    const agent = s.agent || {};

    setDot("ghostDot", ghost.online ? "online" : "offline");
    setStatusText("ghostStatus", ghost.online ? "online" : "offline", ghost.online ? "online" : "offline");

    setDot("ocDot", oc.online ? "online" : "offline");
    setStatusText("ocStatus", oc.online ? ("v" + (oc.version || "?")) : "offline", oc.online ? "online" : "offline");

    const mcpOk = String(mcp.status || "").toLowerCase() === "connected";
    setDot("mcpDot", mcpOk ? "online" : (oc.online ? "warn" : "offline"));
    setStatusText("mcpStatus", mcp.status || "unknown", mcpOk ? "online" : (oc.online ? "warn" : "offline"));

    setDot("agentDot", agent.available ? "online" : "offline");
    setStatusText("agentStatus", agent.available ? "ready" : "missing", agent.available ? "online" : "offline");

    if (!ghost.online && !state.warnedMax) {
      state.warnedMax = true;
      toast("Max Pointer is offline. Click its status row to start it.", "warn", 7000);
    }
    if (ghost.online) state.warnedMax = false;

    if (!oc.online && !state.warnedOC) {
      state.warnedOC = true;
      toast("OpenCode is offline. Click its status row to start the service.", "warn", 7000);
    }
    if (oc.online) state.warnedOC = false;

    if (oc.online && !agent.available && !state.warnedAgent) {
      state.warnedAgent = true;
      toast("The ghost-operator agent is not loaded. Restart OpenCode to pick up ~/.ghostpointer/agent.", "warn", 8000);
    }
    if (agent.available) state.warnedAgent = false;
  }

  async function startMax() {
    if (state.status && state.status.ghost && state.status.ghost.online) return;
    try {
      toast("Starting Max Pointer…", "info");
      await api("/api/start-ghost", { method: "POST" });
      setTimeout(refreshStatus, 2500);
      setTimeout(refreshStatus, 5500);
    } catch (e) {
      toast("Could not start Max Pointer: " + e.message, "error", 7000);
    }
  }

  async function startOpenCode() {
    if (state.status && state.status.opencode && state.status.opencode.online) return;
    try {
      toast("Starting OpenCode…", "info");
      await api("/api/start-opencode", { method: "POST" });
      setTimeout(refreshStatus, 2000);
      setTimeout(refreshStatus, 5000);
    } catch (e) {
      toast("Could not start OpenCode: " + e.message, "error", 7000);
    }
  }

  // -----------------------------------------------------------------------
  // Models
  // -----------------------------------------------------------------------

  async function loadModels() {
    const data = await api("/api/models");
    state.models = (data.data || []).filter((m) => m && m.providerID !== liveModel.providerID);
    state.defaultModel = data.default || null;
    state.recommended = data.recommended || data.default || null;
    state.recent = data.recent || [];
    try{const b=await api("/operator-capabilities.json");state.capabilityResults=Array.isArray(b.results)?b.results:[];}catch(_){}
    if (!$("modelModal").classList.contains("hidden")) renderModelList();
  }

  // The Mac worker preference is authoritative across phone, web and desktop.
  // Never restore a stale browser-only model over the operator's actual setting.
  let modelWrite = null, modelGeneration = 0;
  function sameModel(a,b) {
    return JSON.stringify(normalizeRef(a)) === JSON.stringify(normalizeRef(b));
  }
  async function refreshOperatorModel() {
    const generation=modelGeneration;
    if(modelWrite)return modelWrite;
    const d=await api("/api/operator/models");
    if(modelWrite||generation!==modelGeneration)return state.model;
    if(!d.selected){
      state.model=null;updateModelUI();
      throw new Error(d.error||"No available operator model. Choose one.");
    }
    if(!sameModel(d.selected,state.model)){
      setModel(d.selected);
      window.dispatchEvent(new CustomEvent("max:model-changed",{detail:{model:state.model,mode:state.mode,target:"operator"}}));
    }
    return state.model;
  }
  async function restoreModel() {
    try { await refreshOperatorModel(); }
    catch(e){state.model=null;updateModelUI();toast("Operator model: "+e.message,"error",7000);}
  }
  async function selectOperatorModel(ref) {
    if(modelWrite)return modelWrite;
    modelGeneration++;
    modelWrite=(async()=>{
      const d=await api("/api/operator/model",{method:"POST",body:JSON.stringify({model:ref})});
      if(!sameModel(d.model,ref))throw new Error("OpenCode did not confirm the selected model.");
      setModel(d.model);
      document.dispatchEvent(new CustomEvent("ghost:operator-model",{detail:{model:state.model}}));
      window.dispatchEvent(new CustomEvent("max:model-changed",{detail:{model:state.model,mode:state.mode,target:"operator"}}));
      if(!isLive()&&!state.busy){
        try{await syncSessionModel()}catch(e){toast("Model saved. Text session will sync before the next task: "+e.message,"warn",7000)}
      }
      return state.model;
    })();
    try{return await modelWrite}finally{modelWrite=null;modelGeneration++}
  }
  window.MaxOperatorModel={set:selectOperatorModel,load:refreshOperatorModel,current:()=>state.model,models:()=>state.models};
  function setModel(ref, opts = {}) {
    const norm = normalizeRef(ref);
    if (!norm) return;
    const info = modelInfo(norm);
    if (info && norm.variant && info.variants && !info.variants.includes(norm.variant)) {
      delete norm.variant;
    }
    state.model = norm;
    if (opts.persist !== false) {
      try {
        localStorage.setItem(STORE_MODEL, JSON.stringify(norm));
      } catch (_) {}
    }
    updateModelUI();
  }

  function updateModelUI() {
    document.body.classList.toggle("mode-live", isLive());
    document.body.classList.toggle("mode-text", !isLive());
    $("liveBar").classList.toggle("hidden", !isLive());
    $("privacyHint").textContent = isLive() ? "Voice, messages and requested screen data are sent to Google." : "Audio stays local. Sent text and screen data may reach your provider.";
    const info = modelInfo(state.model);
    const name = info ? info.name : (state.model ? state.model.id : "Choose a model");
    const meta = info
      ? [info.provider, formatContext(info.context) + " ctx", info.free ? "free" : "paid"].join(" · ")
      : (state.model ? state.model.providerID : "No model selected");
    $("modelName").textContent = name;
    $("modelMeta").textContent = (isLive() ? "Operator · " : "") + meta + (state.model?.variant ? " · "+state.model.variant : "") + (info && !info.tools ? " · no tools" : "");
    $("modelTop").textContent = name;
    $("speaker").classList.toggle("hidden", !isLive());
    const dot = $("modelDot");
    dot.className = "model-dot" + (info ? (info.free ? " free" : " paid") : "");
    const title = info
      ? `Operator model: ${info.name} — ${info.provider} · ${formatContext(info.context)} context · ${info.free ? "free" : "paid"}${info.tools ? " · tools" : " · no tools"}`
      : "Choose an OpenCode operator model";
    $("modelButton").title = title;
    $("modelTop").title = title;
  }

  function openModelModal() {
    if (state.recording || state.openingMic || state.transcribing) return;
    if (state.busy) {
      toast("Wait for the current task to finish before switching models.", "warn");
      return;
    }
    if (!state.models.length) {
      toast("No models loaded. Check the OpenCode status.", "error");
      return;
    }
    state.pendingModel = modelInfo(state.model) || state.models.find((m) => m.tools) || state.models[0];
    state.pendingVariant = state.pendingModel
      ? (state.model && state.model.variant) || state.pendingModel.variant || null
      : null;
    $("modelSearch").value = "";
    $("toolsOnly").checked = true;
    $("freeOnly").checked = false;
    if($("testedOnly")){
      $("testedOnly").checked=state.capabilityResults.some(x=>x.status==="passed");
      if($("testedOnly").checked&&capabilityFor(state.pendingModel||{})?.status!=="passed"){
        state.pendingModel=state.models.find(m=>capabilityFor(m)?.status==="passed")||null;
        state.pendingVariant=state.pendingModel?capabilityFor(state.pendingModel).variant:null;
      }
    }
    renderModelList();
    $("modelModal").classList.remove("hidden");
    if (!matchMedia("(max-width: 760px)").matches) setTimeout(() => $("modelSearch").focus(), 50);
  }

  function closeModelModal() {
    $("modelModal").classList.add("hidden");
  }

  function capabilityFor(m) {
    const a=state.capabilityResults.filter(x=>x.providerID===m.providerID&&x.modelID===m.modelID);
    return a.find(x=>x.status==="passed")||a[0]||null;
  }
  function filteredModels() {
    const q = $("modelSearch").value.trim().toLowerCase();
    const toolsOnly = $("toolsOnly").checked;
    const freeOnly = $("freeOnly").checked;
    const testedOnly = $("testedOnly")?.checked;
    return state.models.filter((m) => {
      if (toolsOnly && !m.tools) return false;
      if (testedOnly && capabilityFor(m)?.status!=="passed") return false;
      if (freeOnly && !m.free) return false;
      if (!q) return true;
      return (
        m.name.toLowerCase().includes(q) ||
        m.modelID.toLowerCase().includes(q) ||
        m.provider.toLowerCase().includes(q) ||
        m.providerID.toLowerCase().includes(q)
      );
    });
  }

  function renderModelList() {
    const list = $("modelList");
    list.replaceChildren();
    const models = filteredModels();
    $("modelCount").textContent = `${models.length} of ${state.models.length}`;
    if (!models.length) {
      list.appendChild(el("div", "model-empty", "No models match these filters."));
      renderVariants();
      return;
    }

    const groups = new Map();
    for (const m of models) {
      if (!groups.has(m.provider)) groups.set(m.provider, []);
      groups.get(m.provider).push(m);
    }
    for (const [provider, arr] of groups) {
      list.appendChild(el("div", "model-group-label", provider));
      arr.sort((a, b) => a.name.localeCompare(b.name));
      for (const m of arr) list.appendChild(modelRow(m));
    }
    renderVariants();
  }

  function preferredActionVariant(m){
    const test=capabilityFor(m);
    if(test?.status==="passed")return test.variant;
    const variants=m.variants||[];
    return ["none","low","minimal","fast"].find(v=>variants.includes(v))||m.variant||variants[0]||null;
  }

  function modelRow(m) {
    const row = el("button", "model-row");
    row.type = "button";
    const selected =
      state.pendingModel &&
      state.pendingModel.providerID === m.providerID &&
      state.pendingModel.modelID === m.modelID;
    if (selected) row.classList.add("selected");

    const main = el("div", "model-row-main");
    const name = el("div", "model-row-name", m.name);
    main.appendChild(name);
    const meta = el("div", "model-row-meta");
    if (m.free) meta.appendChild(el("span", "badge free", "free"));
    if (m.tools) meta.appendChild(el("span", "badge tools", "tools"));
    if (m.vision) meta.appendChild(el("span", "badge vision", "vision"));
    const capability=capabilityFor(m);
    if(capability){
      const badge=el("span","badge max-capability "+(capability.status==="passed"?"cap-pass":capability.status==="provider_blocked"?"cap-blocked":"cap-failed"),capability.status==="passed"?"Tool test passed · "+capability.elapsed+"s":capability.status==="provider_blocked"?"Provider limit":"Test failed");
      badge.title=capability.reason;meta.appendChild(badge);
    }else {const badge=el("span","badge max-capability","Not tested");meta.appendChild(badge);}
    if (state.recommended && state.recommended.providerID === m.providerID && state.recommended.id === m.modelID) {
      meta.appendChild(el("span", "badge recommended", "recommended"));
    }
    meta.appendChild(el("span", "", m === liveModel ? "live audio" : formatContext(m.context) + " ctx"));
    if (m.variants && m.variants.length) meta.appendChild(el("span", "", m.variants.length + " variants"));
    main.appendChild(meta);
    row.appendChild(main);
    row.appendChild(el("span", "model-check", "✓"));

    row.addEventListener("click", () => {
      state.pendingModel = m;
      state.pendingVariant = preferredActionVariant(m);
      renderModelList();
    });
    row.addEventListener("dblclick", () => {
      state.pendingModel = m;
      state.pendingVariant = preferredActionVariant(m);
      applyModel();
    });
    return row;
  }

  function renderVariants() {
    const row = $("variantRow");
    const chips = $("variantChips");
    chips.replaceChildren();
    const m = state.pendingModel;
    $("useModel").disabled = !m;
    if (!m || !m.variants || !m.variants.length) {
      row.classList.add("hidden");
      return;
    }
    row.classList.remove("hidden");
    for (const v of m.variants) {
      const b = el("button", "variant-chip" + (v === state.pendingVariant ? " active" : ""), v);
      b.type = "button";
      b.addEventListener("click", () => {
        state.pendingVariant = v;
        renderVariants();
      });
      chips.appendChild(b);
    }
  }

  async function syncSessionModel() {
    if (!state.sessionID || isLive() || !state.model || state.busy) return;
    await api("/api/model", {
      method: "POST",
      body: JSON.stringify({ sessionID: state.sessionID, model: state.model }),
    });
  }

  async function applyModel() {
    const m = state.pendingModel;
    if (!m || m.providerID === liveModel.providerID) return;
    const ref = { providerID: m.providerID, id: m.modelID };
    if (state.pendingVariant) ref.variant = state.pendingVariant;
    $("useModel").disabled = true;
    try {
      // Operator-model change only. It never calls /api/live/model, never stops or reopens the
      // Gemini Live session, never clears chat, and never changes mic/speaker state.
      await selectOperatorModel(ref);
      closeModelModal();
      toast("Operator model: " + m.name, "success");
      if (!m.tools) {
        toast("This model has no tool support, so it may not be able to control your Mac.", "warn", 7000);
      }
    } catch (e) {
      toast("Could not switch operator model: " + e.message, "error", 7000);
    } finally {
      $("useModel").disabled = false;
    }
  }

  // -----------------------------------------------------------------------
  // Sessions
  // -----------------------------------------------------------------------

  async function restoreSession() {
    let sid = null;
    try {
      sid = localStorage.getItem(STORE_SESSION);
    } catch (_) {}
    if (sid) {
      try {
        const res = await api("/api/session/" + encodeURIComponent(sid));
        state.session = res.data;
        state.sessionID = sid;

        await loadMessages();
        const time = state.session?.time || {};
        setBusy(Number(time.busy || 0) > Number(time.idle || 0));
        try{await syncSessionModel()}catch(e){toast("Text session model will sync before next task: "+e.message,"warn");}
        updateSessionTitle();
        window.dispatchEvent(new CustomEvent("max:session-changed", { detail: { id: sid, title: state.session?.title || "" } }));
        return;
      } catch (_) {
        try {
          localStorage.removeItem(STORE_SESSION);
        } catch (_) {}
      }
    }
    await createSession();
  }

  async function createSession() {
    if (isLive()) return;
    if (!state.model) {
      throw new Error("No model selected");
    }
    const res = await api("/api/session", {
      method: "POST",
      body: JSON.stringify({ model: state.model }),
    });
    state.session = res.data;
    state.sessionID = res.data.id;
    state.items = [];
    try {
      localStorage.setItem(STORE_SESSION, state.sessionID);
    } catch (_) {}
    updateSessionTitle();
    render();
    connectEvents();
    window.dispatchEvent(new CustomEvent("max:session-changed", { detail: { id: state.sessionID, title: state.session?.title || "" } }));
  }

  async function newChat() {
    if (isLive()) {
      if (live.active() && !(await live.stop())) return;
      state.items = [];
      render();
      return;
    }
    if (state.busy) {
      toast("Wait for the current task to finish, or press Stop.", "warn");
      return;
    }
    if (state.recording || state.transcribing || state.openingMic) return;
    try {
      localStorage.removeItem(STORE_SESSION);
    } catch (_) {}
    state.session = null;
    state.sessionID = null;
    state.items = [];
    updateSessionTitle();
    render();
    try {
      await createSession();
      $("input").focus();
    } catch (e) {
      toast("Could not start a new session: " + e.message, "error", 7000);
    }
  }

  async function loadMessages() {
    if (!state.sessionID) return;
    const res = await api("/api/session/" + encodeURIComponent(state.sessionID) + "/messages");
    state.items = Array.isArray(res.items) ? res.items : [];
    render();
  }

  async function reconcileMessages(force = false) {
    if (!state.sessionID || isLive() || reconcilePending) return;
    if (state.busy && !force) return;
    const sid = state.sessionID, revision = eventRevision;
    reconcilePending = true;
    try {
      const [res, info] = await Promise.all([
        api("/api/session/" + encodeURIComponent(sid) + "/messages"),
        force ? api("/api/session/" + encodeURIComponent(sid)).catch(()=>null) : Promise.resolve(null)
      ]);
      if (sid !== state.sessionID || revision !== eventRevision || isLive()) return;
      if (info?.data?.time) {
        const time = info.data.time;
        const running=Number(time.busy||0)>Number(time.idle||0);
        window.dispatchEvent(new CustomEvent("max:session-snapshot",{detail:{running,items:res.items||[]}}));
        setBusy(running);
      }
      const items = Array.isArray(res.items) ? res.items : [];
      const pendingPermissions = state.items.filter((i) => i.kind === "permission" && !i.resolved);
      const cards = state.items.filter(i=>i.kind==="work");
      for (const card of cards) {
        let seen=0,position=items.length;
        for(let n=0;n<items.length;n++){if(items[n].kind==="user" && ++seen>card.anchor){position=n;break;}}
        items.splice(position,0,card);
      }
      state.items = items.concat(pendingPermissions);
      render();
    } finally { reconcilePending = false; }
  }

  function updateSessionTitle() {
    let title = state.session && state.session.title;
    if (!title || title === "Max session" || title === "Untitled" || title === "New session") {
      const firstUser = state.items.find((i) => i.kind === "user");
      title = firstUser ? firstUser.text.slice(0, 64) : "New session";
    }
    $("sessionTitle").textContent = title;
    document.title = title === "New session" ? "Max — Mac Operator" : title + " — Max";
  }

  // -----------------------------------------------------------------------
  // Events
  // -----------------------------------------------------------------------

  function connectEvents() {
    if (state.eventSource) {
      try {
        state.eventSource.close();
      } catch (_) {}
      state.eventSource = null;
    }
    if (!state.sessionID) return;
    const es = new EventSource("/api/events?sessionID=" + encodeURIComponent(state.sessionID));
    state.eventSource = es;
    es.addEventListener("oc", (e) => {
      try {
        handleEvent(JSON.parse(e.data));
      } catch (err) {
        console.warn("event parse failed", err, e.data);
      }
    });
    es.onopen = () => {
      window.dispatchEvent(new CustomEvent("max:session-connection",{detail:{connected:true}}));
      if (state.eventOpenedOnce) {
        setTimeout(() => reconcileMessages(false).catch(() => {}), 700);
      }
      state.eventOpenedOnce = true;
    };
    es.onerror = () => {
      window.dispatchEvent(new CustomEvent("max:session-connection",{detail:{connected:false}}));
    };
  }

  function handleEvent(ev) {
    if (!ev || typeof ev !== "object") return;
    window.dispatchEvent(new CustomEvent("max:session-event", { detail: ev }));
    state.lastEvent = Date.now();
    eventRevision++;
    const type = ev.type || "";
    const d = ev.data && typeof ev.data === "object" ? ev.data : {};

    switch (type) {
      case "session.execution.started":
        setBusy(true);
        break;

      case "session.execution.succeeded":
        setBusy(false);
        break;

      case "session.execution.failed":
        setBusy(false);
        if (d.error && d.error.message) addNotice("error", d.error.message);
        break;

      case "session.execution.interrupted":
        setBusy(false);
        addNotice("", "Stopped.");
        break;

      case "session.idle":
        setBusy(false);
        setTimeout(() => reconcileMessages(false).catch(() => {}), 600);
        break;

      case "session.text.delta":
        if (d.delta) appendAssistantDelta(d.assistantMessageID || "assistant", d.delta);
        break;

      case "session.text.ended":
        if (typeof d.text === "string") setAssistantText(d.assistantMessageID || "assistant", d.text);
        break;

      case "session.reasoning.delta":
        // The model's private reasoning is not shown; the thinking indicator covers it.
        break;

      case "session.tool.input.started":
        upsertTool(d.id, d.name, { status: "preparing" });
        break;

      case "session.tool.input.ended": {
        let input = {};
        try {
          input = JSON.parse(d.text || "{}");
        } catch (_) {
          input = { raw: String(d.text || "") };
        }
        upsertTool(d.id, null, { status: "preparing", input });
        break;
      }

      case "session.tool.called":
        upsertTool(d.id, null, { status: "running", input: d.input || {} });
        break;

      case "session.tool.success":
        upsertTool(d.id, null, {
          status: "success",
          output: contentToText(d.content),
          has_image: contentHasImage(d.content),
        });
        if ($("screenPanel") && !$("screenPanel").classList.contains("hidden")) {
          setTimeout(refreshPeek, 500);
        }
        break;

      case "session.tool.failed":
        upsertTool(d.id, null, {
          status: "error",
          error: (d.error && d.error.message) || "Tool failed",
          output: contentToText(d.content),
        });
        break;

      case "session.step.failed":
        if (d.error && d.error.message) addNotice("error", d.error.message);
        break;

      case "permission.asked":
        addPermission(d);
        break;

      case "permission.replied": {
        const item = state.items.find((i) => i.kind === "permission" && i.requestID === d.requestID);
        if (item) item.resolved = d.reply || "replied";
        scheduleRender();
        break;
      }

      case "mcp.status.changed":
        refreshStatus();
        break;

      default:
        break;
    }
  }

  function contentToText(content) {
    if (!Array.isArray(content)) return "";
    const parts = [];
    for (const c of content) {
      if (!c || typeof c !== "object") continue;
      if (c.type === "text") parts.push(String(c.text || ""));
      else if (c.type === "file") {
        const mime = String(c.mime || "");
        parts.push(mime.startsWith("image/") ? "[image]" : `[file ${c.name || mime || "attachment"}]`);
      }
    }
    return parts.filter(Boolean).join("\n");
  }

  function contentHasImage(content) {
    return Array.isArray(content) && content.some((c) => c && c.type === "file" && String(c.mime || "").startsWith("image/"));
  }

  function appendAssistantDelta(baseId, delta) {
    const last = state.items[state.items.length - 1];
    if (last && last.kind === "assistant" && last.baseId === baseId) {
      last.text += delta;
    } else {
      state.items.push({
        kind: "assistant",
        id: baseId + "-text-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6),
        baseId,
        text: delta,
      });
    }
    scheduleRender();
  }

  function setAssistantText(baseId, text) {
    for (let i = state.items.length - 1; i >= 0; i--) {
      const it = state.items[i];
      if (it.kind === "assistant" && it.baseId === baseId) {
        it.text = text;
        scheduleRender();
        return;
      }
    }
    state.items.push({
      kind: "assistant",
      id: baseId + "-text-" + Date.now(),
      baseId,
      text,
    });
    scheduleRender();
  }

  function upsertTool(id, name, patch) {
    if (!id) id = "tool-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6);
    let item = state.items.find((i) => i.kind === "tool" && i.id === id);
    if (!item) {
      item = {
        kind: "tool",
        id,
        name: shortToolName(name || "tool"),
        status: "running",
        input: {},
        output: "",
        error: "",
        has_image: false,
      };
      state.items.push(item);
    }
    if (name) item.name = shortToolName(name);
    Object.assign(item, patch || {});
    scheduleRender();
  }

  function addNotice(level, text) {
    if (!text) return;
    state.items.push({
      kind: "notice",
      id: "notice-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6),
      level: level || "",
      text,
    });
    scheduleRender();
  }

  function addPermission(d) {
    if (!d || !d.id) return;
    if (state.items.some((i) => i.kind === "permission" && i.requestID === d.id)) return;
    state.items.push({
      kind: "permission",
      id: "perm-" + d.id,
      requestID: d.id,
      action: d.action || "permission",
      resources: d.resources || [],
      message: d.message || "",
      resolved: null,
    });
    scheduleRender();
  }

  async function replyPermission(item, decision) {
    if (!state.sessionID) return;
    try {
      await api("/api/permission", {
        method: "POST",
        body: JSON.stringify({
          sessionID: state.sessionID,
          requestID: item.requestID,
          decision,
        }),
      });
      item.resolved = decision === "reject" ? "rejected" : (decision === "always" ? "always allowed" : "allowed once");
      scheduleRender();
    } catch (e) {
      toast("Permission reply failed: " + e.message, "error", 7000);
    }
  }

  // -----------------------------------------------------------------------
  // Rendering
  // -----------------------------------------------------------------------

  function scheduleRender() {
    if (state.renderQueued) return;
    state.renderQueued = true;
    requestAnimationFrame(() => {
      state.renderQueued = false;
      render();
    });
  }

  function setBusy(busy) {
    if (state.busy === busy) return;
    state.busy = busy;
    window.dispatchEvent(new CustomEvent("max:busy-changed", {detail:{busy}}));
    $("busyBadge").classList.toggle("hidden", !busy);
    updateComposerState();
    scheduleRender();
  }

  function render() {
    const chat = $("chat");
    const stick = nearBottom();
    const openTools = new Set();
    document.querySelectorAll(".tool-card[open], .max-task-card[open]").forEach((n) => openTools.add(n.dataset.id));

    const welcome = $("welcome");
    const hasItems = state.items.length > 0;
    welcome.classList.toggle("hidden", hasItems || state.busy);

    const box = $("messages");
    const desired = [];
    // Preserve existing DOM nodes across streaming updates and reconciliation.
    // Recreating every row restarts its entrance animation and loses focus.
    const previous = new Map(Array.from(box.children, n => [n.dataset.renderKey, n]));
    const scope = state.sessionID || "live";
    const mode = devMode() ? "technical" : "plain";
    // Work status belongs after the conversation content for its turn. An active
    // job stays at the very bottom, even as new assistant deltas arrive.
    const entries = Array.from(state.items.entries());
    const cards = entries.filter(([,item])=>item.kind==="work");
    const activeStates = new Set(["running","queued","waiting","disconnected"]);
    const historical = cards.filter(([,item])=>!activeStates.has(item.status));
    const activeCards = cards.filter(([,item])=>activeStates.has(item.status));
    const displayEntries=[];
    let turn=0;
    const emitted=new Set();
    const appendHistorical=(through)=>{
      for(const entry of historical) {
        const [index,item]=entry;
        if(!emitted.has(index) && Math.max(1,item.anchor||0)<=through){displayEntries.push(entry);emitted.add(index);}
      }
    };
    for(const entry of entries) {
      if(entry[1].kind==="work")continue;
      if(entry[1].kind==="user"){appendHistorical(turn);turn++;}
      displayEntries.push(entry);
    }
    appendHistorical(Infinity);
    displayEntries.push(...activeCards);
    for (const [index, item] of displayEntries) {
      const key = scope + ":" + item.kind + ":" + (item.id || index);
      const signature = JSON.stringify(item) + ":" + mode;
      let node = previous.get(key);
      if (node && node._maxSignature !== signature) {
        if (item.kind === "work" && window.MaxTaskIndicator) {
          window.MaxTaskIndicator.updateCard(node,item);
        } else if (item.kind === "assistant" && node._maxItem === item && item.text?.trim()) {
          node.querySelector(".assistant-text").textContent = item.text;
        } else {
          const replacement = renderItem(item, openTools);
          if (!replacement) continue;
          replacement.style.animation = "none";
          node.replaceWith(replacement);
          node = replacement;
        }
      } else if (!node) {
        node = renderItem(item, openTools);
      }
      if (!node) continue;
      node.dataset.renderKey = key;
      node._maxSignature = signature;
      node._maxItem = item;
      desired.push(node);
    }
    if (state.busy && !state.items.some(i=>i.kind==="work" && ["running","queued","waiting","disconnected"].includes(i.status))) {
      const waiting = state.items.some((i) => i.kind === "permission" && !i.resolved);
      const key = scope + ":thinking";
      let row = previous.get(key);
      if (!row) {
        row = el("div", "thinking-row");
        const dots = el("span", "thinking-dots");
        dots.append(el("i"), el("i"), el("i"));
        row.append(dots, el("span"));
        row.dataset.renderKey = key;
      }
      const label = waiting ? "Waiting for your approval…" : (window.MaxTaskIndicator?.label() || "Max is working…");
      if (row.lastChild.textContent !== label) row.lastChild.textContent = label;
      desired.push(row);
    }
    const keep = new Set(desired);
    for (const node of Array.from(box.children)) if (!keep.has(node)) node.remove();
    for (let i = 0; i < desired.length; i++) {
      if (box.children[i] !== desired[i]) box.insertBefore(desired[i], box.children[i] || null);
    }

    if (stick) scrollToBottom();
    updateSessionTitle();
  }

  const messageLikes = new Set();
  try { for (const k of JSON.parse(localStorage.getItem("max.message-likes.v1") || "[]")) messageLikes.add(k); } catch (_) {}
  function messageKey(item) {
    let h = 2166136261;
    for (const c of String(item.text || "")) { h ^= c.charCodeAt(0); h = Math.imul(h, 16777619); }
    return String(state.sessionID || "live") + ":" + String(item.id || h >>> 0);
  }
  function actionButton(label, svg, callback) {
    const b = el("button", "message-action");
    b.type = "button";
    b.title = label;
    b.setAttribute("aria-label", label);
    b.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${svg}</svg>`;
    b.addEventListener("click", callback);
    return b;
  }
  function messageActions(item) {
    const actions = el("div", "message-actions");
    actions.appendChild(actionButton("Copy message", '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>', () => copyMessageText(item.text)));
    if (item.kind === "assistant") {
      const key = messageKey(item);
      const like = actionButton("Like response", '<path d="M7 10v10H3V10zM7 10l5-7a2 2 0 0 1 2 3l-1 4h6a2 2 0 0 1 2 2l-2 6a2 2 0 0 1-2 2H7"/>', () => {
        if (messageLikes.has(key)) messageLikes.delete(key); else messageLikes.add(key);
        like.setAttribute("aria-pressed", String(messageLikes.has(key)));
        try { localStorage.setItem("max.message-likes.v1", JSON.stringify([...messageLikes].slice(-500))); } catch (_) {}
      });
      like.setAttribute("aria-pressed", String(messageLikes.has(key)));
      actions.append(like);
      const i = state.items.indexOf(item);
      const previous = state.items.slice(0, Math.max(0, i)).reverse().find(t => t.kind === "user" && t.text?.trim());
      if (previous) actions.append(actionButton("Redo response (review prompt)", '<path d="M20 7v5h-5M20 12a8 8 0 1 0-2 6"/>', () => {
        const input = $("input");
        if (input.value.trim() && input.value !== previous.text) { toast("Finish or clear your current draft first.", "warn"); return; }
        input.value = previous.text;
        resizeInput(); updateComposerState(); input.focus();
        toast("Previous prompt ready to resend.", "info");
      }));
    }
    return actions;
  }

  function renderItem(item, openTools) {
    if (item.kind === "work") return window.MaxTaskIndicator?.renderCard(item,openTools) || null;
    if (item.kind === "user") {
      const row = el("div", "msg user");
      const body = el("div", "user-body");
      body.append(el("div", "bubble", item.text), messageActions(item));
      row.appendChild(body);
      return row;
    }
    if (item.kind === "assistant") {
      if (!item.text || !item.text.trim()) return null;
      const row = el("div", "msg assistant");
      const av = el("div", "avatar");
      av.innerHTML = MAX_ORB_AVATAR;
      row.appendChild(av);
      const body = el("div", "assistant-body");
      body.appendChild(el("div", "assistant-text", item.text));
      body.appendChild(messageActions(item));
      row.appendChild(body);
      return row;
    }
    if (item.kind === "tool") return renderTool(item, openTools);
    if (item.kind === "notice") {
      return el("div", "notice " + (item.level || ""), item.text);
    }
    if (item.kind === "permission") return renderPermission(item);
    return null;
  }

  function toolIcon(name) {
    const map = {
      screenshot: "◉",
      get_ocr: "≡",
      click_text: "◎",
      click: "●",
      move_pointer: "➤",
      drag: "↔",
      scroll: "↕",
      type_text: "✎",
      press_key: "⌨",
      window: "▣",
      list_windows: "▤",
      list_apps: "▤",
      open_app: "↗",
      focus_app: "◉",
      computer_status: "ℹ",
      inspect_at: "⌖",
      wait: "◷",
    };
    return map[name] || "⚙";
  }

  function summarizeInput(input) {
    if (!input || typeof input !== "object") return "";
    const keys = Object.keys(input);
    if (!keys.length) return "";
    if (typeof input.text === "string") return JSON.stringify(input.text.length > 52 ? input.text.slice(0, 52) + "…" : input.text);
    if (typeof input.keys === "string") return input.keys;
    if (typeof input.app === "string" && typeof input.action === "string") return input.action + " " + input.app;
    if (typeof input.app === "string" && input.target) return input.app + " → " + input.target;
    if (typeof input.app === "string") return input.app;
    if (typeof input.x === "number" && typeof input.y === "number") return `(${Math.round(input.x)}, ${Math.round(input.y)})`;
    if (typeof input.dy === "number") return "dy " + Math.round(input.dy);
    if (typeof input.seconds === "number") return input.seconds + "s";
    const s = JSON.stringify(input);
    return s.length > 80 ? s.slice(0, 80) + "…" : s;
  }

  // Default view: plain-language steps. Developer mode (Activity drawer) shows tool names,
  // arguments and raw results.
  const FRIENDLY = {
    click_text: "Clicking", click: "Clicking", type_text: "Typing", press_key: "Pressing", open_app: "Opening",
    focus_app: "Switching to", scroll: "Scrolling", drag: "Dragging", move_pointer: "Moving the pointer",
    screenshot: "Looking at the screen", get_ocr: "Reading the screen", computer_status: "Checking the screen",
    inspect_at: "Inspecting the screen", list_windows: "Checking open windows", list_apps: "Checking apps",
    window: "Arranging a window", wait: "Waiting", run_routine: "Running routine", list_routines: "Checking routines",
    schedule_routine: "Scheduling", stop_schedule: "Stopping a schedule", quit_app: "Closing",
    remember: "Remembering", recall: "Recalling", forget: "Forgetting", recent_conversation: "Recalling the conversation",
    install_chrome_extension: "Installing a Chrome extension",
  };
  const devMode = () => document.documentElement.classList.contains("gx-dev");

  function friendlyArgs(input) {
    if (!input || typeof input !== "object") return "";
    if (typeof input.text === "string") return "“" + (input.text.length > 40 ? input.text.slice(0, 40) + "…" : input.text) + "”";
    if (typeof input.keys === "string") return input.keys;
    if (typeof input.app === "string") return input.app;
    if (typeof input.name === "string") return input.name;
    return "";
  }

  function renderTool(item, openTools) {
    if (!devMode()) return renderToolPlain(item);
    const status = item.status === "completed" ? "success" : (item.status === "failed" ? "error" : item.status || "running");
    const details = el("details", "tool-card status-" + status);
    details.dataset.id = item.id;
    if (openTools.has(item.id)) details.open = true;

    const summary = el("summary");
    const icon = el("span", "tool-icon", toolIcon(item.name));
    summary.appendChild(icon);
    summary.appendChild(el("span", "tool-name", item.name || "tool"));
    summary.appendChild(el("span", "tool-args", summarizeInput(item.input)));
    const statusLabel =
      status === "success" ? "done" :
      status === "error" ? "error" :
      status === "running" ? "running" :
      status === "preparing" ? "preparing" : status;
    summary.appendChild(el("span", "tool-status", statusLabel));
    details.appendChild(summary);

    const body = el("div", "tool-body");
    if (item.input && Object.keys(item.input).length) {
      body.appendChild(el("div", "tool-block-label", "Arguments"));
      body.appendChild(el("pre", "tool-pre", JSON.stringify(item.input, null, 2)));
    }
    if (item.output) {
      body.appendChild(el("div", "tool-block-label", item.has_image ? "Result (image captured)" : "Result"));
      body.appendChild(el("pre", "tool-pre", item.output));
    }
    if (item.error) {
      body.appendChild(el("div", "tool-block-label", "Error"));
      body.appendChild(el("pre", "tool-pre error", item.error));
    }
    if (!body.childNodes.length) {
      body.appendChild(el("div", "tool-pre", status === "running" ? "Working…" : "No details."));
    }
    details.appendChild(body);
    return details;
  }

  function renderToolPlain(item) {
    const status = item.status === "completed" ? "success" : (item.status === "failed" ? "error" : item.status || "running");
    const row = el("div", "tool-card tool-plain status-" + status);
    row.dataset.id = item.id;
    row.appendChild(el("span", "tool-icon", toolIcon(item.name)));
    row.appendChild(el("span", "tool-name", FRIENDLY[item.name] || "Working"));
    row.appendChild(el("span", "tool-args", friendlyArgs(item.input)));
    row.appendChild(el("span", "tool-status", status === "success" ? "done" : status === "error" ? "didn't work" : "…"));
    if (item.error) row.appendChild(el("div", "tool-plain-error", String(item.error).split("\n")[0].slice(0, 220)));
    return row;
  }

  function renderPermission(item) {
    const card = el("div", "permission-card");
    card.appendChild(el("div", "permission-title", item.resolved ? "Permission " + item.resolved : "Permission needed"));
    const desc = el("div", "permission-desc");
    desc.appendChild(document.createTextNode("Max wants to use "));
    const code = el("code", "", item.action);
    desc.appendChild(code);
    if (item.resources && item.resources.length) {
      desc.appendChild(document.createTextNode(" on "));
      const r = el("code", "", item.resources.slice(0, 3).join(", "));
      desc.appendChild(r);
      if (item.resources.length > 3) desc.appendChild(document.createTextNode(" …"));
    }
    desc.appendChild(document.createTextNode("."));
    if (item.message) {
      desc.appendChild(document.createElement("br"));
      desc.appendChild(document.createTextNode(item.message));
    }
    card.appendChild(desc);

    if (!item.resolved) {
      const actions = el("div", "permission-actions");
      const once = el("button", "allow", "Allow once");
      once.addEventListener("click", () => replyPermission(item, "once"));
      const always = el("button", "", "Always allow");
      always.addEventListener("click", () => replyPermission(item, "always"));
      const deny = el("button", "deny", "Deny");
      deny.addEventListener("click", () => replyPermission(item, "reject"));
      actions.appendChild(once);
      actions.appendChild(always);
      actions.appendChild(deny);
      card.appendChild(actions);
    } else {
      card.appendChild(el("div", "permission-resolved", "You chose: " + item.resolved));
    }
    return card;
  }

  // -----------------------------------------------------------------------
  // Chat actions
  // -----------------------------------------------------------------------

  let selectedToolTask=null;
  async function runSelectedTool(text,tools) {
    if(state.busy){toast("Wait for the current task to finish.","warn");return;}
    const input=$("input");state.items.push({kind:"user",id:"local-"+Date.now(),text:tools.map(x=>"@"+x.name).join(" ")+" "+text});
    input.value="";resizeInput();setBusy(true);scheduleRender();scrollToBottom();
    try{
      const job=await api("/api/tool-task/submit",{method:"POST",body:JSON.stringify({ids:tools.map(x=>x.id),objective:text})});
      selectedToolTask=job.id;window.MaxPluginCompose.clear();
      const emitTask=t=>window.dispatchEvent(new CustomEvent("max:live-event",{detail:{kind:"coding",task:t}}));
      emitTask(job);
      while(selectedToolTask===job.id){
        await new Promise(r=>setTimeout(r,1300));
        const t=(await api("/api/tool-task/status?id="+encodeURIComponent(job.id))).task;emitTask(t);
        if(!["queued","running"].includes(t.status)){
          if(t.status==="completed"&&t.result)state.items.push({kind:"assistant",id:"tool-result-"+job.id,text:String(t.result)});
          else if(t.error)addNotice("error",t.error);
          break;
        }
      }
    }catch(e){addNotice("error",e.message);}
    finally{selectedToolTask=null;setBusy(false);scheduleRender();scrollToBottom();}
  }

  async function sendMessage(textOverride) {
    const input = $("input");
    const text = String(textOverride !== undefined ? textOverride : input.value).trim();
    if (!text) return;
    try{await refreshOperatorModel()}catch(e){toast("Operator model unavailable: "+e.message,"error",7000);return;}
    const attached=window.MaxPluginCompose?.selected();
    if(attached?.length){
      const tools=await window.MaxPluginCompose.validate();
      if(!tools?.length){toast("A selected plugin is disconnected. Remove it or reconnect.","warn");return;}
      if(isLive())return live.run(text,tools.map(x=>x.id));
      return runSelectedTool(text,tools);
    }
    if (isLive()) return live.run(text);
    if (state.recording || state.transcribing || state.openingMic) {
      toast("Stop recording first, or send the transcribed text.", "warn");
      return;
    }
    if (state.busy) {
      toast("Max is still working. Press Stop to interrupt.", "warn");
      return;
    }
    if (!state.model) {
      toast("Choose a model first.", "warn");
      openModelModal();
      return;
    }
    const info = modelInfo(state.model);
    if (info && !info.tools) {
      toast("This model has no tool support. Choose a model with tools to control your Mac.", "warn", 7000);
      openModelModal();
      return;
    }
    if (!state.sessionID) {
      try {
        await createSession();
      } catch (e) {
        toast("Could not create a session: " + e.message, "error", 7000);
        return;
      }
    }

    try{await syncSessionModel()}catch(e){toast("Could not sync selected operator model: "+e.message,"error",7000);return;}
    state.items.push({
      kind: "user",
      id: "local-" + Date.now(),
      text,
    });
    input.value = "";
    resizeInput();
    updateComposerState();
    setBusy(true);
    scheduleRender();
    scrollToBottom();

    try {
      await api("/api/chat", {
        method: "POST",
        body: JSON.stringify({ sessionID: state.sessionID, text }),
      });
      state.lastEvent = Date.now();
    } catch (e) {
      window.dispatchEvent(new CustomEvent("max:session-event",{detail:{type:"session.execution.failed",data:{error:{message:e.message}}}}));
      setBusy(false);
      addNotice("error", e.message);
      scheduleRender();
    }
  }

  async function stopCurrent() {
    if(selectedToolTask){try{await api("/api/tool-task/cancel",{method:"POST",body:JSON.stringify({task_id:selectedToolTask})});}catch(e){toast(e.message,"error")}return;}
    if (isLive()) return live.end();
    if (!state.busy) return;
    try {
      await api("/api/stop", {
        method: "POST",
        body: JSON.stringify({ sessionID: state.sessionID }),
      });
      toast("Stopping…", "warn", 2500);
    } catch (e) {
      toast("Could not stop: " + e.message, "error", 7000);
    }
  }

  // -----------------------------------------------------------------------
  // Voice
  // -----------------------------------------------------------------------

  function pickMime() {
    if (!window.MediaRecorder) return "";
    const candidates = ["audio/webm;codecs=opus", "audio/mp4", "audio/webm"];
    for (const c of candidates) {
      try {
        if (MediaRecorder.isTypeSupported(c)) return c;
      } catch (_) {}
    }
    return "";
  }

  async function toggleRecording() {
    if (isLive()) return live.run();
    if (state.recording) stopRecording();
    else await startRecording();
  }

  async function startRecording() {
    if (state.recording || state.busy || state.transcribing || state.openingMic) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      toast("Voice recording is not available in this browser.", "error", 6000);
      return;
    }
    state.openingMic = true;
    updateComposerState();
    try {
      const stream = state.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      const mime = pickMime();
      const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      state.recorder = rec;
      state.chunks = [];
      rec.ondataavailable = (e) => {
        if (e.data && e.data.size) state.chunks.push(e.data);
      };
      rec.onstop = finishRecording;
      rec.start(250);
      MaxMeter.start(stream);
      state.recording = true;
      state.recordStart = Date.now();
      state.recordTimer = setInterval(updateRecordingUI, 200);
      $("recordingBar").classList.remove("hidden");
      $("micButton").classList.add("recording");
      $("liveTranscript").textContent = "Recording on this Mac · 5 min max";
      updateRecordingUI();
      updateComposerState();
    } catch (e) {
      state.stream?.getTracks().forEach(t => t.stop());
      state.stream = null;
      toast("Microphone access was denied or unavailable.", "error", 7000);
    } finally {
      state.openingMic = false;
      updateComposerState();
    }
  }

  function stopRecording() {
    if (!state.recording) return;
    MaxMeter.stop();
    state.recording = false;
    state.transcribing = true;
    clearInterval(state.recordTimer);
    state.recordTimer = null;
    $("micButton").classList.remove("recording");
    $("recordingBar").classList.add("hidden");
    if (state.stream) {
      try {
        state.stream.getTracks().forEach((t) => t.stop());
      } catch (_) {}
      state.stream = null;
    }
    try {
      if (state.recorder && state.recorder.state !== "inactive") state.recorder.stop();
    } catch (_) {}
    updateComposerState();
  }

  async function finishRecording() {
    if (state.recording) stopRecording();
    const rec = state.recorder;
    const chunks = state.chunks;
    state.recorder = null;
    state.chunks = [];
    const type = (rec && rec.mimeType) || "audio/webm";
    const blob = new Blob(chunks, { type });
    if (!blob.size) {
      state.transcribing = false;
      updateComposerState();
      toast("No audio was captured.", "error");
      return;
    }
    $("transcribingBar").classList.remove("hidden");
    try {
      const res = await fetch("/api/transcribe", {
        method: "POST",
        headers: { "Content-Type": type },
        body: blob,
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {}
      if (!res.ok || !data || data.ok === false) {
        throw new Error((data && data.error) || `Transcription failed (${res.status})`);
      }
      insertTranscript(data.text || "");
    } catch (e) {
      toast("Transcription failed: " + e.message, "error", 8000);
    } finally {
      state.transcribing = false;
      $("transcribingBar").classList.add("hidden");
      updateComposerState();
    }
  }

  function insertTranscript(text) {
    const t = String(text || "").trim();
    if (!t) {
      toast("I couldn't hear any speech in that recording.", "warn", 5000);
      return;
    }
    const input = $("input");
    const existing = input.value.trim();
    input.value = existing ? existing + " " + t : t;
    resizeInput();
    updateComposerState();
    input.focus();
    toast("Transcribed.", "success", 2500);
  }

  function updateRecordingUI() {
    const secs = Math.max(0, Math.floor((Date.now() - state.recordStart) / 1000));
    if (secs >= 299) stopRecording();
  }

  // -----------------------------------------------------------------------
  // Screen peek
  // -----------------------------------------------------------------------

  function openPeek() {
    $("screenPanel").classList.remove("hidden");
    refreshPeek();
    clearInterval(state.peekTimer);
    state.peekTimer = setInterval(refreshPeek, 2600);
  }

  function closePeek() {
    $("screenPanel").classList.add("hidden");
    clearInterval(state.peekTimer);
    state.peekTimer = null;
  }

  function refreshPeek() {
    if ($("screenPanel").classList.contains("hidden")) return;
    const img = $("screenImage");
    const loading = $("screenLoading");
    loading.classList.remove("hidden");
    loading.textContent = "Loading…";
    img.onload = () => {
      loading.classList.add("hidden");
      $("peekMeta").textContent =
        "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    };
    img.onerror = () => {
      loading.classList.remove("hidden");
      loading.textContent = "Max Pointer is offline or the screen is unavailable.";
      $("peekMeta").textContent = "";
    };
    img.src = "/api/screen?t=" + Date.now();
  }

  // -----------------------------------------------------------------------
  // Composer
  // -----------------------------------------------------------------------

  function resizeInput() {
    const t = $("input");
    t.style.height = "auto";
    t.style.height = Math.min(t.scrollHeight, 180) + "px";
  }

  function updateComposerState() {
    const text = $("input").value.trim();
    const send = $("sendButton");
    const voicePending = state.transcribing || state.openingMic;
    send.disabled = !text || state.busy || state.recording || voicePending;
    $("newChat").disabled = state.recording || voicePending || state.busy;
    send.classList.toggle("hidden", state.busy);
    $("stopButton").classList.toggle("hidden", !state.busy);
    $("micButton").disabled = (!isLive() && state.busy) || voicePending;
    $("recordingStop").disabled = !state.recording;
    $("input").placeholder = state.busy
      ? "Max is working… you can draft the next message"
      : (matchMedia("(min-width:761px) and (hover:hover)").matches ? "Ask anything" : "Tell Max what to do…");
  }

  // -----------------------------------------------------------------------
  // Bindings
  // -----------------------------------------------------------------------

  async function copyMessageText(text) {
    if (!text) { toast("No message to copy.", "warn"); return; }
    try { await navigator.clipboard.writeText(text); toast("Message copied", "success"); }
    catch (_) {
      const previous = document.activeElement, field = document.createElement("textarea");
      field.value = text; field.setAttribute("readonly", "");
      Object.assign(field.style, { position: "fixed", top: "0", left: "-9999px" });
      document.body.append(field); field.select(); let copied = false;
      try { copied = document.execCommand("copy"); } catch (_) {} finally { field.remove(); previous?.focus({ preventScroll: true }); }
      toast(copied ? "Message copied" : "Clipboard unavailable. Try again in your browser.", copied ? "success" : "warn");
    }
  }

  async function openSession(id) {
    if (!id || id === state.sessionID) return;
    if (state.busy) { toast("Wait for the current task to finish before switching sessions.", "warn"); return; }
    if (isLive()) { toast("Switch to Text only to open saved sessions.", "warn"); return; }
    if (state.recording || state.transcribing || state.openingMic) return;
    try {
      const res = await api("/api/session/" + encodeURIComponent(id));
      state.eventSource?.close();
      state.eventSource = null;
      state.session = res.data;
      state.sessionID = id;
      state.items = [];

      try { localStorage.setItem(STORE_SESSION, id); } catch (_) {}
      await syncSessionModel();
      updateSessionTitle();
      render();
      connectEvents();
      await loadMessages();
      updateSessionTitle();
      window.dispatchEvent(new CustomEvent("max:session-changed", { detail: { id, title: state.session?.title || "" } }));
      toast("Session opened", "success", 2200);
    } catch (e) {
      toast("Could not open session: " + e.message, "error", 7000);
    }
  }

  async function setMode(mode) {
    mode = mode === "text" ? "text" : "live";
    if (mode === state.mode) return true;
    if (state.recording || state.openingMic || state.transcribing) { toast("Stop recording first.", "warn"); return false; }
    if (state.busy) { toast("Wait for the current task to finish before switching modes.", "warn"); return false; }
    if (mode === "text" && !state.model) { toast("Choose an operator model first.", "warn"); return false; }
    if (state.mode === "live" && live.active() && !(await live.stop())) return false;
    state.eventSource?.close();
    state.eventSource = null;
    state.sessionID = state.session = null;
    state.items = [];
    render();
    state.mode = mode;
    try { localStorage.setItem(STORE_MODE, mode); } catch (_) {}
    updateModelUI();
    updateComposerState();
    if (mode === "text") {
      try { await restoreSession(); } catch (e) { toast("Could not start a text session: " + e.message, "error", 7000); }
    }
    window.dispatchEvent(new CustomEvent("max:model-changed", { detail: { model: state.model, mode, target: "mode" } }));
    toast("Mode: " + (mode === "live" ? "Spoken realtime" : "Text only"), "success");
    return true;
  }

  window.MaxApp = {
    openSession,
    setMode,
    openModel: openModelModal,
    getModel: () => ({ ref: state.model, info: modelInfo(state.model), live: isLive(), mode: state.mode }),
    taskSnapshot: () => ({busy: state.busy, sessionID: state.sessionID, mode: state.mode,lastUser:state.items.slice().reverse().find(i=>i.kind==="user")?.text||""}),
    upsertTaskCard: card => {
      let item=state.items.find(i=>i.kind==="work" && i.id===card.id);
      if(item) Object.assign(item, card);
      else state.items.push({...card,kind:"work",anchor:state.items.filter(i=>i.kind==="user").length});
      scheduleRender();
    },
    active: () => !!(live && live.active()),
    stopLive: () => live ? live.end() : Promise.resolve(false),
  };

  function bindEvents() {
    document.addEventListener("ghost:models-refresh",()=>loadModels().then(refreshOperatorModel).catch(()=>{}));
    window.addEventListener("focus",()=>refreshOperatorModel().catch(()=>{}));
    document.addEventListener("visibilitychange",()=>{if(!document.hidden)refreshOperatorModel().catch(()=>{});});
    $("newChat").addEventListener("click", newChat);
    $("modelButton").addEventListener("click", openModelModal);
    $("modelTop").addEventListener("click", openModelModal);
    $("closeModel").addEventListener("click", closeModelModal);
    $("useModel").addEventListener("click", applyModel);
    $("modelSearch").addEventListener("input", renderModelList);
    $("toolsOnly").addEventListener("change", renderModelList);
    $("freeOnly").addEventListener("change", renderModelList);
    $("testedOnly")?.addEventListener("change",renderModelList);
    $("modelModal").addEventListener("click", (e) => {
      if (e.target === $("modelModal")) closeModelModal();
    });

    $("input").addEventListener("input", () => {
      resizeInput();
      updateComposerState();
    });
    $("input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage();
      }
    });
    $("sendButton").addEventListener("click", () => sendMessage());
    $("stopButton").addEventListener("click", stopCurrent);
    // Emergency stop (activity.js): also interrupt the running chat turn so the model stops planning.
    window.addEventListener("gx:estop", () => { if (state.busy && !isLive()) stopCurrent(); });
    window.addEventListener("gx:devmode", () => scheduleRender());
    $("micButton").addEventListener("click", toggleRecording);
    $("recordingStop").addEventListener("click", stopRecording);

    $("welcome").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-prompt]");
      if (btn) sendMessage(btn.dataset.prompt);
    });

    $("peekButton").addEventListener("click", openPeek);
    $("peekTop").addEventListener("click", openPeek);
    $("closePeek").addEventListener("click", closePeek);
    $("refreshPeek").addEventListener("click", refreshPeek);

    $("ghostRow").addEventListener("click", startMax);
    $("ocRow").addEventListener("click", startOpenCode);

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!$("modelModal").classList.contains("hidden")) {
          closeModelModal();
        } else if (!$("screenPanel").classList.contains("hidden")) {
          closePeek();
        } else if (isLive() && !$("keyDialog").open) {
          live.end();
        } else if (state.recording) {
          stopRecording();
        }
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (!$("modelModal").classList.contains("hidden")) closeModelModal();
        else openModelModal();
      }
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refreshStatus();
    });

    window.addEventListener("beforeunload", () => {
      if (state.stream) {
        try {
          state.stream.getTracks().forEach((t) => t.stop());
        } catch (_) {}
      }
      if (state.eventSource) {
        try {
          state.eventSource.close();
        } catch (_) {}
      }
    });
  }
})();
