/* Gemini API key: any [data-gx-key] button opens a dialog that stores the key on the Mac. */
(() => {
  "use strict";
  const dialog = document.createElement("dialog");
  dialog.className = "gx-keydialog";
  dialog.innerHTML = `
    <form method="dialog">
      <h2>Gemini API key</h2>
      <p class="gx-muted" data-status>Checking…</p>
      <input type="password" name="key" placeholder="Paste your Gemini API key" autocomplete="off" spellcheck="false" aria-label="Gemini API key">
      <p class="gx-muted">Saved on the Mac in ~/.ghostpointer/.gemini-key (only readable by you). It is never sent back to the browser. Google API charges may apply.</p>
      <p class="gx-error" data-error></p>
      <div class="gx-row">
        <button type="button" class="gx-btn" data-remove>Remove key</button>
        <span class="gx-grow"></span>
        <button type="button" class="gx-btn" data-cancel>Cancel</button>
        <button type="submit" class="gx-btn gx-primary">Save key</button>
      </div>
    </form>`;
  document.body.append(dialog);
  const form = dialog.querySelector("form");
  const input = form.elements.key;
  const status = dialog.querySelector("[data-status]");
  const error = dialog.querySelector("[data-error]");
  const removeBtn = dialog.querySelector("[data-remove]");

  function mark(configured) {
    document.querySelectorAll("[data-gx-key]").forEach((b) => {
      b.dataset.configured = String(configured);
      b.title = configured ? "Gemini API key saved · change it" : "Add your Gemini API key";
    });
  }

  async function refresh() {
    try {
      const info = await (await fetch("/api/live")).json();
      mark(info.configured);
      removeBtn.hidden = info.source !== "file";
      status.textContent = info.source === "env"
        ? "Using GEMINI_API_KEY from the server environment."
        : info.configured ? "A key is saved on this Mac. Paste a new one to replace it." : "No key saved yet.";
      return info;
    } catch (_) {
      status.textContent = "Could not reach Ghost.";
      return null;
    }
  }

  async function send(key) {
    error.textContent = "";
    try {
      const res = await fetch("/api/live/key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) throw new Error(data.error || `Failed (${res.status})`);
      input.value = "";
      await refresh();
      dialog.close();
      document.dispatchEvent(new CustomEvent("ghost:key", { detail: { configured: data.configured } }));
    } catch (e) {
      error.textContent = e.message;
    }
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const key = input.value.trim();
    if (!key) { error.textContent = "Paste a key first."; return; }
    send(key);
  });
  removeBtn.addEventListener("click", () => { if (confirm("Remove the saved Gemini API key?")) send(""); });
  dialog.querySelector("[data-cancel]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { input.value = ""; error.textContent = ""; });

  function open() {
    refresh();
    dialog.showModal();
    input.focus();
  }

  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-gx-key]")) { e.preventDefault(); open(); }
  });
  window.GhostKey = { open, refresh };
  refresh();
})();
