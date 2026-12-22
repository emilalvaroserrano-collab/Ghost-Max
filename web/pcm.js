// Mic -> Gemini Live input format: 16-bit little-endian mono PCM at 16 kHz, posted in 1024-sample
// (64 ms) chunks. The AudioContext normally runs at 16 kHz already; when the browser won't do that
// (Firefox can't connect a mic to a 16 kHz context), the worklet averages down from the context rate.
const TARGET_RATE = 16000;

class MicPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = new Int16Array(1024);
    this.index = 0;
    this.step = sampleRate / TARGET_RATE;   // input samples per output sample
    this.pos = 0;
    this.sum = 0;
    this.count = 0;
  }
  push(value) {
    const v = Math.max(-1, Math.min(1, value));
    this.samples[this.index++] = v < 0 ? v * 32768 : v * 32767;
    if (this.index === this.samples.length) {
      this.port.postMessage(this.samples.buffer);   // structured clone: the buffer stays ours
      this.index = 0;
    }
  }
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    if (this.step === 1) {
      for (const value of channel) this.push(value);
    } else if (this.step > 1) {
      for (const value of channel) {   // box-filter decimation: average each output interval
        this.sum += value;
        this.count++;
        if (++this.pos >= this.step) {
          this.pos -= this.step;
          this.push(this.sum / this.count);
          this.sum = 0;
          this.count = 0;
        }
      }
    } else {
      for (const value of channel) {   // context slower than 16 kHz: repeat samples
        for (; this.pos < 1; this.pos += this.step) this.push(value);
        this.pos -= 1;
      }
    }
    return true;
  }
}
registerProcessor("ghost-mic", MicPCM);
