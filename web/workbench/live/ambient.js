// Hands-free wake-word detection and local voice activity detection for Faraday Node Mode.
// Uses only local Web Audio analysis and MediaRecorder audio blobs; never uses
// external or cloud browser recognition APIs.

export const DEFAULT_WAKE_WORDS = Object.freeze([
  "hey faraday",
  "ok faraday",
  "okay faraday",
  "hi faraday",
  "faraday",
]);

const STOP_PHRASES = new Set([
  "stop",
  "quiet",
  "cancel",
  "never mind",
  "nevermind",
  "be quiet",
  "hold on",
  "pause",
  "faraday stop",
  "hey faraday stop",
]);

const RECORDER_MIME_CANDIDATES = Object.freeze([
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/ogg;codecs=opus",
  "audio/mp4",
]);

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function normalizePhrase(text) {
  return String(text || "")
    .trim()
    .replace(/[.,!?;:]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
}

export function isStopPhrase(transcript) {
  return STOP_PHRASES.has(normalizePhrase(transcript));
}

export function parseWakeCommand(
  transcript,
  {
    wakeRequired = true,
    activeConversation = false,
    wakeWords = DEFAULT_WAKE_WORDS,
  } = {},
) {
  const raw = String(transcript || "").trim();
  if (!raw) {
    return { triggered: false, wakeOnly: false, command: "", matchedWake: "" };
  }

  const ordered = [...wakeWords]
    .map((word) => String(word || "").trim())
    .filter(Boolean)
    .sort((a, b) => b.length - a.length);

  for (const wake of ordered) {
    const parts = wake.split(/\s+/).map(escapeRegExp);
    const pattern = new RegExp(
      `^[\\s"'(]*${parts.join("[\\s,]+")}\\b[\\s,.:!?-]*(.*)$`,
      "i",
    );
    const match = raw.match(pattern);
    if (match) {
      const command = (match[1] || "").trim();
      return {
        triggered: true,
        wakeOnly: command.length === 0,
        command,
        matchedWake: wake,
      };
    }
  }

  if (!wakeRequired || activeConversation) {
    return {
      triggered: true,
      wakeOnly: false,
      command: raw,
      matchedWake: "",
    };
  }

  return {
    triggered: false,
    wakeOnly: false,
    command: "",
    matchedWake: "",
  };
}

export function pickRecorderMimeType(MediaRecorderCtor = globalThis.MediaRecorder) {
  if (!MediaRecorderCtor || typeof MediaRecorderCtor.isTypeSupported !== "function") {
    return "";
  }
  for (const candidate of RECORDER_MIME_CANDIDATES) {
    try {
      if (MediaRecorderCtor.isTypeSupported(candidate)) {
        return candidate;
      }
    } catch {
      // Ignore probe errors on older WebViews.
    }
  }
  return "";
}

export async function openMicrophoneStream(
  mediaDevices = globalThis.navigator?.mediaDevices,
) {
  if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
    throw new Error("Microphone not available in this browser");
  }
  try {
    return await mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: false,
    });
  } catch (err) {
    const name = err?.name || "";
    if (name === "OverconstrainedError" || name === "TypeError" || name === "NotSupportedError") {
      return mediaDevices.getUserMedia({ audio: true, video: false });
    }
    throw err;
  }
}

export function computeRmsFromBytes(bytes) {
  if (!bytes || !bytes.length) {
    return 0;
  }
  let sum = 0;
  for (let i = 0; i < bytes.length; i += 1) {
    const centered = (bytes[i] - 128) / 128;
    sum += centered * centered;
  }
  return Math.sqrt(sum / bytes.length);
}

