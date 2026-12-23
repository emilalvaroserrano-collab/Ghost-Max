/* Gemini Live model picker: fills every select[data-gx-live-model] from /api/live/models. */
(() => {
  "use strict";
  const selects = () => [...document.querySelectorAll("select[data-gx-live-model]")];
  let loading = false;

  async function load() {
    if (loading || !selects().length) return;
    loading = true;
    try {
      const data = await (await fetch("/api/live/models")).json();
      const models = Array.isArray(data.models) ? [...data.models] : [];
      // Provider supports Live-1 as an alias even if omitted from models.list.
      // Duplex is an Interactions-only model; it cannot open this Live WebSocket.
      const extras = [
        {id:"models/gemini-live-1",name:"gemini-live-1",description:"Verified Gemini Live WebSocket model"},
        {id:"models/gemini-live-duplex-1",name:"gemini-live-duplex-1 · Interactions API only",description:"Requires an Interactions API integration; unavailable in this Live WebSocket engine",unavailable:true}
      ];
      for (const extra of extras) {
        const index=models.findIndex(m=>m.id===extra.id);
        if(index<0) models.push(extra);
        else if(extra.unavailable) models[index]={...models[index],...extra};
      }
      for (const sel of selects()) {
        sel.replaceChildren(...models.map((m) => {
          const opt = document.createElement("option");
          opt.value = m.id;
          opt.textContent = (m.id === "models/gemini-live-1" ? "Max OS Live 1" : m.id === "models/gemini-live-duplex-1" ? "Max OS Live Duplex 1 · Interactions API only" : String(m.name || m.id).replace(/gemini/ig,"Max OS")) + (m.id === data.default ? " (default)" : "");
          opt.title = m.description || m.id;
          opt.disabled = !!m.unavailable;
          opt.selected = m.id === data.selected;
          return opt;
        }));
        sel.title = data.ok ? "Orchestrator Model (Gemini Live)" : data.error;
        sel.dataset.error = data.ok ? "" : "true";
      }
    } catch (_) {
      selects().forEach((s) => { s.title = "Could not load Max OS Live models"; });
    } finally {
      loading = false;
    }
  }

  document.addEventListener("change", async (e) => {
    const sel = e.target.closest("select[data-gx-live-model]");
    if (!sel) return;
    const model = sel.value;
    try {
      const res = await fetch("/api/live/model", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || "Could not switch model");
      selects().forEach((s) => { s.value = data.model; });
      document.dispatchEvent(new CustomEvent("ghost:live-model", { detail: { model: data.model } }));
    } catch (err) {
      alert(err.message);
      load();
    }
  });

  document.addEventListener("ghost:key", load);
  window.GhostLiveModel = { load };
  load();
})();
