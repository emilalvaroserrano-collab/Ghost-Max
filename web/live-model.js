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
      for (const sel of selects()) {
        sel.replaceChildren(...data.models.map((m) => {
          const opt = document.createElement("option");
          opt.value = m.id;
          opt.textContent = m.name + (m.id === data.default ? " (default)" : "");
          opt.title = m.description || m.id;
          opt.selected = m.id === data.selected;
          return opt;
        }));
        sel.title = data.ok ? "Orchestrator Model (Gemini Live)" : data.error;
        sel.dataset.error = data.ok ? "" : "true";
      }
    } catch (_) {
      selects().forEach((s) => { s.title = "Could not load Gemini models"; });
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
