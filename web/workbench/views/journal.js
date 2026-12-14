import { emptyState, escapeHtml, fmtTime, icon } from "../ui.js";

function list(value) {
  return Array.isArray(value) ? value : [];
}

function statusDot(tone = "muted", label = "") {
  const clean = tone === "ok" || tone === "warn" || tone === "bad" ? tone : "muted";
  return `<span class="fa-plug-status"><span class="fa-plug-dot fa-plug-dot--${clean}" aria-hidden="true"></span>${escapeHtml(label)}</span>`;
}

export function renderJournal({ journal = null, loading = false, error = "" } = {}) {
  let body;
  if (!journal && loading) {
    body = emptyState("Preparing Faraday's report…", "Translating recent work, overnight progress, and service health into plain language.");
  } else if (!journal && error) {
    body = `<div class="fw-inline-alert fw-inline-alert--bad" role="alert"><strong>Could not load report.</strong> <span>${escapeHtml(error)}</span></div>`;
  } else {
    const night = journal?.nightshift || {};
    const services = list(journal?.services);
    const runs = list(journal?.recent_runs);
    const filesExplained = list(journal?.files_explained);
    const highlights = list(night.highlights);
    const rawLogs = list(night.raw_logs);

    body = `
      <div class="fa-journal-banner">
        <div>
          <span class="fw-eyebrow">Live Status Summary</span>
          <h2>${escapeHtml(journal?.headline || "Faraday is ready.")}</h2>
        </div>
        ${statusDot(night.active ? "ok" : "muted", night.status_label || (night.active ? "Working overnight" : "Idle"))}
      </div>

      <div class="fa-plug-kpis" aria-label="Journal summary">
        <div class="fa-plug-kpi"><span>Overnight Worker</span><strong>${night.active ? "Active" : "Idle"}</strong><small>${escapeHtml(night.status_label || "Ready")}</small></div>
        <div class="fa-plug-kpi"><span>Services Running</span><strong>${services.filter((s) => s.state === "ok").length}/${services.length}</strong><small>background health</small></div>
        <div class="fa-plug-kpi"><span>Recent Tasks</span><strong>${runs.length}</strong><small>latest assistant runs</small></div>
      </div>

      <section class="fa-plug-section">
        <div class="fa-plug-section-head">
          <div>
            <h2>Overnight &amp; Self-Build Report</h2>
            <p class="fw-muted">What Faraday has been doing on its own — without needing terminal commands.</p>
          </div>
        </div>
        <div class="fa-journal-card">
          ${
            highlights.length
              ? `<ul class="fa-journal-list">${highlights.map((h) => `<li>${escapeHtml(h)}</li>`).join("")}</ul>`
              : `<p class="fw-muted">No overnight activity recorded in this session yet. Start a nightshift run to see progress here.</p>`
          }
          ${
            night.morning_report
              ? `<details class="fa-journal-details"><summary>Read full Morning Report (MORNING.md)</summary><pre class="fw-code">${escapeHtml(night.morning_report)}</pre></details>`
              : ""
          }
          ${
            rawLogs.length
              ? `<details class="fa-journal-details"><summary>Technical service log (${rawLogs.length} lines)</summary><pre class="fw-code">${escapeHtml(rawLogs.join("\n"))}</pre></details>`
              : ""
          }
        </div>
      </section>

      <section class="fa-plug-section">
        <div class="fa-plug-section-head">
          <div>
            <h2>Recent Work &amp; Conversations</h2>
            <p class="fw-muted">Plain-English summary of what Faraday worked on and whether it stayed in an isolated copy.</p>
          </div>
        </div>
        ${
          runs.length
            ? `<div class="fa-plug-grid">${runs
                .map(
                  (run) => `<article class="fa-plug-card">
                    <div class="fa-plug-card-head">
                      <div>
                        <h3 class="fa-plug-card-title">${escapeHtml(run.project || "Chat")}</h3>
                        <span class="fa-plug-card-pub">${run.at ? escapeHtml(fmtTime(run.at)) : "Recent"}</span>
                      </div>
                      ${statusDot(run.tone, run.status_label)}
                    </div>
                    <p class="fa-plug-card-summary">${escapeHtml(run.summary || "")}</p>
                    <p class="fw-muted">${escapeHtml(run.explanation || "")}</p>
                  </article>`
                )
                .join("")}</div>`
            : `<p class="fw-empty-inline">No recent runs recorded yet.</p>`
        }
      </section>

      <section class="fa-plug-section">
        <div class="fa-plug-section-head">
          <div>
            <h2>System Health in Plain English</h2>
            <p class="fw-muted">What each background piece does and whether it is working properly.</p>
          </div>
        </div>
        <div class="fa-plug-grid">
          ${services
            .map(
              (svc) => `<article class="fa-plug-card">
                <div class="fa-plug-card-head">
                  <div>
                    <h3 class="fa-plug-card-title">${escapeHtml(svc.name || svc.unit)}</h3>
                    <span class="fa-plug-card-pub"><code>${escapeHtml(svc.unit || "")}</code></span>
                  </div>
                  ${statusDot(svc.state, svc.status_label)}
                </div>
                <p class="fa-plug-card-summary">${escapeHtml(svc.explanation || "")}</p>
              </article>`
            )
            .join("")}
        </div>
      </section>

      <section class="fa-plug-section">
        <div class="fa-plug-section-head">
          <div>
            <h2>What Faraday's Files &amp; Reports Mean</h2>
            <p class="fw-muted">A quick guide to the files and background jobs Faraday uses behind the scenes.</p>
          </div>
        </div>
        <div class="fa-plug-grid">
          ${filesExplained
            .map(
              (item) => `<article class="fa-plug-card">
                <h3 class="fa-plug-card-title">${escapeHtml(item.file || "")}</h3>
                <p class="fw-muted">${escapeHtml(item.plain_meaning || "")}</p>
              </article>`
            )
            .join("")}
        </div>
      </section>
    `;
  }

  return `<div class="fw-page fa-journal-page">
    <header class="fw-page-head">
      <div>
        <p class="fw-eyebrow">Activity &amp; Morning Brief</p>
        <h1>Journal</h1>
        <p class="fw-muted">Clear, plain-language reports on what Faraday is doing, what changed, and how everything is running.</p>
      </div>
      <div class="fw-page-actions">
        ${journal?.at ? `<span class="fw-card-meta">updated ${escapeHtml(fmtTime(journal.at))}</span>` : ""}
        <button type="button" class="fw-btn fw-btn--small" data-action="refresh">${icon("rotate")} Refresh</button>
      </div>
    </header>
    ${body}
  </div>`;
}
