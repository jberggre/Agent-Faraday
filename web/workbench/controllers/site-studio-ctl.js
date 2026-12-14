/** Site Studio visual editor controller: canvas bridge, staging, saves, and AI edits. */

import { STUDIO_BLOCKS as DEFAULT_STUDIO_BLOCKS, stripDesignerHtml as defaultStripDesignerHtml } from "../components/site-studio.js";

/**
 * Create the Site Studio controller managing inspector sync, iframe messaging,
 * staging branches, saves, and prompt-driven updates.
 */
export function createSiteStudioController({
  api,
  root,
  state,
  render,
  requestError = (error) => (error instanceof Error ? error.message : String(error)),
  selectedRoute,
  buildRunRequest,
  isActiveRunStatus,
  loadDashboardSites,
  loadPreview,
  openModal,
  navigate,
  fetchLivePage,
  buildSavePayload,
  STUDIO_BLOCKS = DEFAULT_STUDIO_BLOCKS,
  stripDesignerHtml = defaultStripDesignerHtml,
}) {
  function bindStudioPaletteDrag(container = root) {
    if (!container) return;
    for (const btn of container.querySelectorAll?.("[data-drag-block]") || []) {
      if (btn.__faDragBound) continue;
      btn.__faDragBound = true;
      btn.addEventListener("dragstart", (event) => {
        const id = btn.dataset?.dragBlock || "";
        const blk = STUDIO_BLOCKS.find((item) => item.id === id);
        if (!blk || !event.dataTransfer) return;
        event.dataTransfer.effectAllowed = "copy";
        event.dataTransfer.setData("application/x-faraday-block-html", blk.html);
      });
    }
  }

  function sendStudioCommand(payload) {
    const frame = root?.querySelector?.("#fa-studio-canvas");
    frame?.contentWindow?.postMessage?.({ type: "fa-studio-command", ...payload }, "*");
  }

  function syncStudioInspectorDom() {
    if (state.activeModal !== "site-studio" || !state.siteStudio || !root) return;
    const saveBtn = root.querySelector?.('[data-action="studio-save"]');
    if (saveBtn) {
      saveBtn.textContent = state.siteStudio.saving
        ? "Saving…"
        : state.siteStudio.dirty
          ? "Save Changes *"
          : "Save Changes";
    }
    const undoBtn = root.querySelector?.('[data-action="studio-undo"]');
    if (undoBtn) {
      undoBtn.disabled = !(state.siteStudio.history || []).length;
    }
    const inspectorBody = root.querySelector?.(".fa-studio-inspector-body");
    const inspector = root.querySelector?.(".fa-studio-inspector");
    if (!inspectorBody && !inspector) return;
    import("../components/site-studio.js").then(({ renderSiteStudioModal }) => {
      const html = renderSiteStudioModal(state.siteStudio);
      if (!html || typeof globalThis.DOMParser === "undefined") return;
      const parsed = new globalThis.DOMParser().parseFromString(html, "text/html");
      const nextBody = inspectorBody ? parsed.querySelector(".fa-studio-inspector-body") : null;
      if (nextBody && inspectorBody.isConnected) {
        inspectorBody.innerHTML = nextBody.innerHTML;
        return;
      }
      const nextInspector = inspector ? parsed.querySelector(".fa-studio-inspector") : null;
      if (nextInspector && inspector.isConnected) {
        inspector.innerHTML = nextInspector.innerHTML;
      }
    }).catch(() => {});
  }

  async function openSiteStudio(sitePath, triggerEl = null) {
    const card = (state.sitesData?.sites || []).find((s) => s.path === sitePath)
      || { path: sitePath, name: sitePath.split("/").pop() || "Site" };
    state.siteStudio = {
      project: sitePath,
      name: card.name,
      site: card,
      mode: "design",
      viewport: "desktop",
      loading: true,
      error: "",
      found: false,
      entry: "",
      html: "",
      cssFile: "",
      css: "",
      devServer: card.dev_server || null,
      selected: null,
      history: [],
      dirty: false,
      dirtyColor: false,
      dirtyBg: false,
      saving: false,
      saveError: "",
      notice: "",
      prompt: "",
      promptBusy: false,
      promptStatus: "",
      promptError: "",
      live: null,
      stage: null,
    };
    openModal("site-studio", triggerEl);
    try {
      let stage = null;
      try {
        const info = await api.get("/workbench/sites/stage", { project: sitePath });
        if (info?.ok) {
          stage = {
            active: Boolean(info.active),
            branch: String(info.branch || ""),
            path: String(info.path || ""),
            review: null,
            confirm: "",
            busy: false,
            error: "",
          };
        }
      } catch {
        stage = null; // Not a git folder: the studio simply offers no staging.
      }
      const page = await api.get(
        "/workbench/sites/page",
        stage?.active ? { project: sitePath, staging: "1" } : { project: sitePath },
      );
      let live = null;
      if (!page?.found) {
        try {
          live = fetchLivePage
            ? await fetchLivePage(sitePath)
            : await api.get("/workbench/sites/live", { project: sitePath });
        } catch (error) {
          live = { found: false, note: `The live page could not be read: ${requestError(error)}` };
        }
      }
      if (state.activeModal !== "site-studio" || state.siteStudio?.project !== sitePath) return;
      state.siteStudio = {
        ...state.siteStudio,
        live,
        stage,
        loading: false,
        found: Boolean(page?.found),
        name: String(page?.name || state.siteStudio.name),
        entry: String(page?.entry || ""),
        html: String(page?.html || ""),
        cssFile: String(page?.css_file || ""),
        css: String(page?.css || ""),
        inlinedCss: String(page?.inlined_css || ""),
        branch: String(page?.branch || ""),
        devServer: page?.dev_server || state.siteStudio.devServer,
        selected: null,
        history: [],
        dirty: false,
      };
    } catch (error) {
      if (state.activeModal !== "site-studio" || state.siteStudio?.project !== sitePath) return;
      state.siteStudio = { ...state.siteStudio, loading: false, error: requestError(error) };
    }
    render();
  }

  async function reloadStudioPage(studio) {
    const staging = studio.stage?.active;
    const fresh = await api.get(
      "/workbench/sites/page",
      staging ? { project: studio.project, staging: "1" } : { project: studio.project },
    );
    studio.found = Boolean(fresh?.found);
    studio.entry = String(fresh?.entry || studio.entry);
    studio.html = String(fresh?.html || "");
    studio.cssFile = String(fresh?.css_file || "");
    studio.css = String(fresh?.css || "");
    studio.selected = null;
    studio.dirty = false;
  }

  async function saveSiteStudio() {
    const studio = state.siteStudio;
    if (!studio || studio.saving || !studio.found) return;
    studio.saving = true;
    studio.saveError = "";
    studio.notice = "";
    render();
    try {
      const cleanHtml = stripDesignerHtml(studio.html || "");
      const body = buildSavePayload
        ? buildSavePayload(studio, cleanHtml)
        : {
          project: studio.project,
          entry: studio.entry || "index.html",
          html: cleanHtml,
          ...(studio.stage?.active ? { staging: true } : {}),
          ...(studio.cssFile ? { css_file: studio.cssFile, css: studio.css || "" } : {}),
        };
      const payload = await api.post("/workbench/sites/save", body);
      studio.html = cleanHtml;
      studio.dirty = false;
      const branchNote = payload?.branch ? ` on branch ${payload.branch}` : "";
      const checksNote = Array.isArray(payload?.checks) && payload.checks.length
        ? ` · ${payload.checks.filter((c) => c.ok).length}/${payload.checks.length} checks passed`
        : "";
      studio.notice = `Saved ${(payload?.saved_files || [studio.entry || "index.html"]).join(", ")}${branchNote}${checksNote}`;
      void loadDashboardSites?.();
      if (state.route.project === studio.project) void loadPreview?.(false);
    } catch (error) {
      studio.saveError = requestError(error);
    } finally {
      studio.saving = false;
      render();
    }
  }

  async function runSiteStageAction(action, { confirmMerge, mergeStage } = {}) {
    const studio = state.siteStudio;
    if (!studio || !studio.stage || studio.stage.busy) return;
    const stage = studio.stage;
    stage.busy = true;
    stage.error = "";
    render();
    try {
      if (action === "start") {
        const info = await api.post("/workbench/sites/stage/start", { project: studio.project });
        Object.assign(stage, {
          active: true,
          branch: String(info?.branch || ""),
          path: String(info?.path || ""),
          review: null,
          confirm: "",
        });
        await reloadStudioPage(studio);
        studio.notice = "Staging branch started. Changes go there; the live site is not changed.";
      } else if (action === "review") {
        if (studio.dirty) await saveSiteStudio();
        const diff = await api.get("/workbench/sites/stage", { project: studio.project, diff: "1" });
        stage.review = { files: diff?.files || [], diff: String(diff?.diff || ""), digest: String(diff?.digest || "") };
        stage.confirm = "";
      } else if (action === "discard") {
        if (typeof globalThis.confirm === "function" && !globalThis.confirm("Discard the staging branch? The changes made there are removed. The live site is not touched.")) return;
        await api.post("/workbench/sites/stage/discard", { project: studio.project });
        Object.assign(stage, { active: false, branch: "", path: "", review: null, confirm: "" });
        await reloadStudioPage(studio);
        studio.notice = "Staging branch discarded. The live site was not changed.";
      } else if (action === "merge") {
        if (!stage.review?.digest) {
          stage.error = "Review the diff first. Nothing was merged.";
          return;
        }
        const confirmed = confirmMerge
          ? confirmMerge()
          : (typeof globalThis.confirm !== "function"
            || globalThis.confirm("Merge these staging changes into the live folder? Nothing is pushed to any remote."));
        if (!confirmed) return;
        const done = mergeStage
          ? await mergeStage(studio.project, stage.review.digest)
          : await api.post("/workbench/sites/stage/merge", { project: studio.project, digest: stage.review.digest, confirm: true });
        Object.assign(stage, { active: false, branch: "", path: "", review: null, confirm: "" });
        await reloadStudioPage(studio);
        studio.notice = `Merged into the live folder${done?.commit ? ` (${String(done.commit).slice(0, 7)})` : ""}. Nothing was pushed to any remote.`;
        void loadDashboardSites?.();
      }
    } catch (error) {
      stage.error = requestError(error);
    } finally {
      stage.busy = false;
      render();
    }
  }

  async function submitStudioPrompt() {
    const studio = state.siteStudio;
    if (!studio || studio.promptBusy) return;
    const prompt = String(root?.querySelector?.("#fa-studio-prompt")?.value ?? studio.prompt ?? "").trim();
    if (!prompt) {
      studio.promptError = "Write what you would like Faraday to change on this site.";
      render();
      return;
    }
    studio.prompt = prompt;
    studio.promptBusy = true;
    studio.promptError = "";
    studio.promptStatus = "Connecting site workspace…";
    studio.notice = "";
    render();
    try {
      // On a staging branch the run works inside the staging folder, so the live folder is not touched.
      const opened = studio.stage?.active && studio.stage.path
        ? { ...(await api.post("/workbench/projects", { path: studio.stage.path })), project: studio.stage.path }
        : await api.post("/workbench/sites/open", { project: studio.project, name: studio.site?.name || studio.name });
      if (Array.isArray(opened?.projects)) state.projects = opened.projects;
      const projectPath = String(opened?.project || studio.project);
      studio.promptStatus = "Starting Faraday run…";
      render();
      const started = await api.post("/workbench/runs", buildRunRequest({
        prompt,
        workspace: projectPath,
        route: selectedRoute(projectPath),
        worktree: "off",
      }), { timeoutMs: 150000 });
      const runId = String(started?.run_id || "");
      if (!runId) throw new Error("Faraday could not start this site update.");
      for (let tick = 0; tick < 180; tick += 1) {
        await new Promise((resolve) => globalThis.setTimeout(resolve, 900));
        if (state.activeModal !== "site-studio") return;
        const detail = await api.get(`/workbench/runs/${encodeURIComponent(runId)}`);
        const run = detail?.run || detail;
        const status = String(run?.status || "");
        studio.promptStatus = status === "done"
          ? "Finished! Reloading site preview…"
          : status === "awaiting_approval"
            ? "Needs approval — click Open in Builder to review and allow."
            : `Working (${status || "running"})…`;
        if (!isActiveRunStatus(status)) {
          if (status === "failed" || status === "cancelled" || status === "rejected") {
            studio.promptError = String(run?.error || run?.reason || `Run ended (${status}).`);
          }
          break;
        }
      }
      const fresh = await api.get(
        "/workbench/sites/page",
        studio.stage?.active ? { project: studio.project, staging: "1" } : { project: projectPath },
      );
      if (state.activeModal === "site-studio" && state.siteStudio?.project === studio.project) {
        studio.found = Boolean(fresh?.found);
        studio.entry = String(fresh?.entry || studio.entry);
        studio.html = String(fresh?.html || studio.html);
        studio.cssFile = String(fresh?.css_file || studio.cssFile);
        studio.css = String(fresh?.css || studio.css);
        studio.selected = null;
        studio.dirty = false;
        studio.notice = "Updated site reloaded from disk.";
      }
      void loadDashboardSites?.();
    } catch (error) {
      studio.promptError = requestError(error);
    } finally {
      studio.promptBusy = false;
      render();
    }
  }

  function onMessage(event) {
    if (state.activeModal !== "site-studio" || !state.siteStudio) return;
    const frame = root?.querySelector?.("#fa-studio-canvas");
    if (!frame?.contentWindow || event.source !== frame.contentWindow) return;
    const msg = event.data;
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "fa-studio-select") {
      state.siteStudio.selected = msg;
      state.siteStudio.dirtyColor = false;
      state.siteStudio.dirtyBg = false;
      syncStudioInspectorDom();
    } else if (msg.type === "fa-studio-clear-select") {
      state.siteStudio.selected = null;
      state.siteStudio.dirtyColor = false;
      state.siteStudio.dirtyBg = false;
      syncStudioInspectorDom();
    } else if (msg.type === "fa-studio-sync" && typeof msg.html === "string") {
      const cleaned = stripDesignerHtml(msg.html);
      if (cleaned !== state.siteStudio.html) {
        state.siteStudio.history = [...(state.siteStudio.history || []).slice(-24), state.siteStudio.html];
        state.siteStudio.html = cleaned;
        state.siteStudio.dirty = true;
      }
      syncStudioInspectorDom();
    }
  }

  function onInput(input) {
    if (!state.siteStudio) return false;
    if (input?.id === "fa-studio-html-code") {
      state.siteStudio.html = input.value;
      state.siteStudio.dirty = true;
      return true;
    }
    if (input?.id === "fa-studio-css-code") {
      state.siteStudio.css = input.value;
      state.siteStudio.dirty = true;
      return true;
    }
    if (input?.id === "fa-studio-prompt") {
      state.siteStudio.prompt = input.value;
      return true;
    }
    if (input?.id === "fa-studio-prop-color") {
      state.siteStudio.dirtyColor = true;
      return true;
    }
    if (input?.id === "fa-studio-prop-bg") {
      state.siteStudio.dirtyBg = true;
      return true;
    }
    return false;
  }

  function onChange(target) {
    if (!state.siteStudio) return false;
    if (target?.id === "fa-studio-prop-color") {
      state.siteStudio.dirtyColor = true;
      return true;
    }
    if (target?.id === "fa-studio-prop-bg") {
      state.siteStudio.dirtyBg = true;
      return true;
    }
    return false;
  }

  function onClick(target) {
    const action = target?.dataset?.action;
    if (action === "studio-mode" && state.siteStudio) {
      state.siteStudio.mode = target.dataset.mode === "code" ? "code" : "design";
      render();
      return true;
    }
    if (action === "studio-viewport" && state.siteStudio) {
      state.siteStudio.viewport = target.dataset.viewport || "desktop";
      render();
      return true;
    }
    if (action === "studio-save") {
      void saveSiteStudio();
      return true;
    }
    if (action === "studio-open-builder" && state.siteStudio) {
      if (state.siteStudio.dirty && !(globalThis.confirm?.("Discard unsaved Site Studio changes?") ?? true)) return true;
      const path = state.siteStudio.project;
      const name = state.siteStudio.site?.name || state.siteStudio.name;
      void api.post("/workbench/sites/open", { project: path, name }).then((opened) => {
        if (Array.isArray(opened?.projects)) state.projects = opened.projects;
        state.activeModal = "";
        state.siteStudio = null;
        navigate({ tab: "build", project: String(opened?.project || path) });
      }).catch((err) => {
        const msg = `Could not open in Builder: ${requestError(err)}`;
        if (state.siteStudio) state.siteStudio.saveError = msg;
        else state.errors.chat = msg;
        render();
      });
      return true;
    }
    if (action === "studio-insert-block" && state.siteStudio) {
      const blk = STUDIO_BLOCKS.find((item) => item.id === target.dataset.blockId);
      if (blk) {
        sendStudioCommand({ action: "insert-block", html: blk.html, blockBid: state.siteStudio.selected?.blockBid || "" });
      }
      return true;
    }
    if (action === "studio-block-action" && state.siteStudio) {
      const op = target.dataset.studioOp || "";
      if (op && state.siteStudio.selected?.blockBid) {
        sendStudioCommand({ action: op, bid: state.siteStudio.selected.bid, blockBid: state.siteStudio.selected.blockBid });
      }
      return true;
    }
    if (action === "studio-align" && state.siteStudio?.selected) {
      const align = target.dataset.align || "left";
      sendStudioCommand({ action: "patch", bid: state.siteStudio.selected.bid, styles: { textAlign: align } });
      return true;
    }
    if (action === "studio-apply-props" && state.siteStudio?.selected) {
      const sel = state.siteStudio.selected;
      const text = root.querySelector("#fa-studio-prop-text")?.value;
      const href = root.querySelector("#fa-studio-prop-href")?.value;
      const color = root.querySelector("#fa-studio-prop-color")?.value;
      const backgroundColor = root.querySelector("#fa-studio-prop-bg")?.value;
      const fontSize = root.querySelector("#fa-studio-prop-size")?.value;
      const padding = root.querySelector("#fa-studio-prop-pad")?.value;
      const includeColor = Boolean(state.siteStudio.dirtyColor || sel.styles?.color);
      const includeBg = Boolean(state.siteStudio.dirtyBg || sel.styles?.backgroundColor);
      sendStudioCommand({
        action: "patch",
        bid: sel.bid,
        ...(typeof text === "string" ? { text } : {}),
        ...(typeof href === "string" ? { href } : {}),
        styles: {
          ...(includeColor && color ? { color } : {}),
          ...(includeBg && backgroundColor ? { backgroundColor } : {}),
          ...(fontSize ? { fontSize } : {}),
          ...(padding !== undefined && padding !== "" ? { padding } : {}),
        },
      });
      return true;
    }
    if (action === "studio-undo" && state.siteStudio?.history?.length) {
      const prev = state.siteStudio.history.pop();
      if (typeof prev === "string") {
        state.siteStudio.html = prev;
        state.siteStudio.selected = null;
        state.siteStudio.dirty = true;
        render();
      }
      return true;
    }
    if (action === "studio-reload" && state.siteStudio) {
      void openSiteStudio(state.siteStudio.project);
      return true;
    }
    if (action === "studio-prompt-chip" && state.siteStudio) {
      const chipPrompt = String(target.dataset.prompt || "");
      const box = root.querySelector("#fa-studio-prompt");
      if (box) box.value = chipPrompt;
      state.siteStudio.prompt = chipPrompt;
      box?.focus();
      return true;
    }
    if (action === "studio-prompt-submit") {
      void submitStudioPrompt();
      return true;
    }
    return false;
  }

  globalThis.addEventListener?.("message", onMessage);

  function destroy() {
    globalThis.removeEventListener?.("message", onMessage);
  }

  return {
    bindStudioPaletteDrag,
    sendStudioCommand,
    syncStudioInspectorDom,
    openSiteStudio,
    reloadStudioPage,
    runSiteStageAction,
    saveSiteStudio,
    submitStudioPrompt,
    onClick,
    onInput,
    onChange,
    destroy,
  };
}
