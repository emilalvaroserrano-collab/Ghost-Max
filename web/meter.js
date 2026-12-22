// The same stream feeds the recorder (or Live) and this silent analyser.
window.MaxMeter = (() => {
  const box = document.getElementById("micMeter");
  const time = box.querySelector("time");
  const canvas = box.querySelector("canvas");
  const pen = canvas.getContext("2d");
  let frame, context, source, owned;
  function stop() {
    cancelAnimationFrame(frame);
    source?.disconnect();
    if (owned) context?.close();
    context = source = null;
    box.hidden = true;
  }
  function start(stream, liveContext) {
    stop();
    box.hidden = false;
    const startTime = performance.now();
    const history = new Float32Array(84);
    let last = -Infinity;
    let analyser, samples;
    try {
      owned = !liveContext;
      context = liveContext || new AudioContext();
      context.resume().catch(() => {});
      source = context.createMediaStreamSource(stream);
      analyser = context.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);
      samples = new Float32Array(analyser.fftSize);
    } catch {
      analyser = null;
      box.querySelector("span").textContent = "Meter unavailable";
    }
    function draw(now) {
      frame = requestAnimationFrame(draw);
      if (now - last < 32) return;
      last = now;
      const seconds = Math.floor((now-startTime)/1000);
      time.textContent = `${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,"0")}`;
      if (!analyser) return;
      analyser.getFloatTimeDomainData(samples);
      let power = 0;
      for (const s of samples) power += s*s;
      const rms = Math.sqrt(power/samples.length);
      const level = Math.max(0, Math.min(1, (20*Math.log10(rms+1e-7)+56)/48));
      history.copyWithin(0,1);
      history[history.length-1] = level;
      pen.clearRect(0,0,canvas.width,canvas.height);
      pen.lineWidth = 5;
      pen.lineCap = "round";
      for (let i=0; i<history.length; i++) {
        const h = history[i]*25;
        pen.strokeStyle = `rgba(255,134,161,${0.38+0.62*i/history.length})`;
        pen.beginPath();
        pen.moveTo(i*8+4,30-h);
        pen.lineTo(i*8+4,30+h+0.5);
        pen.stroke();
      }
    }
    draw(startTime);
  }
  window.addEventListener("pagehide",stop);
  return {start,stop};
})();
