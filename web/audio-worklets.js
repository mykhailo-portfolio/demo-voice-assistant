// Microphone in, agent's voice out. Both run on the audio thread.

const IN_RATE = 16000;       // what the model hears
const CHUNK = 640;           // 40 ms of it

class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / IN_RATE;
    this.chunk = new Int16Array(CHUNK);
    this.filled = 0;
    this.position = 0;
    this.sum = 0;
    this.count = 0;
  }

  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (const sample of input) {
      this.sum += sample;                       // average the samples that fall into one output sample
      this.count += 1;
      this.position += 1;
      if (this.position < this.step) continue;
      this.position -= this.step;
      const value = Math.max(-1, Math.min(1, this.sum / this.count));
      this.sum = 0;
      this.count = 0;
      this.chunk[this.filled++] = value * 32767;
      if (this.filled === CHUNK) {
        this.port.postMessage(this.chunk.buffer, [this.chunk.buffer]);
        this.chunk = new Int16Array(CHUNK);
        this.filled = 0;
      }
    }
    return true;
  }
}

// Plays a queue of audio pieces and markers of where each answer begins, and says
// how much of the current answer has really been played.
class Player extends AudioWorkletProcessor {
  constructor() {
    super();
    this.queue = [];
    this.offset = 0;
    this.answer = 0;
    this.samples = 0;
    this.sinceReport = 0;
    this.silent = 0;
    this.playing = false;
    this.port.onmessage = ({ data }) => {
      if (data.type === "audio") this.queue.push(data.samples);
      else if (data.type === "answer") this.queue.push({ answer: data.id });
      else if (data.type === "flush") {         // interrupted: say where, drop the rest
        this.report(true);
        this.queue = [];
        this.offset = 0;
      }
    };
  }

  report(flushed = false) {
    if (this.samples || flushed) {
      this.port.postMessage({ type: "played", answer: this.answer,
                              ms: Math.round(this.samples * 1000 / sampleRate), flushed });
    }
    this.sinceReport = 0;
  }

  setPlaying(on) {
    if (on === this.playing) return;
    this.playing = on;
    this.port.postMessage({ type: "playing", on });
  }

  process(_, outputs) {
    const out = outputs[0][0];
    let written = 0;
    while (written < out.length && this.queue.length) {
      const head = this.queue[0];
      if (head.answer !== undefined) {
        this.report();
        this.answer = head.answer;
        this.samples = 0;
        this.queue.shift();
        continue;
      }
      const n = Math.min(out.length - written, head.length - this.offset);
      out.set(head.subarray(this.offset, this.offset + n), written);
      written += n;
      this.offset += n;
      this.samples += n;
      if (this.offset === head.length) {
        this.queue.shift();
        this.offset = 0;
      }
    }
    if (written) {
      this.silent = 0;
      this.setPlaying(true);
      this.sinceReport += out.length;
      if (this.sinceReport >= sampleRate / 10) this.report();
    } else if (this.playing) {
      this.silent += out.length;
      if (this.silent > sampleRate * 0.3) {     // a gap between pieces is not the end
        this.report();
        this.setPlaying(false);
      }
    }
    return true;
  }
}

registerProcessor("capture", Capture);
registerProcessor("player", Player);
