export function chooseLocalVoice(voices) {
  return (Array.isArray(voices) ? voices : []).find((voice) => voice?.localService === true) || null;
}

export function filterSpeechText(text) {
  return String(text ?? "")
    .replace(/```[\s\S]*?(?:```|$)/g, " ")
    .replace(/`[^`\n]*(?:`|$)/g, " ")
    .replace(/(?:^|\n)(?: {4}|\t)[^\n]*(?:\n|$)/g, " ")
    .replace(/-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/gi, " ")
    .replace(/\b(?:https?:\/\/|www\.)[^\s<>()]+/gi, " ")
    .replace(/(["']?)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|passwd|secret|credential|authorization)\1\s*[:=]\s*["']?[^\s,;}"']+["']?/gi, " ")
    .replace(/\b(?:sk|pk|ghp|github_pat|xox[baprs])_[A-Za-z0-9_-]{12,}\b/gi, " ")
    .replace(/\bAKIA[0-9A-Z]{16}\b/g, " ")
    .replace(/\bBearer\s+[A-Za-z0-9._~+/-]+=*/gi, " ")
    .replace(/\b(?=[A-Za-z0-9_+/=-]{24,}\b)(?=[A-Za-z0-9_+/=-]*[A-Z])(?=[A-Za-z0-9_+/=-]*[a-z])(?=[A-Za-z0-9_+/=-]*\d)[A-Za-z0-9_+/=-]+\b/g, " ")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+/gi, " ")
    .replace(/[#*_~>|]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function splitSentences(text) {
  return String(text || "").match(/[^.!?]+[.!?]+|[^.!?]+$/g)?.map((part) => part.trim()).filter(Boolean) || [];
}

/** Sentences joined into pieces no longer than the server takes at once. */
export function chunkSpeech(text, limit = 1200) {
  const chunks = [];
  let current = "";
  for (const sentence of splitSentences(text)) {
    for (let at = 0; at < sentence.length; at += limit) {
      const part = sentence.slice(at, at + limit);
      if (current && current.length + part.length + 1 > limit) {
        chunks.push(current);
        current = "";
      }
      current = current ? `${current} ${part}` : part;
    }
  }
  if (current) chunks.push(current);
  return chunks;
}

/** 0 to 1 from a time-domain sample, where 128 is silence. */
export function loudness(samples) {
  if (!samples.length) return 0;
  let sum = 0;
  for (const value of samples) sum += ((value - 128) / 128) ** 2;
  return Math.min(1, Math.sqrt(sum / samples.length));
}

/** Play a base64 recording, reporting how loud it really is. Ends early when aborted. */
export async function playAudio(audioBase64, onLevel, signal) {
  const context = new globalThis.AudioContext();
  try {
    const bytes = Uint8Array.from(globalThis.atob(audioBase64), (c) => c.charCodeAt(0));
    const buffer = await context.decodeAudioData(bytes.buffer);
    if (signal.aborted) return;
    const source = context.createBufferSource();
    const analyser = context.createAnalyser();
    analyser.fftSize = 512;
    source.buffer = buffer;
    source.connect(analyser).connect(context.destination);
    const samples = new Uint8Array(analyser.fftSize);
    const timer = globalThis.setInterval(() => {
      analyser.getByteTimeDomainData(samples);
      onLevel(Math.min(1, loudness(samples) * 3));
    }, 50);
    await new Promise((done) => {
      source.onended = done;
      signal.addEventListener("abort", () => { source.stop(); done(); }, { once: true });
      source.start();
    });
    globalThis.clearInterval(timer);
  } finally {
    onLevel(0);
    await context.close();
  }
}

export class Voice {
  constructor({ synthesis = globalThis.speechSynthesis, Utterance = globalThis.SpeechSynthesisUtterance, onLevel = () => {}, onStatus = () => {}, request = null, play = playAudio } = {}) {
    this.synthesis = synthesis;
    this.Utterance = Utterance;
    this.onLevel = onLevel;
    this.onStatus = onStatus;
    this.request = request;
    this.play = play;
    this.serverVoice = false;
    this.speaking = null;
    this.enabled = false;
    this.current = null;
    this.levelTimer = 0;
    // Browsers load voices after the first request, so ask before the owner does.
    this.synthesis?.getVoices?.();
  }

  stopLevel() {
    if (this.levelTimer) globalThis.clearInterval(this.levelTimer);
    this.levelTimer = 0;
    this.onLevel(0);
  }

  /** Faraday's own voice, made on this computer, is preferred to the browser's. */
  setServerVoice(ready) {
    this.serverVoice = Boolean(ready && this.request);
  }

  async speakWithServer(text) {
    this.stop();
    const abort = new AbortController();
    this.speaking = abort;
    try {
      for (const part of chunkSpeech(text)) {
        const reply = await this.request(part);
        if (abort.signal.aborted) return;
        await this.play(String(reply?.audio_base64 || ""), this.onLevel, abort.signal);
        if (abort.signal.aborted) return;
      }
    } catch {
      if (!abort.signal.aborted) this.onStatus("Speech could not be played; captions remain on screen.");
    } finally {
      if (this.speaking === abort) {
        this.speaking = null;
        this.onLevel(0);
      }
    }
  }

  setEnabled(enabled) {
    this.enabled = Boolean(enabled);
    if (!this.enabled) this.stop();
    if (this.enabled && this.serverVoice) {
      this.onStatus("Speech is on, using Faraday's voice.");
      return true;
    }
    if (this.enabled && !chooseLocalVoice(this.synthesis?.getVoices?.() || [])) {
      this.enabled = false;
      this.onStatus("No local voice is available; captions will remain on screen.");
      return false;
    }
    this.onStatus(this.enabled ? "Speech is on using a local voice." : "Speech is off.");
    return this.enabled;
  }

  speak(text) {
    const clean = filterSpeechText(text);
    if (!this.enabled || !clean) return false;
    if (this.serverVoice) return this.speakWithServer(clean);
    if (!this.synthesis || !this.Utterance) return false;
    const voice = chooseLocalVoice(this.synthesis.getVoices?.() || []);
    if (!voice) {
      this.onStatus("No local voice is available; captions will remain on screen.");
      return false;
    }
    const parts = splitSentences(clean);
    const utterances = parts.map((sentence) => {
      const utterance = new this.Utterance(sentence);
      utterance.voice = voice;
      utterance.onstart = () => {
        this.current = utterance;
        this.stopLevel();
        this.onLevel(0.3);
        this.levelTimer = globalThis.setInterval(() => this.onLevel(0.2 + Math.random() * 0.7), 120);
      };
      utterance.onend = () => {
        if (this.current === utterance) this.current = null;
        this.stopLevel();
      };
      utterance.onerror = () => {
        this.stopLevel();
        this.onStatus("Speech could not be played.");
      };
      return utterance;
    });
    for (const utterance of utterances) this.synthesis.speak(utterance);
    return true;
  }

  stop() {
    this.speaking?.abort();
    this.speaking = null;
    if (this.synthesis?.speaking || this.synthesis?.pending) this.synthesis.cancel();
    this.current = null;
    this.stopLevel();
  }
}
