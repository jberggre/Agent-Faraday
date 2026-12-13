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

  function bytesToB64Url(buf) {
    return bytesToB64(buf).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function b64UrlToBytes(str) {
    const s = String(str || "").trim().replace(/-/g, "+").replace(/_/g, "/");
    const pad = "=".repeat((4 - (s.length % 4)) % 4);
    const bin = atob(s + pad);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) {
      out[i] = bin.charCodeAt(i);
    }
    return out;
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

  // IndexedDB persistence for paired session metadata
  async function saveSessionState(state) {
    try {
      const db = await openKeyDb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(IDB_STORE, "readwrite");
        tx.objectStore(IDB_STORE).put(state, "session");
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    } catch (_) {
      /* ignore */
    }
  }

  async function loadSessionState() {
    try {
      const db = await openKeyDb();
      return new Promise((resolve, reject) => {
        const tx = db.transaction(IDB_STORE, "readonly");
        const req = tx.objectStore(IDB_STORE).get("session");
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => reject(req.error);
      });
    } catch (_) {
      return null;
    }
  }

  async function clearSessionState() {
    try {
      const db = await openKeyDb();
      await new Promise((resolve) => {
        const tx = db.transaction(IDB_STORE, "readwrite");
        tx.objectStore(IDB_STORE).delete("session");
        tx.oncomplete = resolve;
        tx.onerror = resolve;
      });
    } catch (_) {
      /* ignore */
    }
  }

  async function loadKeyPair() {
    try {
      const db = await openKeyDb();
      return new Promise((resolve, reject) => {
        const tx = db.transaction(IDB_STORE, "readonly");
        const req = tx.objectStore(IDB_STORE).get("device");
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => reject(req.error);
      });
    } catch (_) {
      return null;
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
  let streamingTextEl = null;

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

  function ensureAppErrorEl() {
    let elNode = document.getElementById("rc-app-error");
    if (elNode) return elNode;
    const appView = document.getElementById("rc-app-view");
    if (!appView) return null;
    elNode = el("p", { id: "rc-app-error", className: "rc-error rc-app-error", role: "alert" });
    elNode.hidden = true;
    const tabs = document.getElementById("rc-tabs");
    if (tabs && tabs.parentNode === appView) {
      tabs.insertAdjacentElement("afterend", elNode);
    } else {
      appView.insertBefore(elNode, appView.firstChild);
    }
    return elNode;
  }

  function showAppError(msg) {
    const elNode = ensureAppErrorEl();
    if (!elNode) return;
    elNode.textContent = msg || "Request failed.";
    elNode.hidden = false;
  }

  function clearAppError() {
    const elNode = document.getElementById("rc-app-error");
    if (!elNode) return;
    elNode.textContent = "";
    elNode.hidden = true;
  }

  async function signedPost(path, payload) {
    const replay = nextReplay();
    await saveSessionState({ deviceId, deviceToken, counter });
    const full = { ...payload, ...replay };
    const raw = JSON.stringify(full);
    const bodyHash = await sha256Hex(raw);
    const sig = await signText(`POST:${path}:${replay.counter}:${replay.nonce}:${bodyHash}`);
    const res = await fetch(path, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + deviceToken,
        "X-Device-Signature": sig,
      },
      body: raw,
    });
    let body = null;
    try {
      body = await res.clone().json();
    } catch (_) {
      body = null;
    }
    if (res.status === 403 && body && body.error === "unlock_required") {
      const banner = document.getElementById("rc-unlock-banner");
      if (banner) banner.hidden = false;
      const err = new Error("Session locked — unlock with your passkey to continue.");
      err.code = "unlock_required";
      err.status = 403;
      throw err;
    }
    if (!res.ok) {
      const code = body && body.error ? String(body.error) : "request_failed";
      const err = new Error(code);
      err.code = code;
      err.status = res.status;
      throw err;
    }
    return body || {};
  }

  async function fetchSignedSessions() {
    const nonceRes = await fetch("/auth/nonce", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + deviceToken },
      body: "{}",
    });
    if (!nonceRes.ok) return null;
    const nonceData = await nonceRes.json();
    const sig = await signText(`sessions:${deviceId}:${nonceData.nonce}`);
    const sessRes = await fetch("/sessions", {
      headers: {
        Authorization: "Bearer " + deviceToken,
        "X-Device-Nonce-Id": nonceData.nonce_id,
        "X-Device-Signature": sig,
      },
    });
    if (sessRes.status === 403) {
      const banner = document.getElementById("rc-unlock-banner");
      if (banner) banner.hidden = false;
      return null;
    }
    if (!sessRes.ok) return null;
    const data = await sessRes.json();
    const sessions = Array.isArray(data.sessions) ? data.sessions : [];
    const approvals = Array.isArray(data.approvals) ? data.approvals : [];
    renderSessions(sessions);
    renderApprovals(approvals);
    const active = sessions.find((s) => s.id === activeSessionId);
    if (active && Array.isArray(active.messages)) {
      const msgBox = document.getElementById("rc-messages");
      if (msgBox) {
        msgBox.textContent = "";
        streamingTextEl = null;
        active.messages.forEach(appendMessage);
      }
    }
    return data;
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

  // Tab bar switching (CSP-safe via data-active-tab attribute)
  function switchTab(tabName) {
    const name = tabName || "chat";
    const tabs = document.querySelectorAll(".rc-tab");
    tabs.forEach((t) => t.classList.toggle("is-active", t.getAttribute("data-rc-tab") === name));
    const appView = document.getElementById("rc-app-view");
    if (appView) appView.setAttribute("data-active-tab", name);
  }

  const tabBtns = document.querySelectorAll(".rc-tab");
  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-rc-tab")));
  });

  // Pairing flow
  async function startPairing() {
    const pairBtnEl = document.getElementById("rc-pair-btn");
    if (pairBtnEl && pairBtnEl.disabled) return;
    if (pairBtnEl) pairBtnEl.disabled = true;

    const nameInput = document.getElementById("rc-device-name");
    const deviceName = (nameInput && nameInput.value.trim()) || "My phone";
    const errorEl = document.getElementById("rc-pair-error");
    const confirmBox = document.getElementById("rc-confirm-display");
    const digitsEl = document.getElementById("rc-confirm-digits");
    const showPairError = (msg) => {
      if (errorEl) {
        errorEl.textContent = msg;
        errorEl.hidden = false;
      }
    };
    if (errorEl) {
      errorEl.textContent = "";
      errorEl.hidden = true;
    }
    if (confirmBox) confirmBox.hidden = true;
    if (digitsEl) digitsEl.textContent = "";

    try {
      // Enroll a platform passkey via WebAuthn bound to the host pairing token challenge (required; no fallback)
      let passkeyCredentialId = "";
      let passkeyPublicKey = "";
      let passkeyAttestationObject = "";
      let passkeyClientDataJson = "";
      if (!pairingToken) {
        showPairError("Missing pairing token. Scan a fresh QR code from Dashboard -> Deploy.");
        return;
      }
      if (!navigator.credentials || typeof navigator.credentials.create !== "function" || !window.PublicKeyCredential || !crypto.subtle) {
        showPairError("This browser or device cannot enroll a platform passkey. Pairing requires HTTPS and device screen lock or biometrics.");
        return;
      }
      try {
        const challengeDigest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pairingToken));
        const challengeBytes = new Uint8Array(challengeDigest);
        const userIdBytes = new Uint8Array(16);
        crypto.getRandomValues(userIdBytes);
        const cred = await navigator.credentials.create({
          publicKey: {
            rp: { name: "Faraday Remote", id: window.location.hostname },
            pubKeyCredParams: [{ type: "public-key", alg: -7 }],
            challenge: challengeBytes,
            user: { id: userIdBytes, name: deviceName, displayName: deviceName },
            authenticatorSelection: {
              authenticatorAttachment: "platform",
              userVerification: "required",
            },
            attestation: "none",
            timeout: 120000,
          },
        });
        if (
          !cred
          || !cred.rawId
          || !cred.response
          || !cred.response.attestationObject
          || !cred.response.clientDataJSON
          || typeof cred.response.getPublicKey !== "function"
        ) {
          showPairError("This browser did not return a complete platform passkey registration proof. Pairing cannot continue without a passkey.");
          return;
        }
        const spkiBuf = cred.response.getPublicKey();
        if (!spkiBuf) {
          showPairError("This device did not expose an ES256 passkey public key. Pairing cannot continue without a passkey.");
          return;
        }
        passkeyCredentialId = bytesToB64Url(cred.rawId);
        passkeyPublicKey = bytesToB64(spkiBuf);
        passkeyAttestationObject = bytesToB64(cred.response.attestationObject);
        passkeyClientDataJson = bytesToB64(cred.response.clientDataJSON);
      } catch (err) {
        showPairError("Platform passkey enrollment failed: " + (err && err.message ? err.message : "passkeys not supported"));
        return;
      }

      let publicKey = "";
      try {
        publicKey = await generateAndStoreKeyPair();
      } catch (err) {
        showPairError(err && err.message ? err.message : "Failed to create device signing key.");
        return;
      }

      let res;
      let data;
      try {
        res = await fetch("/pair/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pairing_token: pairingToken,
            device_name: deviceName,
            public_key: publicKey,
            passkey_credential_id: passkeyCredentialId,
            passkey_public_key: passkeyPublicKey,
            passkey_attestation_object: passkeyAttestationObject,
            passkey_client_data_json: passkeyClientDataJson,
          }),
        });
        if (!res.ok) {
          let detail = "Pairing was refused by the host.";
          try {
            const errData = await res.json();
            if (errData && errData.error) detail = String(errData.error);
          } catch (_) {
            /* ignore */
          }
          showPairError(detail);
          return;
        }
        data = await res.json();
      } catch (err) {
        showPairError("Could not contact host to start pairing: " + (err && err.message ? err.message : "network error") + ". Please try again.");
        return;
      }
      pairingToken = "";
      if (confirmBox) confirmBox.hidden = false;
      if (digitsEl) digitsEl.textContent = data.confirm_digits || "";
      await pollPairing(data.attempt_id);
    } finally {
      if (pairBtnEl) pairBtnEl.disabled = false;
    }
  }

  async function pollPairing(attemptId) {
    const confirmBox = document.getElementById("rc-confirm-display");
    const digitsEl = document.getElementById("rc-confirm-digits");
    const errorEl = document.getElementById("rc-pair-error");
    const hideConfirmAndShowError = (msg) => {
      if (confirmBox) confirmBox.hidden = true;
      if (digitsEl) digitsEl.textContent = "";
      if (errorEl) {
        errorEl.textContent = msg;
        errorEl.hidden = false;
      }
    };

    for (let i = 0; i < 300; i += 1) {
      await new Promise((r) => setTimeout(r, 1000));
      let res;
      try {
        res = await fetch("/pair/status", {
          headers: { "X-Pairing-Attempt": attemptId },
        });
      } catch (_) {
        hideConfirmAndShowError("Lost connection while waiting for host confirmation. Please try pairing again.");
        return;
      }
      if (!res.ok) {
        hideConfirmAndShowError("Pairing status check failed. Scan a fresh QR code and try again.");
        return;
      }
      let data;
      try {
        data = await res.json();
      } catch (_) {
        hideConfirmAndShowError("Invalid pairing response from host. Please try pairing again.");
        return;
      }
      if (data.status === "confirmed" && data.device_token) {
        deviceId = data.device_id || "";
        deviceToken = data.device_token;
        // Persist session metadata alongside keypair
        await saveSessionState({ deviceId, deviceToken, counter });
        if (confirmBox) confirmBox.hidden = true;
        if (digitsEl) digitsEl.textContent = "";
        const pairView = document.getElementById("rc-pair-view");
        const appView = document.getElementById("rc-app-view");
        if (pairView) pairView.hidden = true;
        if (appView) appView.hidden = false;
        connectStream();
        return;
      }
      if (data.status === "expired") {
        hideConfirmAndShowError("Pairing attempt expired. Scan a fresh QR code and try again.");
        return;
      }
    }
    hideConfirmAndShowError("Timed out waiting for host confirmation. Scan a fresh QR code and try again.");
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
      streamingTextEl = null;
      renderSessions(data.sessions || []);
      renderApprovals(data.approvals || []);
      const active = (data.sessions || []).find((s) => s.id === activeSessionId);
      if (active && active.messages) {
        const msgBox = document.getElementById("rc-messages");
        if (msgBox) {
          msgBox.textContent = "";
          active.messages.forEach(appendMessage);
        }
      }
    } else if (evType === "message") {
      streamingTextEl = null;
      appendMessage({ role: "user", text: data.prompt || data.text || "" });
    } else if (evType === "run.delta") {
      const chunk = String(data.text || "");
      if (streamingTextEl) {
        streamingTextEl.textContent += chunk;
        const container = document.getElementById("rc-messages");
        if (container) container.scrollTop = container.scrollHeight;
      } else {
        streamingTextEl = appendMessage({ role: "assistant", text: chunk });
      }
    } else if (evType === "run.done" || evType === "run.stopped" || evType === "run.failed" || evType === "run.cancelled") {
      streamingTextEl = null;
      const status = data.status || evType.replace("run.", "");
      appendMessage({ role: "faraday", text: "[Run " + status + "]" });
      fetchSignedSessions().catch(() => {});
    } else if (evType === "approval.decided") {
      const container = document.getElementById("rc-approvals");
      if (container && data.card_id) {
        const cards = container.querySelectorAll(".rc-approval");
        cards.forEach((card) => {
          if (card.getAttribute("data-card-id") === data.card_id) {
            card.remove();
          }
        });
      }
    } else if (evType === "run.approval") {
      fetchSignedSessions().catch(() => {});
    } else if (evType === "ping") {
      streamingTextEl = null;
      appendMessage({ role: "faraday", text: (data.title || "Notice") + (data.detail ? ": " + data.detail : "") });
    }
  }

  function renderSessions(sessions) {
    const list = document.getElementById("rc-session-list");
    if (!list) return;
    list.textContent = "";
    sessions.forEach((s) => {
      if (!activeSessionId && s.id) activeSessionId = s.id;
      const item = el("li");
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
          streamingTextEl = null;
          (s.messages || []).forEach(appendMessage);
        }
      });
      item.appendChild(btn);
      list.appendChild(item);
    });
  }

  function appendMessage(payload) {
    const container = document.getElementById("rc-messages");
    if (!container) return null;
    const row = el("div", { className: "rc-msg" });
    row.appendChild(el("span", { className: "rc-msg-role", textContent: (payload.role || "host") + ": " }));
    const textSpan = el("span", { className: "rc-msg-text", textContent: payload.text || "" });
    row.appendChild(textSpan);
    container.appendChild(row);
    container.scrollTop = container.scrollHeight;
    return textSpan;
  }

  async function buildUnlockProof(challenge) {
    // Require WebAuthn platform passkey assertion with UP+UV; no fallback.
    if (!navigator.credentials || typeof navigator.credentials.get !== "function" || !window.PublicKeyCredential) {
      throw new Error("WebAuthn platform passkey is required for unlock.");
    }
    if (!challenge || !challenge.credential_id || !challenge.nonce) {
      throw new Error("Unlock challenge is missing the enrolled passkey credential.");
    }
    const cred = await navigator.credentials.get({
      publicKey: {
        challenge: new TextEncoder().encode(challenge.nonce),
        rpId: challenge.rp_id || window.location.hostname,
        allowCredentials: [
          {
            type: "public-key",
            id: b64UrlToBytes(challenge.credential_id),
            transports: ["internal"],
          },
        ],
        userVerification: "required",
        timeout: 120000,
      },
    });
    if (!cred || !cred.response) {
      throw new Error("Passkey assertion failed.");
    }
    return {
      credential_id: cred.rawId ? bytesToB64Url(cred.rawId) : String(challenge.credential_id),
      authenticator_data: bytesToB64(cred.response.authenticatorData),
      client_data_json: bytesToB64(cred.response.clientDataJSON),
      signature: bytesToB64(cred.response.signature),
    };
  }

  async function readErrorDetail(res, fallback) {
    try {
      const errData = await res.json();
      if (errData && errData.error) return String(errData.error);
    } catch (_) {
      /* ignore */
    }
    return fallback;
  }

  async function requestUnlockAssertion() {
    const chRes = await fetch("/unlock", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + deviceToken },
      body: JSON.stringify({ request_challenge: true }),
    });
    if (!chRes.ok) {
      const reason = await readErrorDetail(chRes, "");
      throw new Error(reason ? "Unlock failed: " + reason : "Could not start unlock challenge.");
    }
    const chData = await chRes.json();
    const ch = chData.challenge;
    if (!ch || !ch.challenge_id) {
      throw new Error("Host did not return a valid unlock challenge.");
    }
    const assertion = await buildUnlockProof(ch);
    return { challengeId: ch.challenge_id, assertion };
  }

  function renderApprovals(cards) {
    const container = document.getElementById("rc-approvals");
    if (!container) return;
    container.textContent = "";
    cards.forEach((card) => {
      const row = el("div", { className: "rc-approval" });
      row.setAttribute("data-card-id", card.card_id || "");
      row.appendChild(el("div", { className: "rc-approval-title", textContent: card.title || card.kind || "Approval" }));
      if (card.content) {
        row.appendChild(el("pre", { className: "rc-approval-body", textContent: String(card.content) }));
      }
      // Show D4 outward fields when present
      const metaFields = [];
      if (Array.isArray(card.recipients) && card.recipients.length > 0) {
        metaFields.push("To: " + card.recipients.join(", "));
      } else if (typeof card.recipients === "string" && card.recipients.trim()) {
        metaFields.push("To: " + card.recipients.trim());
      }
      if (card.item) metaFields.push("Item: " + card.item);
      if (card.store) metaFields.push("Store: " + card.store);
      if (card.total_with_fees) metaFields.push("Total: " + card.total_with_fees);
      if (card.payment_method) metaFields.push("Payment: " + card.payment_method);
      if (metaFields.length > 0) {
        row.appendChild(el("div", { className: "rc-approval-meta", textContent: metaFields.join(" | ") }));
      }

      const approveBtn = el("button", { className: "rc-btn rc-btn--primary", textContent: "Approve", type: "button" });
      const denyBtn = el("button", { className: "rc-btn rc-btn--danger", textContent: "Deny", type: "button" });

      // "Don't ask again" checkbox ONLY when allow_dont_ask_again is true
      let dontAskCheckbox = null;
      if (card.allow_dont_ask_again === true) {
        const cbId = "dontask-" + (card.card_id || "");
        const cb = el("input", { type: "checkbox", id: cbId, className: "rc-dont-ask" });
        const label = el("label", { textContent: "Don't ask again for this recipient", for: cbId });
        dontAskCheckbox = cb;
        row.appendChild(cb);
        row.appendChild(label);
      }

      approveBtn.addEventListener("click", async () => {
        if (approveBtn.disabled) return;
        if (!window.confirm("Unlock device and approve: " + (card.title || card.card_id) + "?")) return;
        clearAppError();
        approveBtn.disabled = true;
        denyBtn.disabled = true;
        try {
          const { challengeId, assertion } = await requestUnlockAssertion();
          const approvePayload = {
            card_id: card.card_id,
            unlock_challenge_id: challengeId,
            unlock_assertion: assertion,
          };
          // Pass grant_standing when "Don't ask again" is checked
          if (dontAskCheckbox && dontAskCheckbox.checked) {
            approvePayload.grant_standing = true;
          }
          await signedPost("/approve", approvePayload);
        } catch (err) {
          showAppError(err && err.message ? err.message : "Approval failed.");
        } finally {
          approveBtn.disabled = false;
          denyBtn.disabled = false;
        }
      });

      denyBtn.addEventListener("click", async () => {
        if (denyBtn.disabled) return;
        clearAppError();
        approveBtn.disabled = true;
        denyBtn.disabled = true;
        try {
          await signedPost("/deny", { card_id: card.card_id });
        } catch (err) {
          showAppError(err && err.message ? err.message : "Deny failed.");
        } finally {
          approveBtn.disabled = false;
          denyBtn.disabled = false;
        }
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
      const sendBtn = document.getElementById("rc-send-btn");
      const prompt = input ? input.value.trim() : "";
      if (!prompt || !deviceToken || (sendBtn && sendBtn.disabled)) return;
      clearAppError();
      if (sendBtn) sendBtn.disabled = true;
      try {
        await signedPost("/send", { session_id: activeSessionId, prompt });
        if (input) input.value = "";
      } catch (err) {
        showAppError(err && err.message ? err.message : "Failed to send prompt.");
      } finally {
        if (sendBtn) sendBtn.disabled = false;
      }
    });
  }

  const stopBtn = document.getElementById("rc-stop-btn");
  if (stopBtn) {
    stopBtn.addEventListener("click", async () => {
      if (!deviceToken || stopBtn.disabled) return;
      clearAppError();
      stopBtn.disabled = true;
      try {
        await signedPost("/stop", { session_id: activeSessionId });
      } catch (err) {
        showAppError(err && err.message ? err.message : "Failed to stop run.");
      } finally {
        stopBtn.disabled = false;
      }
    });
  }

  // Unlock banner wiring
  const unlockBanner = document.getElementById("rc-unlock-banner");
  const unlockBtn = document.getElementById("rc-unlock-btn");
  if (unlockBtn) {
    unlockBtn.addEventListener("click", async () => {
      if (unlockBtn.disabled) return;
      clearAppError();
      unlockBtn.disabled = true;
      try {
        const { challengeId, assertion } = await requestUnlockAssertion();
        // Submit unlock
        const submitRes = await fetch("/unlock", {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: "Bearer " + deviceToken },
          body: JSON.stringify({ challenge_id: challengeId, assertion }),
        });
        if (!submitRes.ok) {
          const reason = await readErrorDetail(submitRes, "");
          showAppError(reason ? "Unlock failed: " + reason : "Passkey unlock was rejected by the host.");
          return;
        }
        // Hide banner, reload sessions with signed PoP, reconnect SSE
        if (unlockBanner) unlockBanner.hidden = true;
        await fetchSignedSessions();
        connectStream();
      } catch (err) {
        showAppError(err && err.message ? err.message : "Unlock failed.");
      } finally {
        unlockBtn.disabled = false;
      }
    });
  }

  // Sign out handler (revokes device server-side first, then wipes all local state & caches)
  async function signOut() {
    if (sseController) sseController.abort();
    if (deviceToken && deviceKeyPair && deviceKeyPair.privateKey) {
      try {
        await signedPost("/logout", {});
      } catch (_) {
        /* continue local wipe even if host is unreachable */
      }
    }
    deviceId = "";
    deviceToken = "";
    deviceKeyPair = null;
    pairingToken = "";
    activeSessionId = "";
    await clearKeyPair();
    await clearSessionState();
    try {
      sessionStorage.clear();
      localStorage.clear();
    } catch (_) {
      /* ignore */
    }
    clearAppError();
    // Wipe rendered conversation & approval DOM nodes immediately on sign-out
    for (const id of ["rc-messages", "rc-approvals", "rc-session-list"]) {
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
  }

  const signoutBtn = document.getElementById("rc-signout");
  if (signoutBtn) {
    signoutBtn.addEventListener("click", async () => {
      await signOut();
    });
  }

  // restoreSession: run on page load to persist paired session across browser-tab reloads
  async function restoreSession() {
    const sessionState = await loadSessionState();
    const keyPair = await loadKeyPair();
    if (!sessionState || !keyPair) return;

    deviceId = sessionState.deviceId || "";
    deviceToken = sessionState.deviceToken || "";
    counter = sessionState.counter || 0;
    deviceKeyPair = keyPair;

    // Verify token is still valid via /whoami
    const whoamiRes = await fetch("/whoami", {
      headers: { Authorization: "Bearer " + deviceToken },
    });
    if (!whoamiRes.ok) {
      // 401 unauthorized/revoked — clear IndexedDB and show pair view
      await clearKeyPair();
      await clearSessionState();
      deviceId = "";
      deviceToken = "";
      deviceKeyPair = null;
      const pairView = document.getElementById("rc-pair-view");
      const appView = document.getElementById("rc-app-view");
      if (appView) appView.hidden = true;
      if (pairView) pairView.hidden = false;
      return;
    }

    // Token valid — hide install panel and pair view, show app view
    const installPanel = document.getElementById("rc-install-panel");
    const pairView = document.getElementById("rc-pair-view");
    const appView = document.getElementById("rc-app-view");
    if (installPanel) installPanel.hidden = true;
    if (pairView) pairView.hidden = true;
    if (appView) appView.hidden = false;

    // Check unlock_valid
    const whoamiData = await whoamiRes.json();
    if (whoamiData.unlock_valid === false) {
      const banner = document.getElementById("rc-unlock-banner");
      if (banner) banner.hidden = false;
      return;
    }

    // Fetch sessions with signed PoP nonce and connect stream
    await fetchSignedSessions();
    connectStream();
  }

  // On page load: if pathname is /app, hide install panel immediately; otherwise restore session
  function initOnLoad() {
    if (window.location.pathname === "/app") {
      const installPanel = document.getElementById("rc-install-panel");
      if (installPanel) installPanel.hidden = true;
    }
    // Try to restore a previously paired session
    restoreSession();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initOnLoad);
  } else {
    initOnLoad();
  }
})();
