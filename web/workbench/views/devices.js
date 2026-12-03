/** Devices view: pair a second computer, see it, and publish a website to it. */

import { escapeAttr, escapeHtml } from "../ui.js";

function projectLabel(project) {
  const s = project && typeof project === "object" ? project : {};
  return String(s.name || s.path || "").split("/").filter(Boolean).pop() || "This project";
}

function deviceLabel(device) {
  return String(device?.label || device?.name || "Device");
}

function renderJoin(join) {
  const steps = Array.isArray(join.steps) ? join.steps : [];
  const warning = String(join.warning || "");
  return `<div class="fa-device-join">
    <p class="fa-device-join-title">Join code for <strong>${escapeHtml(deviceLabel(join))}</strong></p>
    <div class="fa-device-code"><code>${escapeHtml(join.token)}</code><button type="button" class="fa-device-copy" data-action="copy-code">Copy</button></div>
    <p class="fa-device-hint">Paste it when the other computer asks. It only lets that one device host websites.</p>
    ${warning ? `<p class="fa-device-warning">${escapeHtml(warning)}</p>` : ""}
    <ol class="fa-device-steps">
      ${steps
        .map(
          (step) => `<li>
        <strong>${escapeHtml(step.title)}</strong>
        <p>${escapeHtml(step.detail)}</p>
        ${step.command ? `<div class="fa-device-code"><code>${escapeHtml(step.command)}</code><button type="button" class="fa-device-copy" data-action="copy-code">Copy</button></div>` : ""}
      </li>`,
        )
        .join("")}
    </ol>
  </div>`;
}

function renderSites(entry) {
  if (!entry) return "";
  if (entry.loading) return '<div class="fa-device-sites"><p class="fa-device-muted">Looking for websites…</p></div>';
  if (entry.error) return `<div class="fa-device-sites"><p class="fa-device-error">${escapeHtml(entry.error)}</p></div>`;
  const sites = Array.isArray(entry.sites) ? entry.sites : [];
  if (!sites.length) return '<div class="fa-device-sites"><p class="fa-device-muted">No websites on this computer yet.</p></div>';
  return `<div class="fa-device-sites">
    <p class="fa-device-sites-title">Websites on this computer</p>
    <ul>
      ${sites
        .map(
          (site) => `<li>
        <div>
          <strong>${escapeHtml(site.site || "website")}</strong>
          <p class="fa-device-muted">${escapeHtml(site.url || "")} · ${Number(site.files || 0)} files${site.running === false ? " · stopped" : ""}</p>
        </div>
        ${site.running === false ? "" : `<button type="button" class="fa-device-btn is-small" data-action="devices-stop-site" data-device="${escapeAttr(entry.device || "")}" data-site="${escapeAttr(site.site || "")}">Stop</button>`}
      </li>`,
        )
        .join("")}
    </ul>
  </div>`;
}

function renderDevice(device, state) {
  const online = Boolean(device.online);
  const can = Array.isArray(device.can) ? device.can : [];
  const planned = Array.isArray(device.planned) ? device.planned : [];
  const sites = state.deviceSites?.[device.id];
  return `<article class="fa-device-card${online ? " is-online" : ""}">
    <header class="fa-device-card-head">
      <span class="fa-device-dot${online ? " is-online" : ""}" aria-hidden="true"></span>
      <div class="fa-device-card-name">
        <h4>${escapeHtml(deviceLabel(device))}</h4>
        <p class="fa-device-meta">${escapeHtml(device.platform || "Unknown device")} · ${escapeHtml(device.last_seen_ago || "never seen")}</p>
      </div>
      <span class="fa-device-state">${online ? "Online" : "Offline"}</span>
    </header>
    <div class="fa-device-chips">
      ${can.map((item) => `<span class="fa-device-chip">${escapeHtml(item.label || item.id)}</span>`).join("")}
      ${planned
        .map(
          (item) =>
            `<span class="fa-device-chip is-planned" title="Not built yet">${escapeHtml(item.label || item.id)} · planned</span>`,
        )
        .join("")}
    </div>
    <div class="fa-device-actions">
      <button type="button" class="fa-device-btn is-small" data-action="devices-ping" data-device="${escapeAttr(device.id)}"${online ? "" : " disabled"}>Check connection</button>
      <button type="button" class="fa-device-btn is-small" data-action="devices-sites" data-device="${escapeAttr(device.id)}">Websites</button>
      <button type="button" class="fa-device-btn is-small is-quiet" data-action="devices-forget" data-device="${escapeAttr(device.id)}">Remove</button>
    </div>
    ${renderSites(sites)}
  </article>`;
}

