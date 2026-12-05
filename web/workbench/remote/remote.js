/** Faraday Remote — phone-side thin viewport & cryptographic pairing client (strict CSP). */

(function () {
  "use strict";

  const IDB_NAME = "faraday-remote-keys";
  const IDB_STORE = "keypairs";

  function el(tag, attrs) {
    const e = document.createElement(tag);
    if (attrs) {
      for (const k of Object.keys(attrs)) {
        if (k === "textContent") e.textContent = attrs[k];
        else if (k === "className") e.className = attrs[k];
        else e.setAttribute(k, attrs[k]);
      }
    }
    return e;
  }

  function randomNonce() {
    const bytes = new Uint8Array(12);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function bytesToB64(buf) {
    return btoa(String.fromCharCode(...new Uint8Array(buf)));
  }

  async function sha256Hex(text) {
    const data = new TextEncoder().encode(text);
    const digest = await crypto.subtle.digest("SHA-256", data);
    return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
  }

  // IndexedDB persistence for non-extractable ECDSA P-256 device keypair
  function openKeyDb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(IDB_NAME, 1);
      req.onupgradeneeded = () => req.result.createObjectStore(IDB_STORE);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function saveKeyPair(kp) {
    try {
      const db = await openKeyDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(IDB_STORE, "readwrite");
        tx.objectStore(IDB_STORE).put(kp, "device");
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (_) {
      /* in-memory keypair still held for session */
    }
  }

  async function clearKeyPair() {
    try {
      const db = await openKeyDb();
      await new Promise((resolve) => {
        const tx = db.transaction(IDB_STORE, "readwrite");
        tx.objectStore(IDB_STORE).delete("device");
        tx.oncomplete = resolve;
        tx.onerror = resolve;
      });
    } catch (_) {
      /* ignore */
    }
  }

  // Extract #t=<token> from fragment and immediately scrub URL so it never leaks
  let pairingToken = "";
  function extractAndScrubToken() {
    const hash = window.location.hash || "";
    if (hash.startsWith("#t=")) {
      try {
        pairingToken = decodeURIComponent(hash.slice(3));
      } catch (_) {
        pairingToken = "";
      }
      history.replaceState(null, "", window.location.pathname);
    }
  }
  extractAndScrubToken();
  window.addEventListener("hashchange", extractAndScrubToken);

  let deviceId = "";
  let deviceToken = "";
  let deviceKeyPair = null;
  let activeSessionId = "";
  let counter = 0;
  let sseController = null;

  function nextReplay() {
    counter += 1;
    return { counter, nonce: randomNonce() };
  }

  async function signText(text) {
    if (!deviceKeyPair || !deviceKeyPair.privateKey || !crypto.subtle) {
      throw new Error("Secure WebCrypto device key is required (HTTPS context).");
    }
    const sig = await crypto.subtle.sign(
      { name: "ECDSA", hash: "SHA-256" },
      deviceKeyPair.privateKey,
      new TextEncoder().encode(text)
    );
    return bytesToB64(sig);
  }

  async function generateAndStoreKeyPair() {
    if (!crypto.subtle) {
      throw new Error("HTTPS secure context is required to generate a non-extractable device key.");
    }
    const kp = await crypto.subtle.generateKey(
      { name: "ECDSA", namedCurve: "P-256" },
      false,
      ["sign", "verify"]
    );
    deviceKeyPair = kp;
    await saveKeyPair(kp);
    const spki = await crypto.subtle.exportKey("spki", kp.publicKey);
    return bytesToB64(spki);
  }

  async function signedPost(path, payload) {
    const replay = nextReplay();
    const full = { ...payload, ...replay };
    const raw = JSON.stringify(full);
    const bodyHash = await sha256Hex(raw);
    const sig = await signText(`POST:${path}:${replay.counter}:${replay.nonce}:${bodyHash}`);
    return fetch(path, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + deviceToken,
        "X-Device-Signature": sig,
      },
      body: raw,
    });
  }

  // Tailscale check banner
  (function checkTailscale() {
    const host = window.location.hostname || "";
    const isTs = host.endsWith(".ts.net") || /^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(host);
    const banner = document.getElementById("rc-tailscale-banner");
    if (banner) banner.hidden = isTs;
  })();

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // Android beforeinstallprompt + skip install guide
  let deferredPrompt = null;
  const androidBtn = document.getElementById("rc-install-android");
  const installPanel = document.getElementById("rc-install-panel");
  const skipBtn = document.getElementById("rc-skip-install");

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredPrompt = e;
    if (androidBtn) androidBtn.hidden = false;
  });

  if (androidBtn) {
    androidBtn.addEventListener("click", async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      const choice = await deferredPrompt.userChoice;
      if (choice && choice.outcome === "accepted" && installPanel) {
        installPanel.hidden = true;
      }
      deferredPrompt = null;
    });
  }

  if (skipBtn && installPanel) {
    skipBtn.addEventListener("click", () => {
      installPanel.hidden = true;
    });
  }

  // Pairing flow
  async function startPairing() {
    const nameInput = document.getElementById("rc-device-name");
    const deviceName = (nameInput && nameInput.value.trim()) || "My phone";
    const publicKey = await generateAndStoreKeyPair();
    const res = await fetch("/pair/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        pairing_token: pairingToken,
        device_name: deviceName,
        public_key: publicKey,
      }),
    });
    if (!res.ok) return;
    const data = await res.json();
    pairingToken = "";
    const confirmBox = document.getElementById("rc-confirm-display");
    const digitsEl = document.getElementById("rc-confirm-digits");
    if (confirmBox) confirmBox.hidden = false;
    if (digitsEl) digitsEl.textContent = data.confirm_digits || "";
    pollPairing(data.attempt_id);
  }

  async function pollPairing(attemptId) {
    for (let i = 0; i < 300; i += 1) {
      await new Promise((r) => setTimeout(r, 1000));
      const res = await fetch("/pair/status", {
        headers: { "X-Pairing-Attempt": attemptId },
      });
      if (!res.ok) break;
      const data = await res.json();
      if (data.status === "confirmed" && data.device_token) {
        deviceId = data.device_id || "";
        deviceToken = data.device_token;
        const pairView = document.getElementById("rc-pair-view");
        const appView = document.getElementById("rc-app-view");
        if (pairView) pairView.hidden = true;
        if (appView) appView.hidden = false;
        connectStream();
        break;
      }
      if (data.status === "expired") break;
    }
  }

  const pairBtn = document.getElementById("rc-pair-btn");
  if (pairBtn) pairBtn.addEventListener("click", startPairing);

  // Proof-of-possession SSE stream: request single-use nonce and sign with non-extractable key
  async function connectStream() {
    if (sseController) sseController.abort();
    sseController = new AbortController();
    try {
      const nonceRes = await fetch("/auth/nonce", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + deviceToken },
        body: "{}",
      });
      if (!nonceRes.ok) return;
      const nonceData = await nonceRes.json();
      const streamSig = await signText(`events:${deviceId}:${nonceData.nonce}`);

      const res = await fetch("/events", {
        headers: {
          Authorization: "Bearer " + deviceToken,
          "X-Device-Nonce-Id": nonceData.nonce_id,
          "X-Device-Signature": streamSig,
        },
        signal: sseController.signal,
      });
      if (!res.ok || !res.body) return;
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const chunks = buf.split("\n\n");
        buf = chunks.pop() || "";
        for (const chunk of chunks) {
          let evType = "message";
          let dataLine = "";
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) evType = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
          }
          if (!dataLine) continue;
          try {
            handleEvent(evType, JSON.parse(dataLine));
          } catch (_) {
            /* ignore malformed frame */
          }
        }
      }
    } catch (_) {
      /* aborted or disconnected */
    }
  }

  function handleEvent(evType, data) {
    if (evType === "snapshot") {
      renderSessions(data.sessions || []);
      renderApprovals(data.approvals || []);
    } else if (evType === "message") {
      appendMessage({ role: "user", text: data.prompt || data.text || "" });
    } else if (evType === "ping") {
      appendMessage({ role: "faraday", text: (data.title || "Notice") + (data.detail ? ": " + data.detail : "") });
    }
  }

  function renderSessions(sessions) {
    const container = document.getElementById("rc-sessions");
    if (!container) return;
    container.textContent = "";
    sessions.forEach((s) => {
      if (!activeSessionId && s.id) activeSessionId = s.id;
      const btn = el("button", {
        className: "rc-session-tab" + (s.id === activeSessionId ? " is-active" : ""),
        textContent: s.title || s.id || "Session",
        type: "button",
      });
      btn.addEventListener("click", () => {
        activeSessionId = s.id || "";
        renderSessions(sessions);
        const msgBox = document.getElementById("rc-messages");
        if (msgBox) {
          msgBox.textContent = "";
          (s.messages || []).forEach(appendMessage);
        }
      });
      container.appendChild(btn);
    });
  }

  function appendMessage(payload) {
    const container = document.getElementById("rc-messages");
    if (!container) return;
    const row = el("div", { className: "rc-msg" });
    row.appendChild(el("span", { className: "rc-msg-role", textContent: (payload.role || "host") + ": " }));
    row.appendChild(el("span", { className: "rc-msg-text", textContent: payload.text || "" }));
    container.appendChild(row);
    container.scrollTop = container.scrollHeight;
  }

  async function buildUnlockProof(challenge) {
    // Prefer WebAuthn platform userVerification if available, else cryptographic device-key signature
    if (navigator.credentials && window.PublicKeyCredential && challenge.credential_id) {
      try {
        const cred = await navigator.credentials.get({
          publicKey: {
            challenge: new TextEncoder().encode(challenge.nonce),
            userVerification: "required",
          },
        });
        if (cred && cred.response) {
          return {
            authenticator_data: bytesToB64(cred.response.authenticatorData),
            client_data_json: bytesToB64(cred.response.clientDataJSON),
            signature: bytesToB64(cred.response.signature),
          };
        }
      } catch (_) {
        /* fall back to ECDSA key signature if passkey not enrolled */
      }
    }
    return signText(`unlock:${deviceId}:${challenge.challenge_id}:${challenge.nonce}`);
  }

  function renderApprovals(cards) {
    const container = document.getElementById("rc-approvals");
    if (!container) return;
    container.textContent = "";
    cards.forEach((card) => {
      const row = el("div", { className: "rc-approval" });
      row.appendChild(el("div", { className: "rc-approval-title", textContent: card.title || card.kind || "Approval" }));
      if (card.content) {
        row.appendChild(el("pre", { className: "rc-approval-body", textContent: String(card.content) }));
      }
      const approveBtn = el("button", { className: "rc-btn rc-btn--primary", textContent: "Approve", type: "button" });
      const denyBtn = el("button", { className: "rc-btn rc-btn--danger", textContent: "Deny", type: "button" });

      approveBtn.addEventListener("click", async () => {
        if (!window.confirm("Unlock device and approve: " + (card.title || card.card_id) + "?")) return;
        const chRes = await fetch("/unlock", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer " + deviceToken },
          body: JSON.stringify({ request_challenge: true }),
        });
        if (!chRes.ok) return;
        const chData = await chRes.json();
        const ch = chData.challenge;
        if (!ch || !ch.challenge_id) return;
        const assertion = await buildUnlockProof(ch);
        await signedPost("/approve", {
          card_id: card.card_id,
          unlock_challenge_id: ch.challenge_id,
          unlock_assertion: assertion,
        });
      });

      denyBtn.addEventListener("click", async () => {
        await signedPost("/deny", { card_id: card.card_id });
      });

      row.appendChild(approveBtn);
      row.appendChild(denyBtn);
      container.appendChild(row);
    });
  }

  const promptForm = document.getElementById("rc-prompt-form");
  if (promptForm) {
    promptForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = document.getElementById("rc-prompt-input");
      const prompt = input ? input.value.trim() : "";
      if (!prompt || !deviceToken) return;
      await signedPost("/send", { session_id: activeSessionId, prompt });
      if (input) input.value = "";
    });
  }

  const stopBtn = document.getElementById("rc-stop-btn");
  if (stopBtn) {
    stopBtn.addEventListener("click", async () => {
      if (!deviceToken) return;
      await signedPost("/stop", { session_id: activeSessionId });
    });
  }

  const signoutBtn = document.getElementById("rc-signout");
  if (signoutBtn) {
    signoutBtn.addEventListener("click", async () => {
      if (sseController) sseController.abort();
      deviceId = "";
      deviceToken = "";
      deviceKeyPair = null;
      pairingToken = "";
      activeSessionId = "";
      await clearKeyPair();
      try {
        sessionStorage.clear();
        localStorage.clear();
      } catch (_) {
        /* ignore */
      }
      // Wipe rendered conversation & approval DOM nodes immediately on sign-out
      for (const id of ["rc-messages", "rc-approvals", "rc-sessions"]) {
        const node = document.getElementById(id);
        if (node) node.textContent = "";
      }
      if (navigator.serviceWorker && navigator.serviceWorker.controller) {
        navigator.serviceWorker.controller.postMessage({ type: "SIGN_OUT" });
      }
      const pairView = document.getElementById("rc-pair-view");
      const appView = document.getElementById("rc-app-view");
      if (appView) appView.hidden = true;
      if (pairView) pairView.hidden = false;
    });
  }
})();
