window.MaxLive = (onEvent) => {
  const $ = id => document.getElementById(id);
  let socket, audio, output, mic, stream, key = "", playAt = 0, generation = 0, label = "Gemini Live";
  // One live session can be a voice call, text-only, or both. Only a voice call shows call UI;
  // these state events let the mobile/desktop controllers follow the real lifecycle without
  // opening a second connection or duplicating capture/playback.
  let callVoice = false, voiceStartedAt = null, voicePhase = "idle", stopReason = "", lastEndReason = "";
  function snapshot() {
    return { voiceCall: callVoice, active: wanted, phase: voicePhase, micWanted, micOn: !!(stream && micWanted),
      speakerOn, startedAt: voiceStartedAt, reason: lastEndReason || stopReason || "", label };
  }
  function notify() {
    const s = snapshot();
    window.MaxLiveState = s;
    try { window.dispatchEvent(new CustomEvent("max:live-state", { detail: s })); } catch (_) {}
  }
  // The session stays wanted until the user confirms Stop: backgrounding, sleep or a dropped
  // connection only pause it, and it reconnects (with the mic, if it was on) automatically.
  // Errors that retrying cannot fix: stop and tell the user instead of reconnecting forever.
  const FATAL = /quota|API key|key\b|permission|denied|not allowed/i;
  // The server says whether an error is fatal (close code 4001 / {fatal:true}); the regex is only a
  // fallback for errors that never reached the server (e.g. the page's own checks).
  const isFatal = (error) => typeof error?.fatal === "boolean" ? error.fatal : FATAL.test(error?.message || "");
  const CLOSE_FATAL = 4001;
  let wanted = false, micWanted = false, retry = 0, retryTimer = null, wakeLock = null, keepAlive = null, endedByServer = false;
  // Gemini session-resumption handle: a reconnect sends it back so the conversation continues.
  let resumeHandle = null, outRate = 24000, micAt16k = true;
  const playing = new Set();
  window.MaxLiveAudioBusy = () => playing.size > 0;
  let speakerOn = true;
  try { speakerOn = localStorage.getItem("ghost.liveSpeaker") !== "0"; } catch (_) {}
  const speaker = $("speaker");
  function setSpeaker(enabled) {
    speakerOn = enabled;
    try { localStorage.setItem("ghost.liveSpeaker", enabled ? "1" : "0"); } catch (_) {}
    if (!enabled) silence();
    const title = enabled ? "Mute Max" : "Unmute Max";
    const sound = enabled
      ? "M15 8a6 6 0 0 1 0 8M18 5a10 10 0 0 1 0 14"
      : "M16 9l6 6m0-6-6 6";
    const icon = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 9h4l5-4v14l-5-4H3z"/><path d="${sound}"/></svg>`;
    if (speaker) {
      speaker.title = title;
      speaker.setAttribute("aria-label", title);
      speaker.setAttribute("aria-pressed", String(enabled));
      speaker.innerHTML = icon;
    }
    document.querySelectorAll("[data-max-speaker]").forEach(b => {
      b.title = title;
      b.setAttribute("aria-label", title);
      b.setAttribute("aria-pressed", String(enabled));
      const slot = b.querySelector(".speaker-icon");
      if (slot) slot.innerHTML = icon;
    });
    notify();
  }
  if (speaker) speaker.onclick = () => setSpeaker(!speakerOn);
  document.addEventListener("click",e=>{const b=e.target.closest("[data-max-speaker]");if(b&&!b.disabled)setSpeaker(!speakerOn)});
  setSpeaker(speakerOn);
  const liveToggle = $("liveToggle");
  function syncLiveToggle(text="") {
    if (!liveToggle) return;
    const state = wanted ? (/connect(ing|ion lost|ion closed)/i.test(text) ? "connecting" : "on") : "off";
    liveToggle.dataset.state = state;
    liveToggle.setAttribute("aria-pressed", String(wanted));
    const title = state === "off" ? "Start live voice" : state === "connecting" ? "Connecting — tap to end" : "End live voice";
    liveToggle.title = title; liveToggle.setAttribute("aria-label", title);
  }
  const status = text => { $("liveStatus").textContent = text; syncLiveToggle(text); };
  let sharing = true;
  try { sharing = localStorage.getItem("ghost.liveScreen") !== "0"; } catch (_) {}
  function showSharing(on) {
    sharing = on;
    document.querySelectorAll("[data-gx-share]").forEach(b => {
      b.setAttribute("aria-pressed", String(on));
      b.title = on ? "Screen sharing on: Gemini sees your screen live. Click to stop." : "Screen sharing off. Click to let Gemini see your screen live.";
    });
  }
  showSharing(sharing);
  let reading = true;
  try { reading = localStorage.getItem("ghost.liveOcr") !== "0"; } catch (_) {}
  function showReading(on, note) {
    reading = on;
    document.querySelectorAll("[data-gx-ocr]").forEach(b => {
      b.setAttribute("aria-pressed", String(on));
      b.title = (on ? "Screen text on: Gemini also gets the exact on-screen text (OCR) while sharing." : "Screen text off: Gemini only sees the video.") + (note ? " " + note : "");
    });
  }
  showReading(reading);
  document.addEventListener("click", e => {
    if (!e.target.closest("[data-gx-ocr]")) return;
    e.preventDefault();
    showReading(!reading);
    try { localStorage.setItem("ghost.liveOcr", reading ? "1" : "0"); } catch (_) {}
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ocr: reading}));
  });
  document.addEventListener("click", e => {
    if (!e.target.closest("[data-gx-share]")) return;
    e.preventDefault();
    showSharing(!sharing);
    try { localStorage.setItem("ghost.liveScreen", sharing ? "1" : "0"); } catch (_) {}
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({screen: sharing}));
  });

  // -- stop confirmation ------------------------------------------------------------
  const confirmDialog = document.createElement("dialog");
  confirmDialog.className = "gx-keydialog gx-confirm";
  confirmDialog.innerHTML = `<form method="dialog">
      <h2>Stop the live session?</h2>
      <p class="gx-muted">Max keeps listening and working in the background until you stop it. Stopping ends the conversation with Gemini and turns off the microphone and screen sharing.</p>
      <div class="gx-row"><span class="gx-grow"></span>
        <button value="keep" class="gx-btn" autofocus>Keep running</button>
        <button value="stop" class="gx-btn gx-danger">Stop</button></div></form>`;
  document.body.append(confirmDialog);
  function confirmStop() {
    if (!wanted && !socket) return Promise.resolve(true);
    return new Promise(resolve => {
      confirmDialog.returnValue = "keep";
      confirmDialog.onclose = () => resolve(confirmDialog.returnValue === "stop");
      confirmDialog.showModal();
    });
  }

  function silence() {
    for (const source of playing) source.stop();
    playing.clear();
    playAt = 0;
  }
  function play(data) {
    if (!speakerOn || !output || data.byteLength < 2) return;
    const samples = new Int16Array(data, 0, data.byteLength >> 1);   // 16-bit LE mono PCM
    const buffer = output.createBuffer(1, samples.length, outRate);
    const channel = buffer.getChannelData(0);
    for (let i=0; i<samples.length; i++) channel[i] = samples[i]/32768;
    const source = output.createBufferSource();
    source.buffer = buffer;
    source.connect(output.destination);
    playing.add(source);
    source.onended = () => playing.delete(source);
    playAt = Math.max(playAt, output.currentTime);
    source.start(playAt);
    playAt += buffer.duration;
  }
  function releaseMic() {
    if (stream) MaxMeter.stop();
    stream?.getTracks().forEach(t => t.stop());
    stream = null;
    if (mic) {
      mic.port.onmessage = null;
      mic.disconnect();
      mic = null;
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({end:true}));
    }
    $("micButton").classList.remove("recording");
  }
  function mute() {
    micWanted = false;
    releaseMic();
    status(`${label} · Mic off`);
    mediaState();
    notify();
  }

  // -- keep running in the background -----------------------------------------------
  async function holdWakeLock() {
    if (!wanted || wakeLock || document.visibilityState !== "visible" || !navigator.wakeLock) return;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => { wakeLock = null; });
    } catch (_) { wakeLock = null; }
  }
  function startKeepAlive() {
    // A near-silent tone keeps the audio session (and with it the tab) active when backgrounded.
    if (keepAlive || !output) return;
    try {
      const src = output.createConstantSource();
      const gain = output.createGain();
      gain.gain.value = 0.0001;
      src.connect(gain).connect(output.destination);
      src.start();
      keepAlive = src;
    } catch (_) { keepAlive = null; }
  }
  function mediaState() {
    if (!("mediaSession" in navigator)) return;
    try {
      navigator.mediaSession.metadata = wanted ? new MediaMetadata({title: "Max · " + label, artist: micWanted ? "Listening" : "Mic off"}) : null;
      navigator.mediaSession.playbackState = wanted ? (micWanted ? "playing" : "paused") : "none";
      navigator.mediaSession.setActionHandler("pause", wanted ? () => mute() : null);
      navigator.mediaSession.setActionHandler("play", wanted ? () => run() : null);
    } catch (_) {}
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible" || !wanted) return;
    holdWakeLock();
    audio?.resume?.();
    output?.resume?.();
    if (!socket || socket.readyState > WebSocket.OPEN) reconnect(true);
  });
  window.addEventListener("online", () => { if (wanted && !socket) reconnect(true); });

  // -- teardown -------------------------------------------------------------------------
  function closeSocket() {
    const old = socket;
    socket = null;
    old?.close();
  }
  function teardown() {
    generation++;
    clearTimeout(retryTimer);
    closeSocket();
    releaseMic();
    silence();
    try { keepAlive?.stop(); } catch (_) {}
    keepAlive = null;
    audio?.close();
    output?.close();
    output = null;
    audio = null;
  }
  function end() {
    const endedVoice = callVoice || voicePhase === "connecting" || voicePhase === "connected" || voicePhase === "reconnecting";
    lastEndReason = stopReason || "ended";
    wanted = false;
    micWanted = false;
    resumeHandle = null;
    endedByServer = false;
    callVoice = false;
    voiceStartedAt = null;
    voicePhase = endedVoice ? "ended" : "idle";
    teardown();
    wakeLock?.release?.();
    wakeLock = null;
    $("liveEnd").classList.add("hidden");
    status("Gemini Live · " + label);
    mediaState();
    notify();
    stopReason = "";
    onEvent({kind:"done"});
  }
  async function stop() {
    if (!(await confirmStop())) return false;
    end();
    return true;
  }
  $("liveEnd").onclick = stop;
  if ($("liveKey")) $("liveKey").onclick = () => {
    $("keyDialog").returnValue = "cancel";
    $("keyDialog").showModal();
  };
  if ($("keyDialog")) $("keyDialog").onclose = () => {
    if ($("keyDialog").returnValue === "save") {
      end();
      key = $("keyInput").value.trim();
      status(key ? "Key set for this tab" : "Gemini Live · " + label);
    }
    $("keyInput").value = "";
  };
  document.addEventListener("ghost:live-model", (e) => {
    label = (e.detail?.model || "").replace(/^models\//, "") || label;
    resumeHandle = null;   // a handle only resumes a session of the same model
    if (wanted) {
      onEvent({kind:"error", text:`Switching to ${label}…`});
      reconnect(true);
    }
  });

  // -- connection -----------------------------------------------------------------------
  function reconnect(now, why) {
    if (!wanted) return;
    voicePhase = "reconnecting";
    notify();
    clearTimeout(retryTimer);
    closeSocket();
    releaseMic();
    // Exponential backoff (1 s … 30 s) with jitter so many tabs don't retry in lockstep.
    const cap = Math.min(30000, 1000 * 2 ** Math.min(retry, 5));
    const delay = now ? 0 : Math.round(cap / 2 + Math.random() * cap / 2);
    retry++;
    status(`${why ? why + " · " : ""}Reconnecting${delay ? " in " + Math.round(delay / 1000) + "s" : ""}…`);
    retryTimer = setTimeout(async () => {
      if (!wanted) return;
      const id = generation;
      try {
        await connect(id);
        if (id !== generation || !wanted) return;
        retry = 0;
        if (micWanted) await startMic(id);
      } catch (error) {
        if (!wanted || id !== generation) return;
        if (isFatal(error)) {
          end();
          onEvent({kind:"error", text:error.message});
        } else {
          reconnect(false, error.message);
        }
      }
    }, delay);
  }

  async function connect(id) {
    if (socket?.readyState === WebSocket.OPEN) return;
    if (!audio || audio.state === "closed") audio = new AudioContext(micAt16k ? {sampleRate:16000} : undefined);
    if (!output || output.state === "closed") output = new AudioContext({sampleRate:24000});
    await Promise.all([audio.resume(),output.resume()]);
    const info = await (await fetch("/api/live")).json();
    if ($("liveKey")) $("liveKey").classList.toggle("hidden", info.configured);
    if (id !== generation) return;
    if (!info.configured && !key) {
      end();
      if (window.GhostKey) {
        window.GhostKey.open();
        throw Error("Add your Gemini API key (key icon), then try again.");
      }
      if (!$("liveKey")) throw Error("Set a Gemini API key in Full view.");
      $("liveKey").click();
      return;
    }
    if (!info.port) throw Error("Live service unavailable. Reload Max.");
    wanted = true;
    startKeepAlive();
    holdWakeLock();
    status("Connecting to Gemini…");
    $("liveEnd").classList.remove("hidden");
    await new Promise((resolve,reject) => {
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      const ws = socket = new WebSocket(`${scheme}://${location.host}/api/live/ws`);
      ws.binaryType = "arraybuffer";
      let ready = false;
      const timeout = setTimeout(()=>reject(Error("Gemini connection timed out.")),25000);
      ws.onopen = () => ws.send(JSON.stringify({key, screen: sharing, ocr: reading, resume: resumeHandle || undefined, directConversation:true}));
      let serverError = null;
      ws.onmessage = e => {
        if (ws !== socket) return;
        if (typeof e.data !== "string") return play(e.data);
        const msg = JSON.parse(e.data);
        if (msg.kind === "ended") {
          // The server ended the live session on purpose (e.g. "stop listening"): do not reconnect.
          endedByServer = true;
          stopReason = "server";
          end();
          return;
        }
        if (msg.kind === "resume") {
          resumeHandle = msg.handle;
          return;
        }
        if (msg.kind === "audio") {
          outRate = msg.rate || 24000;
          return;
        }
        if (msg.kind === "link") {
          // The server is reconnecting to Gemini on its own; this tab's connection stays up.
          if (msg.state === "reconnecting") {
            status(`Gemini connection lost (${msg.reason}) · reconnecting ${msg.attempt}/${msg.of}…`);
            voicePhase = "reconnecting";
          } else {
            status(`${label} · ${msg.state === "resumed" ? "Reconnected" : "Reconnected (new session)"} · ${micWanted ? "Listening" : "Mic off"}`);
            if (wanted) voicePhase = callVoice ? "connected" : "connected";
          }
          notify();
          console.info("[Gemini Live] link", msg);
          return;
        }
        if (msg.kind === "warning") {
          console.warn("[Gemini Live]", msg.text);
          return;
        }
        if (msg.kind === "ocr") {
          showReading(reading, `Last update: ${msg.items} text items.`);
          return;
        }
        if (msg.kind === "screen") {
          showSharing(msg.on);
          if (typeof msg.ocr === "boolean") showReading(msg.ocr);
          if (msg.error) onEvent({kind:"error", text:msg.error});
          return;
        }
        if (msg.kind === "ready") {
          clearTimeout(timeout);
          ready = true;
          outRate = msg.out_rate || 24000;
          if (msg.model) label = msg.model.replace(/^models\//, "");
          status(`${label} · ${micWanted ? "Listening" : "Mic off"}`);
          if (callVoice) {
            if (!voiceStartedAt) voiceStartedAt = Date.now();
            voicePhase = "connected";
          }
          mediaState();
          notify();
          resolve();
        } else if (msg.kind === "error" && !ready) {
          clearTimeout(timeout);
          serverError = msg;
          reject(Object.assign(Error(msg.text), {fatal: msg.fatal}));
        } else {
          if (msg.kind === "error") serverError = msg;
          if (msg.kind === "interrupt" || msg.kind === "quiet") silence();
          onEvent(msg);
        }
      };
      ws.onclose = (e) => {
        clearTimeout(timeout);
        if (endedByServer) { endedByServer = false; return; }
        const why = e.reason || serverError?.text || `connection closed (code ${e.code})`;
        const fatal = e.code === CLOSE_FATAL || serverError?.fatal === true;
        console.warn(`[Gemini Live] closed code=${e.code} clean=${e.wasClean} reason=${e.reason || "-"}`);
        if (ws === socket) {
          socket = null;
          if (wanted && ready) {
            if (fatal) {          // the error message was already shown via onEvent
              end();
              if (!serverError) onEvent({kind:"error", text: why});
            } else {
              reconnect(false, `Disconnected: ${why}`);   // dropped mid-session: come back by itself
            }
          }
        }
        reject(Object.assign(Error(serverError?.text || `Live connection closed (code ${e.code}${e.reason ? ": " + e.reason : ""}).`),
          fatal ? {fatal: true} : {}));
      };
    });
  }

  async function startMic(id) {
    if (!audio.__loaded) {
      await audio.audioWorklet.addModule("/pcm.js");
      if (id !== generation) return;
      audio.__loaded = true;
    }
    const media = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true}});
    if (id !== generation) return media.getTracks().forEach(t=>t.stop());
    let source;
    try {
      source = audio.createMediaStreamSource(media);
    } catch (error) {
      // Some browsers (Firefox) can't feed a mic into a 16 kHz context: use the device rate and
      // let the worklet resample to 16 kHz.
      if (error.name !== "NotSupportedError") throw error;
      console.info("[Gemini Live] mic needs the device sample rate; resampling to 16 kHz in the worklet");
      micAt16k = false;
      await audio.close();
      audio = new AudioContext();
      await audio.audioWorklet.addModule("/pcm.js");
      audio.__loaded = true;
      if (id !== generation) return media.getTracks().forEach(t=>t.stop());
      source = audio.createMediaStreamSource(media);
    }
    stream = media;
    mic = new AudioWorkletNode(audio, "ghost-mic", {channelCount: 1, channelCountMode: "explicit"});
    mic.port.onmessage = e => {
      if (socket?.readyState === WebSocket.OPEN && socket.bufferedAmount < 32000) socket.send(e.data);
    };
    source.connect(mic).connect(audio.destination);
    MaxMeter.start(media, audio);
    // A track ending (e.g. the OS took the mic) is not a stop: reacquire it when possible.
    media.getAudioTracks()[0].onended = () => { releaseMic(); if (wanted && micWanted) setTimeout(() => startMic(generation).catch(() => {}), 1500); };
    micWanted = true;
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({conversationFocus:true}));
    callVoice = true;
    if (!voiceStartedAt) voiceStartedAt = Date.now();
    voicePhase = "connected";
    $("micButton").classList.add("recording");
    status("Listening · Click mic to mute");
    mediaState();
    notify();
  }

  let opening = false;
  if (liveToggle) {
    liveToggle.onclick = async () => {
      if (wanted) { await stop(); return; }
      if (opening) return;
      liveToggle.dataset.state = "connecting";
      liveToggle.setAttribute("aria-label", "Starting live voice");
      try { await run(); }
      finally { if (!wanted) syncLiveToggle(); }
    };
  }
  syncLiveToggle();
  async function run(text, tool) {
    if (opening) return;
    if (!text && stream) return mute();
    if (!text) {
      lastEndReason = "";
      callVoice = true;
      if (voicePhase !== "reconnecting") voicePhase = "connecting";
      notify();
    }
    opening = true;
    const id = generation;
    try {
      await connect(id);
      if (id !== generation) return;
      if (text) {
        const selection=Array.isArray(tool)?{tools:tool}:tool?{tool}:{};
        socket.send(JSON.stringify({text,...selection}));
        onEvent({kind:"sent",text,...selection});
      } else {
        await startMic(id);
      }
    } catch (error) {
      if (id === generation) {
        if (wanted && socket === null && !isFatal(error)) {
          reconnect(false, error.message);
        } else {
          end();
        }
        onEvent({kind:"error",text:error.message});
      }
    } finally { opening = false; }
  }
  return {run, end: stop, stop, forceEnd: end, silence, active: () => wanted,
    state: () => snapshot(), toggleSpeaker: () => setSpeaker(!speakerOn)};
};