export function renderDevicesPanel(state = {}) {
  const s = state && typeof state === "object" ? state : {};
  const payload = s.devices && typeof s.devices === "object" ? s.devices : null;
  const hub = payload?.hub && typeof payload.hub === "object" ? payload.hub : {};
  const devices = Array.isArray(payload?.devices) ? payload.devices : [];
  const online = devices.filter((device) => device?.online);
  const projects = Array.isArray(s.projects) ? s.projects.filter((project) => project?.path) : [];
  const busy = Boolean(s.devicesBusy);
  const error = String(s.devicesError || "");
  const notice = String(s.devicesNotice || "");
  const join = s.deviceJoin && s.deviceJoin.token ? s.deviceJoin : null;
  const running = Boolean(hub.running);
  const loading = busy && !payload;
  const disabled = busy ? " disabled" : "";
  // Bound to 127.0.0.1: nothing else can reach it, whatever the firewall says.
  const localOnly = hub.scope === "local" || /^https?:\/\/(127\.|localhost)/.test(String(hub.url || ""));

  const hubPanel = running
    ? `<section class="fa-device-panel fa-device-hub">
      <div class="fa-device-panel-head">
        <span class="fa-device-dot is-online" aria-hidden="true"></span>
        <h3>${localOnly ? "Open on this computer only" : "Open for devices"}</h3>
        <span class="fa-device-url">${escapeHtml(hub.url || "")}</span>
      </div>
      ${localOnly
        ? '<p>Only this computer can reach it, so no other device can join yet. Close it and choose "Open for devices" to let them.</p>'
        : `<p>Connected devices can host websites from this computer. Anyone else on your network still needs a join code.</p>
      <p class="fa-device-hint">Same Wi-Fi or Tailscale. If the other computer cannot reach this address, check its firewall.</p>`}
      <div class="fa-device-actions">
        ${
          hub.started_here
            ? `<button type="button" class="fa-device-btn" data-action="devices-stop"${disabled}>Close to devices</button>`
            : '<span class="fa-device-muted">Started in a terminal, so close it there.</span>'
        }
      </div>
    </section>`
    : `<section class="fa-device-panel">
      <div class="fa-device-panel-head">
        <span class="fa-device-dot" aria-hidden="true"></span>
        <h3>No devices connected yet</h3>
      </div>
      <p>Open Faraday to a second computer on your Wi-Fi or Tailscale. That computer can host websites for you. It cannot read this computer or run programs.</p>
      ${hub.problem && !/cannot reach the hub/.test(String(hub.problem)) ? `<p class="fa-device-muted">Last check: ${escapeHtml(hub.problem)}</p>` : ""}
      <div class="fa-device-actions">
        <button type="button" class="fa-device-btn is-primary" data-action="devices-start" data-scope="network"${disabled}>Open for devices</button>
        <button type="button" class="fa-device-btn" data-action="devices-start" data-scope="local"${disabled}>Only this computer</button>
      </div>
      <p class="fa-device-hint">“Only this computer” is for trying it out. Nothing outside this computer can reach it.</p>
    </section>`;

  const joinPanel = running
    ? `<section class="fa-device-panel">
      <h3>Connect a device</h3>
      <p>Give the other computer a short name, then run the commands it shows there.</p>
      <div class="fa-device-row">
        <input type="text" class="fa-device-input" data-device-name maxlength="40" placeholder="mac" aria-label="Name for the other computer" autocomplete="off">
        <button type="button" class="fa-device-btn is-primary" data-action="devices-pair"${disabled}>Get a join code</button>
      </div>
      ${join ? renderJoin(join) : ""}
    </section>`
    : "";

  const publishPanel =
    running && online.length
      ? `<section class="fa-device-panel">
      <h3>Publish a website</h3>
      <p>Send one project to a device. The device serves the files, so this computer can close afterwards.</p>
      ${
        projects.length
          ? `<div class="fa-device-form">
        <label class="fa-device-field">Project
          <select data-device-project>${projects
            .map((project) => `<option value="${escapeAttr(project.path)}">${escapeHtml(projectLabel(project))}</option>`)
            .join("")}</select>
        </label>
        <label class="fa-device-field">Device
          <select data-device-target>${online
            .map((device) => `<option value="${escapeAttr(device.id)}">${escapeHtml(deviceLabel(device))}</option>`)
            .join("")}</select>
        </label>
        <label class="fa-device-field">Website name <span class="fa-device-muted">(optional)</span>
          <input type="text" data-device-site maxlength="60" placeholder="from the project name" autocomplete="off">
        </label>
        <label class="fa-device-check"><input type="checkbox" data-device-public> Let other devices on that network open it</label>
      </div>
      <p class="fa-device-hint">Leave the box unchecked to keep the website reachable only from the device itself.</p>
      <button type="button" class="fa-device-btn is-primary" data-action="devices-publish"${disabled}>Publish website</button>`
          : '<p class="fa-device-muted">Add a project to Faraday first, then come back here.</p>'
      }
    </section>`
      : "";

  return `<div class="fa-devices">
    <header class="fa-devices-intro">
      <h2>Use another computer</h2>
      <p>A spare laptop or desktop can host websites for you, even when this computer is closed.</p>
    </header>
    ${error ? `<p class="fa-devices-error" role="alert">${escapeHtml(error)}</p>` : ""}
    ${notice ? `<p class="fa-devices-notice" role="status">${escapeHtml(notice)}</p>` : ""}
    ${loading ? '<p class="fa-device-empty">Checking this computer for connected devices…</p>' : ""}
    ${hubPanel}
    ${joinPanel}
    ${publishPanel}
    <section class="fa-devices-list" aria-label="Connected devices">
      <div class="fa-devices-list-head">
        <h3>Connected devices</h3>
        ${devices.length ? `<span class="fa-device-count">${online.length} of ${devices.length} online</span>` : ""}
      </div>
      ${
        devices.length
          ? devices.map((device) => renderDevice(device, s)).join("")
          : '<p class="fa-device-empty">Devices you connect will appear here. A device stays in this list after it goes offline, so you can check it later.</p>'
      }
    </section>
  </div>`;
}