export class VoiceActivityMonitor {
  constructor(options = {}) {
    this.mediaDevices = options.mediaDevices;
    this.AudioContext = options.AudioContext;
    this.MediaRecorder = options.MediaRecorder;
    this.threshold = Number.isFinite(options.threshold) ? options.threshold : 0.032;
    this.onsetRatio = Number.isFinite(options.onsetRatio) ? options.onsetRatio : 0.72;
    this.silenceMs = Number.isFinite(options.silenceMs) ? options.silenceMs : 950;
    this.minSpeechMs = Number.isFinite(options.minSpeechMs) ? options.minSpeechMs : 260;
    this.maxSpeechMs = Number.isFinite(options.maxSpeechMs) ? options.maxSpeechMs : 16000;
    this.pollMs = Number.isFinite(options.pollMs) ? options.pollMs : 60;
    this.now = options.now || (() => Date.now());
    this.setIntervalFn = options.setInterval || ((fn, ms) => globalThis.setInterval(fn, ms));
    this.clearIntervalFn = options.clearInterval || ((id) => globalThis.clearInterval(id));
    this.onSpeechStart = options.onSpeechStart || (() => {});
    this.onSpeechEnd = options.onSpeechEnd || (() => {});
    this.onSpeechDiscard = options.onSpeechDiscard || (() => {});
    this.onLevel = options.onLevel || (() => {});
    this.onError = options.onError || (() => {});

    this.running = false;
    this.paused = false;
    this.stream = null;
    this.context = null;
    this.source = null;
    this.analyser = null;
    this.samples = null;
    this.timer = null;

    this.capturing = false;
    this.captureStartedAt = 0;
    this.lastSpeechAt = 0;
    this.activeSpeechMs = 0;
    this.lastTickAt = 0;
    this.recorder = null;
    this.chunks = [];
    this.mimeType = "";
    this.discardCurrent = false;
    this.finalizing = false;
  }

  available() {
    const devices = this.mediaDevices !== undefined ? this.mediaDevices : globalThis.navigator?.mediaDevices;
    const Rec = this.MediaRecorder !== undefined ? this.MediaRecorder : globalThis.MediaRecorder;
    const Ctx = this.AudioContext !== undefined
      ? this.AudioContext
      : (globalThis.AudioContext || globalThis.webkitAudioContext);
    return Boolean(devices?.getUserMedia && Rec && Ctx);
  }

