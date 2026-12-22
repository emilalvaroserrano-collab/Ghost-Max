(() => {
  const base = window.MaxLive;
  const orb = document.getElementById("orbButton");
  const focus = document.getElementById("orbFocus");
  const reply = document.getElementById("reply");
  const view = (on) => {
    document.body.classList.toggle("orb-mode", on);
    if (on) { orb.focus(); reply.scrollTop = reply.scrollHeight; }
    else document.getElementById("liveEnd").focus()
  };
  orb.onclick = () => view(false);
  focus.onclick = () => view(true);
  window.MaxLive = (handler) => {
    let role = "",
      heard = "",
      live;
    live = base((msg) => {
      handler(msg);
      if (msg.kind === "user") {
        if (role !== "user") heard = "";
        heard += msg.text || "";
        if (heard) {
          reply.classList.remove("error");
          reply.textContent = heard;
        }
        role = "user";
      } else if (msg.kind === "assistant") role = "assistant";
      else if (msg.kind === "tool") {
        role = "tool";
        if (!msg.error) reply.textContent = "";
      } else if (msg.kind === "done" || msg.kind === "interrupt") role = "";
      if (msg.kind === "assistant" && msg.text && document.body.classList.contains("orb-mode") && reply.textContent.endsWith(msg.text)) {
        const full = reply.textContent;
        reply.textContent = full.slice(0, -msg.text.length);
        const current = document.createElement("span");
        current.className = "karaoke-current";
        current.textContent = msg.text;
        reply.appendChild(current);
      }
      if (document.body.classList.contains("orb-mode")) reply.scrollTop = reply.scrollHeight;
      if (live) {
        focus.classList.toggle("hidden", !live.active());
        if (!live.active()) document.body.classList.remove("orb-mode");
      }
    });
    return {
      ...live,
      run: async (...args) => {
        await live.run(...args);
        focus.classList.toggle("hidden", !live.active());
        if (
          live.active() &&
          (args[0] ||
            document
              .getElementById("micButton")
              .classList.contains("recording"))
        )
          view(true);
      },
    };
  };
})();
