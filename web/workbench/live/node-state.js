// Pure state machine for the voice workbench node.
// No imports: plain ES module.

const NOTHING_HEARD = "I did not hear anything.";

export const INITIAL = Object.freeze({
  phase: "ready",
  transcript: "",
  waiting: 0,
  returnTo: "",
  note: "",
});

// ── helpers ────────────────────────────────────────────────────────────────

function isPlainObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

function trim(s) {
  return typeof s === "string" ? s.trim() : "";
}

function isWholeNonNegative(n) {
  return (
    typeof n === "number" &&
    !Number.isNaN(n) &&
    Number.isFinite(n) &&
    n >= 0 &&
    Math.floor(n) === n
  );
}

// ── core transition ────────────────────────────────────────────────────────

export function nextState(state, event) {
  // Reject anything that isn't a plain object with a type string.
  if (!isPlainObject(event) || typeof event.type !== "string") return state;

  const { type, value } = event;
  let phase = state.phase;
  let transcript = state.transcript;
  let waiting = state.waiting;
  let returnTo = state.returnTo;
  let note = state.note;
  let noteSet = false; // true when this event explicitly sets a note

  switch (type) {
    case "talkDown": {
      if (phase === "offline") break;
      if (phase !== "ready" && phase !== "heard") break;
      phase = "listening";
      transcript = "";
      note = "";
      break;
    }

    case "talkUp": {
      if (phase === "listening") return state;
      break;
    }

    case "transcript": {
      if (phase !== "listening") break;
      const text = trim(value);
      if (text === "") {
        phase = "ready";
        note = NOTHING_HEARD;
        noteSet = true;
      } else {
        transcript = text;
        phase = "heard";
      }
      break;
    }

    case "noSpeech": {
      if (phase !== "listening") break;
      phase = "ready";
      note = NOTHING_HEARD;
      noteSet = true;
      break;
    }

    case "send": {
      if (phase === "offline") break;
      if (phase !== "heard") return state;
      transcript = "";
      phase = "working";
      break;
    }

    case "runStarted": {
      if (phase !== "ready") break; // never over what is being said or was just heard
      phase = "working";
      break;
    }

    case "runEnded": {
      if (phase === "offline") {
        if (returnTo === "working") returnTo = "ready";
        break;
      }
      if (phase !== "working") break;
      phase = "ready";
      note = "";
      break;
    }

    case "stop": {
      if (phase === "offline") break;
      if (phase !== "working") break;
      phase = "ready";
      note = "";
      break;
    }

    case "discard": {
      if (phase !== "listening" && phase !== "heard") break;
      phase = "ready";
      transcript = "";
      note = "";
      break;
    }

    case "offline": {
      if (phase === "offline") return state;
      returnTo = phase === "listening" ? "ready" : phase;
      phase = "offline";
      break;
    }

    case "online": {
      if (phase !== "offline") return state;
      const target = returnTo || "ready";
      phase = target;
      returnTo = "";
      note = "";
      break;
    }

    case "waiting": {
      const n = isWholeNonNegative(value) ? value : 0;
      if (n === waiting) return state;
      waiting = n;
      break;
    }

    default:
      return state;
  }

  // A note is cleared by the next change of phase (not the one that sets it).
  if (!noteSet && phase !== state.phase) note = "";

  const changed =
    phase !== state.phase ||
    transcript !== state.transcript ||
    waiting !== state.waiting ||
    returnTo !== state.returnTo ||
    note !== state.note;
  return changed
    ? Object.freeze({ phase, transcript, waiting, returnTo, note })
    : state;
}

// ── describe ───────────────────────────────────────────────────────────────

function captionFor(phase, note) {
  switch (phase) {
    case "offline":
      return "Offline";
    case "ready":
      if (note) return note;
      return "Ready to listen";
    case "listening":
      return "Listening";
    case "heard":
      return "Heard something";
    case "working":
      return "Working on it";
    default:
      return "";
  }
}

function waitingLabel(n) {
  if (n <= 0) return "";
  return n === 1 ? "1 needs you" : `${n} need you`;
}

export function describe(state) {
  const phase = state.phase;
  const note = state.note;
  const talk = phase === "ready" || phase === "heard";
  const send = phase === "heard";
  const stop = phase === "working";
  const caption = captionFor(phase, note);
  return { caption, talk, send, stop, waiting: waitingLabel(state.waiting) };
}
