/* Native-mobile behaviour for the full view: slide-in menu and bottom tab bar. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const app = $("app");
  const backdrop = $("menuBackdrop");
  const button = $("menuButton");
  if (!app || !backdrop || !button) return;

  function setMenu(open) {
    app.classList.toggle("menu-open", open);
    backdrop.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
  }

  button.addEventListener("click", () => setMenu(!app.classList.contains("menu-open")));
  backdrop.addEventListener("click", () => setMenu(false));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && app.classList.contains("menu-open")) {
      e.stopImmediatePropagation();
      setMenu(false);
    }
  }, true);
  // Close the sheet after choosing anything inside it.
  $("sidebar")?.addEventListener("click", (e) => {
    if (e.target.closest("button, a") && matchMedia("(max-width: 760px)").matches) setMenu(false);
  });

  document.querySelector(".bottom-nav")?.addEventListener("click", (e) => {
    const b = e.target.closest("[data-nav]");
    if (!b) return;
    const action = b.dataset.nav;
    if (action === "new") $("newChat")?.click();
    if (action === "model") $("modelTop")?.click();
    if (action === "menu") setMenu(true);
  });

  // Swipe from the left edge opens the menu; swipe left closes it.
  let startX = null, startY = 0;
  document.addEventListener("touchstart", (e) => {
    const t = e.touches[0];
    startX = t.clientX; startY = t.clientY;
  }, { passive: true });
  document.addEventListener("touchend", (e) => {
    if (startX === null || !matchMedia("(max-width: 760px)").matches) return;
    const t = e.changedTouches[0];
    const dx = t.clientX - startX, dy = Math.abs(t.clientY - startY);
    if (dy < 40 && startX < 24 && dx > 70) setMenu(true);
    if (dy < 40 && dx < -70 && app.classList.contains("menu-open")) setMenu(false);
    startX = null;
  }, { passive: true });

  matchMedia("(max-width: 760px)").addEventListener?.("change", (m) => { if (!m.matches) setMenu(false); });
})();