  async start() {
    if (this.running) {
      return { ok: true };
    }
    const devices = this.mediaDevices !== undefined ? this.mediaDevices : globalThis.navigator?.mediaDevices;
    const Rec = this.MediaRecorder !== undefined ? this.MediaRecorder : globalThis.MediaRecorder;
    const Ctx = this.AudioContext !== undefined
      ? this.AudioContext
      : (globalThis.AudioContext || globalThis.webkitAudioContext);
    if (!devices?.getUserMedia || !Rec || !Ctx) {
      return { ok: false, reason: "Hands-free audio capture is not available in this browser." };
    }

    try {
      this.stream = await openMicrophoneStream(devices);
      this.context = new Ctx();
      if (typeof this.context.resume === "function" && this.context.state === "suspended") {
        await this.context.resume().catch(() => {});
      }
      this.source = this.context.createMediaStreamSource(this.stream);
      this.analyser = this.context.createAnalyser();
      this.analyser.fftSize = 512;
      this.source.connect(this.analyser);
      this.samples = new Uint8Array(this.analyser.frequencyBinCount || 256);
      this.running = true;
      this.lastTickAt = this.now();
      this.timer = this.setIntervalFn(() => this.tick(), this.pollMs);
      return { ok: true };
    } catch (err) {
      await this.stop();
      const name = err?.name || "";
      if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        return { ok: false, reason: "No microphone found on this device. Connect a mic or type instead." };
      }
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        return { ok: false, reason: "Microphone permission was refused. Allow mic access in browser settings." };
      }
      if (name === "NotReadableError" || name === "TrackStartError") {
        return { ok: false, reason: "Microphone is busy in another app." };
      }
      return { ok: false, reason: err?.message || "Microphone access refused." };
    }
  }

  setPaused(paused) {
    const next = Boolean(paused);
    if (this.paused === next) {
      return;
    }
    this.paused = next;
    if (next && this.capturing) {
      this._finishCapture(true);
    }
  }

  tick() {
    if (!this.running || !this.analyser || !this.samples) {
      return 0;
    }
    const now = this.now();
    const elapsed = Math.max(0, Math.min(250, now - (this.lastTickAt || now)));
    this.lastTickAt = now;

    if (this.paused) {
      this.onLevel(0);
      return 0;
    }

    this.analyser.getByteTimeDomainData(this.samples);
    const level = computeRmsFromBytes(this.samples);
    this.onLevel(level);

    if (this.finalizing) {
      return level;
    }

    const onsetThreshold = this.threshold * this.onsetRatio;
    if (!this.capturing) {
      if (level >= onsetThreshold) {
        this._beginCapture(now, level >= this.threshold ? elapsed || this.pollMs : 0);
      }
      return level;
    }

    if (level >= this.threshold) {
      this.lastSpeechAt = now;
      this.activeSpeechMs += elapsed || this.pollMs;
    }

    const silenceFor = now - this.lastSpeechAt;
    const totalFor = now - this.captureStartedAt;
    if (silenceFor >= this.silenceMs || totalFor >= this.maxSpeechMs) {
      const tooShort = this.activeSpeechMs < this.minSpeechMs;
      this._finishCapture(tooShort);
    }
    return level;
  }

  _beginCapture(now, initialSpeechMs) {
    const Rec = this.MediaRecorder !== undefined ? this.MediaRecorder : globalThis.MediaRecorder;
    if (!Rec || !this.stream) {
      return;
    }
    this.capturing = true;
    this.discardCurrent = false;
    this.captureStartedAt = now;
    this.lastSpeechAt = now;
    this.activeSpeechMs = initialSpeechMs;
    this.chunks = [];

    const preferredMime = pickRecorderMimeType(Rec);
    let recorder;
    try {
      recorder = preferredMime ? new Rec(this.stream, { mimeType: preferredMime }) : new Rec(this.stream);
    } catch {
      recorder = new Rec(this.stream);
    }
    this.mimeType = recorder.mimeType || preferredMime || "audio/webm";
    this.recorder = recorder;

    recorder.addEventListener("dataavailable", (event) => {
      if (event?.data && event.data.size > 0) {
        this.chunks.push(event.data);
      }
    });

    recorder.addEventListener("stop", () => {
      const discard = this.discardCurrent;
      const chunks = this.chunks.slice();
      const mimeType = recorder.mimeType || this.mimeType || "audio/webm";
      this.recorder = null;
      this.chunks = [];
      this.capturing = false;
      this.finalizing = false;
      this.discardCurrent = false;
      if (discard || !chunks.length) {
        this.onSpeechDiscard();
        return;
      }
      const blob = new Blob(chunks, { type: mimeType });
      if (!blob.size) {
        this.onSpeechDiscard();
        return;
      }
      this.onSpeechEnd(blob);
    });

    try {
      recorder.start();
      this.onSpeechStart();
    } catch (err) {
      this.capturing = false;
      this.recorder = null;
      this.chunks = [];
      this.onError(err);
    }
  }

  _finishCapture(discard) {
    if (!this.capturing || this.finalizing) {
      return;
    }
    this.discardCurrent = Boolean(discard);
    this.finalizing = true;
    const recorder = this.recorder;
    if (recorder && recorder.state !== "inactive") {
      try {
        recorder.stop();
        return;
      } catch (err) {
        this.onError(err);
      }
    }
    this.capturing = false;
    this.finalizing = false;
    this.recorder = null;
    this.chunks = [];
    if (this.discardCurrent) {
      this.onSpeechDiscard();
    }
  }

  async stop() {
    this.running = false;
    if (this.timer !== null) {
      this.clearIntervalFn(this.timer);
      this.timer = null;
    }
    if (this.capturing) {
      this._finishCapture(true);
    }
    if (this.source && typeof this.source.disconnect === "function") {
      try {
        this.source.disconnect();
      } catch {
        // Ignore teardown disconnect errors.
      }
    }
    this.source = null;
    this.analyser = null;
    this.samples = null;
    if (this.stream && typeof this.stream.getTracks === "function") {
      for (const track of this.stream.getTracks()) {
        if (typeof track?.stop === "function") {
          track.stop();
        }
      }
    }
    this.stream = null;
    if (this.context && typeof this.context.close === "function") {
      try {
        await this.context.close();
      } catch {
        // Ignore close errors.
      }
    }
    this.context = null;
    this.onLevel(0);
  }
}
