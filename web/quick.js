(() => {
  const $ = id => document.getElementById(id);
  const input = $("input"), mic = $("micButton"), mode = $("mode"), reply = $("reply");
  let realtime = false, recorder, working = false, draft = "", timer, pending = false, spoken = "";
  function show(text, error = false) {
    reply.classList.toggle("error", error);
    reply.textContent = text;
    reply.scrollTop = reply.scrollHeight;
  }
  function update() {
    $("send").disabled = pending || working || !input.value.trim();
    mode.disabled = working;
    mic.disabled = (working && !recorder) || (pending && !realtime);
    const label = recorder ? "Stop and transcribe" : realtime ? "Toggle live microphone" : "Record a prompt";
    mic.title = label;
    mic.setAttribute("aria-label",label);
  }
  const live = window.MaxLive(msg => {
    if (msg.kind === "sent") {
      spoken = "";
      draft = msg.text;
      if (input.value.trim() === draft) input.value = "";
      show("Working…");
    } else if (msg.kind === "user") {
      show("Listening…");
    } else if (msg.kind === "tool") {
      show(msg.error || msg.name.replaceAll("_"," ") + " · " + msg.status, !!msg.error);
    } else if (msg.kind === "assistant") {
      spoken += msg.text;
      show(spoken);
    } else if (msg.kind === "error") {
      show(msg.text, true);
      if (!input.value) input.value = draft;
      pending = false;
    } else if (msg.kind === "done" || msg.kind === "interrupt") {
      if (spoken && !reply.classList.contains("error")) show(spoken);
      spoken = "";
      draft = "";
      pending = false;
      if (reply.textContent === "Working…") show("");
    }
    update();
  });
  mode.onclick = async () => {
    if (live.active() && !(await live.stop())) return;
    realtime = !realtime;
    mode.setAttribute("aria-pressed", String(realtime));
    mode.querySelector(".lbl").textContent = realtime ? "Live on" : "Live off";
    $("liveStatus").textContent = realtime ? "Mic off · Click mic to talk to Google" : "Gemini · Record to draft";
    update();
  };
  function finish() {
    MaxMeter.stop();
    clearTimeout(timer);
    recorder?.stream.getTracks().forEach(track => track.stop());
    recorder = null;
    working = false;
    mic.classList.remove("recording");
    $("liveStatus").textContent = "Gemini · Record to draft";
    update();
  }
  mic.onclick = async () => {
    if (realtime) return live.run();
    if (recorder) {
      if (recorder.state === "recording") recorder.stop();
      return;
    }
    working = true;
    live.silence();
    update();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({audio:true});
      const rec = recorder = new MediaRecorder(stream);
      const chunks = [];
      rec.ondataavailable = e => chunks.push(e.data);
      rec.onstop = async () => {
        MaxMeter.stop();
        stream.getTracks().forEach(track => track.stop());
        clearTimeout(timer);
        recorder = null;
        mic.classList.remove("recording");
        update();
        $("liveStatus").textContent = "Transcribing on this Mac…";
        try {
          const body = new Blob(chunks,{type:rec.mimeType});
          const res = await fetch("/api/transcribe",{method:"POST",body});
          const data = await res.json();
          if (!data.text) throw Error(data.error || "No speech detected.");
          input.value = [input.value.trim(), data.text].filter(Boolean).join(" ");
          input.focus();
        } catch (e) { show(e.message,true); }
        finally { finish(); }
      };
      rec.start(250);
      MaxMeter.start(stream);
      timer = setTimeout(()=>{if(rec.state === "recording") rec.stop();},299000);
      mic.classList.add("recording");
      $("liveStatus").textContent = "Recording locally · Click mic to stop";
      update();
    } catch (e) {
      stream?.getTracks().forEach(t=>t.stop());
      finish();
      show("Allow microphone access to record a prompt.",true);
    }
  };
  input.oninput = update;
  document.querySelector("form").onsubmit = async e => {
    e.preventDefault();
    if ($("send").disabled) return;
    pending = true;
    update();
    await live.run(input.value.trim());
  };
  input.onkeydown = e => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      document.querySelector("form").requestSubmit();
    }
  };
  window.addEventListener("pagehide",()=>recorder?.stream.getTracks().forEach(t=>t.stop()));
  update();
})();
