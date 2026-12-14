import test from "node:test";
import assert from "node:assert/strict";

import {
  applyRunEvent,
  buildRunRequest,
  collectChangedFiles,
  friendlyRunError,
  loadRouteChoice,
  mergeReattachedTurn,
  pickActiveRun,
  renderBuildPanel,
  renderPlanApprovals,
  saveRouteChoice,
  turnFromRun,
} from "../app-chat.js";
import { renderShell } from "../app-shell.js";

const project = { name: "Bakery site", path: "/work/bakery" };

function turn(overrides = {}) {
  return {
    id: "run-1",
    prompt: "Build the site",
    status: "queued",
    text: "",
    steps: [],
    files: [],
    approvals: [],
    ...overrides,
  };
}

function event(kind, data = {}, extra = {}) {
  return { id: 1, kind, run_id: "run-1", data, ...extra };
}

function panel(overrides = {}) {
  return renderBuildPanel({ project, turns: [], draft: "", busy: false, error: "", approvals: [], ...overrides });
}

test("run.started creates a turn and leaves the input array alone", () => {
  const before = [];
  const turns = applyRunEvent(before, event("run.started", { run_id: "run-1", prompt: "Make a page" }));
  assert.deepEqual(before, []);
  assert.equal(turns.length, 1);
  assert.equal(turns[0].id, "run-1");
  assert.equal(turns[0].prompt, "Make a page");
  assert.equal(turns[0].status, "running");
  assert.deepEqual(turns[0].steps, []);
  assert.deepEqual(turns[0].files, []);
  assert.deepEqual(turns[0].approvals, []);
});

test("run.delta events accumulate into the answer", () => {
  let turns = applyRunEvent([], event("run.started", { run_id: "run-1", prompt: "Tell me" }));
  turns = applyRunEvent(turns, event("run.delta", { text: "Hello " }, { id: 2 }));
  turns = applyRunEvent(turns, event("run.delta", { text: "world" }, { id: 3 }));
  assert.equal(turns[0].text, "Hello world");
  assert.equal(turns[0].status, "streaming");
});

test("run.tool adds a step and collects each written file once", () => {
  let turns = [turn()];
  for (const [index, [tool, path]] of [
    ["fs_write", "notes.txt"],
    ["fs_patch", "notes.txt"],
    ["fs_edit", "other.txt"],
    ["fs_multi_edit", "third.txt"],
  ].entries()) {
    turns = applyRunEvent(
      turns,
      event("run.tool", { tool, target: path, arguments: { path }, result: { ok: true } }, { id: index + 2 })
    );
  }
  assert.deepEqual(turns[0].steps, [
    { tool: "fs_write", target: "notes.txt", ok: true },
    { tool: "fs_patch", target: "notes.txt", ok: true },
    { tool: "fs_edit", target: "other.txt", ok: true },
    { tool: "fs_multi_edit", target: "third.txt", ok: true },
  ]);
  assert.deepEqual(turns[0].files, ["notes.txt", "other.txt", "third.txt"]);

  turns = applyRunEvent(
    turns,
    event("run.tool", { tool: "shell_run", target: "npm test", arguments: {}, result: { ok: false } }, { id: 10 })
  );
  assert.deepEqual(turns[0].steps.at(-1), { tool: "shell_run", target: "npm test", ok: false });
  assert.deepEqual(turns[0].files, ["notes.txt", "other.txt", "third.txt"]);
});

test("run.approval adds a pending card and a decision updates it in place", () => {
  let turns = [turn()];
  turns = applyRunEvent(
    turns,
    event("run.approval", { approval_id: "ap-1", tool: "fs_write", kind: "write", target: "notes.txt" })
  );
  assert.equal(turns[0].approvals.length, 1);
  assert.equal(turns[0].approvals[0].id, "ap-1");
  assert.equal(turns[0].approvals[0].status, "pending");
  assert.equal(turns[0].approvals[0].target, "notes.txt");
  assert.equal(turns[0].approvals[0].run_id, "run-1");

  turns = applyRunEvent(turns, event("run.approval", { approval_id: "ap-1", status: "approved" }, { id: 3 }));
  assert.equal(turns[0].approvals.length, 1);
  assert.equal(turns[0].approvals[0].status, "approved");
  assert.equal(turns[0].approvals[0].tool, "fs_write");

  const html = panel({ turns });
  assert.doesNotMatch(html, /data-action="build-approve"/);
  assert.match(html, /Allowed/);
});

test("run.done, run.failed and run.cancelled settle the turn", () => {
  let done = applyRunEvent([turn()], event("run.done", { status: "succeeded", text: "All done" }));
  assert.equal(done[0].status, "done");
  assert.equal(done[0].text, "All done");
  assert.match(panel({ turns: done }), /Done/);

  let failed = applyRunEvent([turn()], event("run.failed", { status: "failed", reason: "The GPU was too hot" }));
  assert.equal(failed[0].status, "failed");
  assert.equal(failed[0].reason, "The GPU was too hot");
  const failedHtml = panel({ turns: failed });
  assert.match(failedHtml, /The GPU was too hot/);
  assert.doesNotMatch(failedHtml, /Faraday is working/);

  let cancelled = applyRunEvent([turn()], event("run.cancelled", { status: "cancelled", reason: "You stopped it" }));
  assert.equal(cancelled[0].status, "cancelled");
  assert.equal(cancelled[0].reason, "You stopped it");
  assert.match(panel({ turns: cancelled }), /Stopped/);
});

test("unknown or malformed events are ignored without throwing", () => {
  const before = [turn()];
  assert.deepEqual(applyRunEvent(before, { id: 9, kind: "run.model_retry", data: {} }), before);
  assert.deepEqual(applyRunEvent(before, { id: 10, kind: "something.else", data: null }), before);
  assert.doesNotThrow(() => applyRunEvent(before, { kind: "run.delta", data: null }));
  assert.doesNotThrow(() => applyRunEvent(before, null));
  assert.deepEqual(before, [turn()]);
});

test("changed files are deduplicated newest first across turns", () => {
  const turns = [
    turn({ id: "run-1", files: ["old.txt", "shared.txt"] }),
    turn({ id: "run-2", files: ["shared.txt", "new.txt"] }),
  ];
  assert.deepEqual(collectChangedFiles(turns), ["new.txt", "shared.txt", "old.txt"]);
});

test("the build panel starts with a heading and a composer, not a placeholder", () => {
  const html = panel({ draft: "Hello", turns: [] });
  assert.match(html, /What should we build in Bakery site\?/);
  assert.match(html, /<textarea[^>]*>Hello<\/textarea>/);
  assert.match(html, /data-action="build-send"/);
  assert.doesNotMatch(html, /<summary>Advanced<\/summary>/);
  assert.doesNotMatch(html, /Stop/);
  assert.doesNotMatch(html, /arrives in the next step/);
  assert.doesNotMatch(html, /Workspace|Mode|Permissions/);
});

test("the route menu has four plain-word choices and defaults to Auto", () => {
  const html = panel({ routeMenuOpen: true });
  assert.match(html, /data-action="composer-route-mode"[^>]*aria-expanded="true"/);
  assert.match(html, /<span>Auto<\/span>/);
  assert.match(html, /data-route="auto" aria-selected="true">Auto</);
  assert.match(html, /data-route="deep" aria-selected="false">Deep think</);
  assert.match(html, /data-route="fast" aria-selected="false">Fast</);
  assert.match(html, /data-route="private" aria-selected="false">Private</);
  assert.match(html, /nothing leaves this computer/i);
});

test("the route selector restores a stored per-project choice", () => {
  const storage = { getItem: () => JSON.stringify({ [project.path]: "deep" }) };
  const choice = loadRouteChoice(project.path, storage);
  assert.equal(choice, "deep");
  assert.match(panel({ routeChoice: choice, routeMenuOpen: true }), /data-route="deep" aria-selected="true"/);
});

test("route preference storage failures safely use Auto", () => {
  const unavailable = {
    getItem() { throw new Error("storage disabled"); },
    setItem() { throw new Error("storage disabled"); },
  };
  assert.equal(loadRouteChoice(project.path, unavailable), "auto");
  assert.doesNotThrow(() => saveRouteChoice(project.path, "private", unavailable));
  assert.match(panel({ routeChoice: loadRouteChoice(project.path, unavailable), routeMenuOpen: true }), /data-route="auto" aria-selected="true"/);
});

test("route preferences are saved per project under one storage key", () => {
  const entries = new Map();
  const storage = {
    getItem(key) { return entries.get(key) || null; },
    setItem(key, value) { entries.set(key, value); },
  };
  saveRouteChoice(project.path, "deep", storage);
  saveRouteChoice("/work/other", "private", storage);
  assert.equal(entries.size, 1);
  assert.equal(loadRouteChoice(project.path, storage), "deep");
  assert.equal(loadRouteChoice("/work/other", storage), "private");
});

test("the build request includes the selected route", () => {
  assert.deepEqual(
    buildRunRequest({ prompt: "Build it", workspace: project.path, sessionId: "session-1", route: "fast" }),
    {
      prompt: "Build it",
      workspace: project.path,
      agent: "builder",
      mode: "build",
      perms: "smart",
      session_id: "session-1",
      route: "fast",
      worktree: "ask",
    },
  );
});

test("/plan slash command and approval mode picker replace the Plan first button", () => {
  assert.equal(buildRunRequest({ prompt: "/plan Build it", workspace: project.path }).mode, "plan");
  assert.equal(buildRunRequest({ prompt: "/plan Build it", workspace: project.path }).prompt, "Build it");
  assert.equal(buildRunRequest({ prompt: "Build it", workspace: project.path, perms: "full_access" }).perms, "full_access");
  const approvedPlan = { run_id: "run-1", items: [{ kind: "write", target: "index.html" }] };
  const build = buildRunRequest({ prompt: "/plan Go", workspace: project.path, approvedPlan });
  assert.equal(build.mode, "build");
  assert.deepEqual(build.approved_plan, approvedPlan);
  assert.equal("approved_plan" in buildRunRequest({ prompt: "Build it", workspace: project.path }), false);
  const html = panel({ permsChoice: "full_access", permsMenuOpen: true });
  assert.doesNotMatch(html, /toggle-plan-first/);
  assert.match(html, /How should actions be approved\?/);
  assert.match(html, /Ask for approval/);
  assert.match(html, /Auto/);
  assert.match(html, /Full access/);
});

test("a finished plan lists its approvals with one button to build", () => {
  const turns = applyRunEvent(
    [{ id: "run-1", runId: "run-1", status: "running", approvals: [] }],
    {
      kind: "run.done",
      run_id: "run-1",
      data: {
        text: "plan",
        planned: [
          { kind: "write", target: "index.html" },
          { kind: "shell", target: "npm test" },
          { kind: "network", target: "https://x" },
        ],
      },
    },
  );
  assert.deepEqual(turns[0].planned, [
    { kind: "write", target: "index.html" },
    { kind: "shell", target: "npm test" },
  ]);
  const html = renderPlanApprovals(turns[0], "run-1");
  assert.match(html, /data-plan-item="0" checked/);
  assert.match(html, /<code>npm test<\/code>/);
  assert.match(html, /data-action="plan-build"/);
  assert.match(html, /Approve and build/);
  assert.doesNotMatch(renderPlanApprovals({ ...turns[0], planBuilt: true }, "run-1"), /plan-build/);
});

const catalogue = [
  {
    id: "ollama",
    label: "This computer",
    hosted: false,
    available: true,
    reason: "",
    models: [
      { id: "ollama:qwen3:8b", model: "qwen3:8b", label: "qwen3:8b", available: true, reason: "" },
      { id: "ollama:old", model: "old", label: "old", available: false, reason: "broken" },
    ],
  },
  {
    id: "anthropic",
    label: "Claude",
    hosted: true,
    available: false,
    reason: "No API key is set for this provider",
    models: [
      {
        id: "anthropic:claude",
        model: "claude",
        label: "claude",
        available: false,
        reason: "No API key is set for this provider",
      },
    ],
  },
];

test("the model picker offers Auto and greys out what cannot answer", () => {
  const html = panel({ modelCatalogue: catalogue, modelBoxOpen: true });
  assert.match(html, /data-action="model-box"/);
  assert.match(html, /Automatic \(best match\)/);
  // Auto is a row of its own, selected while no model is chosen.
  assert.match(html, /fa-mp-row fa-mp-auto is-selected[\s\S]*?data-action="pick-composer-model" data-model=""/);
  assert.match(html, /data-action="toggle-provider" data-provider="ollama" checked/);
  assert.match(html, /data-action="toggle-provider" data-provider="anthropic" checked/);
  assert.match(html, /No API key is set for this provider/);
  assert.match(html, /data-model="ollama:old"[^>]*disabled/);
  assert.match(html, /data-model="anthropic:claude"[^>]*disabled/);
  assert.doesNotMatch(panel({ modelCatalogue: catalogue }), /fa-app-model-menu/);
});

test("a switched-off provider cannot be picked", () => {
  const html = panel({ modelCatalogue: catalogue, modelBoxOpen: true, providerChoice: ["anthropic"] });
  assert.match(html, /data-model="ollama:qwen3:8b"[^>]*disabled/);
  assert.match(html, /data-action="toggle-provider" data-provider="ollama">/);
});

test("a chosen model and provider switches travel with the run", () => {
  const body = buildRunRequest({
    prompt: "x",
    workspace: project.path,
    model: "ollama:qwen3:8b",
    providers: ["ollama"],
  });
  assert.equal(body.model, "ollama:qwen3:8b");
  assert.deepEqual(body.providers, ["ollama"]);
  const auto = buildRunRequest({ prompt: "x", workspace: project.path, model: "", providers: [] });
  assert.equal("model" in auto, false);
  assert.equal("providers" in auto, false);
});

test("the shell names the model chosen for the project", () => {
  const html = renderShell({
    route: { tab: "build", project: project.path },
    projects: [project],
    modelChoice: "ollama:qwen3:8b",
    modelCatalogue: catalogue,
  });
  assert.match(html, /Qwen 3 · 8B dense/);
  assert.match(html, /chosen for this project/);
});

test("a private project selects Private and locks the route pill", () => {
  const html = panel({ project: { ...project, private: true }, routeMenuOpen: true });
  assert.match(html, /data-action="composer-route-mode"[^>]*disabled/);
  assert.match(html, /data-route="private" aria-selected="true"/);
  assert.doesNotMatch(html, /data-route="auto" aria-selected="true"/);
  const shell = renderShell({
    route: { tab: "build", project: project.path },
    projects: [{ ...project, private: true }],
  });
  assert.match(shell, /data-action="composer-route-mode"[^>]*disabled/);
  assert.match(shell, /<span>Private<\/span>/);
});

test("a streaming turn shows the message, answer and plain steps", () => {
  const html = panel({
    turns: [
      turn({
        prompt: "Make it",
        status: "streaming",
        text: "Working on it",
        steps: [
          { tool: "fs_read", target: "notes.txt", ok: true },
          { tool: "fs_write", target: "notes.txt", ok: true },
          { tool: "shell_run", target: "npm test", ok: false },
        ],
      }),
    ],
  });
  assert.match(html, /fa-app-turn--streaming/);
  assert.match(html, /Make it/);
  assert.match(html, /Working on it/);
  assert.match(html, /Steps/);
  assert.match(html, /Read a file/);
  assert.match(html, /Changed notes\.txt/);
  assert.match(html, /Ran a command/);
  assert.doesNotMatch(html, /fs_write|shell_run/);
});

test("run.started stores routing details and fallback events update the destination", () => {
  let turns = applyRunEvent([], event("run.started", {
    run_id: "run-1",
    route: "deep",
    seat: "architect",
    provider: "local",
    model: "model-name",
    reason: "A broad design request",
    private: false,
  }));
  turns = applyRunEvent(turns, event("run.model_fallback", {
    from: "first-model",
    to: "backup-model",
    reason: "The first model was unavailable",
  }, { id: 2 }));
  turns = applyRunEvent(turns, event("run.model_fallback", {}, { id: 3 }));
  assert.deepEqual(turns[0].routed, {
    route: "deep",
    seat: "architect",
    provider: "local",
    model: "model-name",
    reason: "A broad design request",
    private: false,
    fellBackTo: "backup-model",
  });
});

test("the routed badge says Private, this computer", () => {
  const html = panel({
    turns: [turn({ status: "done", text: "Finished", routed: { private: true } })],
  });
  assert.match(html, /<svg[^>]*>.*<\/svg> Private, this computer/);
});

test("the routed badge names the model and seat and reports a fallback", () => {
  const normal = panel({
    turns: [turn({
      status: "done",
      text: "Finished",
      routed: { model: "Gemma 4", seat: "Builder" },
    })],
  });
  assert.match(normal, /Answered by Gemma 4 \(Builder\)/);
  assert.doesNotMatch(normal, /took over/);
  const html = panel({
    turns: [turn({
      status: "streaming",
      text: "Working",
      routed: { model: "Gemma 4", seat: "Builder", fellBackTo: "Backup model" },
    })],
  });
  assert.match(html, /Answered by Gemma 4 \(Builder\), then Backup model took over/);
});

test("the routed badge omits missing friendly details and escapes hostile model names", () => {
  const partial = panel({
    turns: [turn({ status: "done", text: "Done", routed: { model: "A model" } })],
  });
  assert.match(partial, /Answered by A model/);
  assert.doesNotMatch(partial, /Answered by A model \(/);
  const hostile = panel({
    turns: [turn({
      status: "done",
      text: "Done",
      routed: { model: '<img src=x onerror="bad">', seat: "<script>bad</script>" },
    })],
  });
  assert.doesNotMatch(hostile, /<img src=x|<script>/);
  assert.match(hostile, /&lt;img src=x onerror=&quot;bad&quot;&gt;/);
  assert.match(hostile, /&lt;script&gt;bad&lt;\/script&gt;/);

  const simple = panel({
    experienceLevel: "never_coded",
    turns: [turn({
      status: "done",
      text: "Finished",
      routed: { model: "Gemma 4", seat: "Builder" },
    })],
  });
  assert.match(simple, /Answered by Gemma 4/);
  assert.doesNotMatch(simple, /\(Builder\)/);
});

test("turns without routing data keep their existing reply and show no routed badge", () => {
  const html = panel({ turns: [turn({ status: "done", text: "Done & dusted" })] });
  assert.match(html, /Done &amp; dusted/);
  assert.doesNotMatch(html, /fa-app-turn-routed|Private, this computer|Answered by/);
});

test("a finished turn is marked done and says Done", () => {
  const html = panel({ turns: [turn({ status: "done", text: "Done & dusted" })] });
  assert.match(html, /fa-app-turn--done/);
  assert.match(html, /Done &amp; dusted/);
  assert.match(html, /Done/);
});

test("a stopped turn says Stopped", () => {
  const html = panel({ turns: [turn({ status: "cancelled", text: "Halfway" })] });
  assert.match(html, /Stopped/);
  assert.doesNotMatch(html, /Faraday is working/);
});

test("a failed turn shows the failure in plain words", () => {
  const html = panel({ turns: [turn({ status: "failed", reason: "The GPU was too hot" })] });
  assert.match(html, /The GPU was too hot/);
  assert.doesNotMatch(html, /Faraday is working/);
});

test("a pending approval offers Allow and Not now with data attributes", () => {
  const turns = [
    turn({
      approvals: [{ id: "ap-1", run_id: "run-1", tool: "fs_write", target: "notes.txt", status: "pending" }],
    }),
  ];
  const html = panel({ turns });
  assert.match(html, /Faraday wants to change notes\.txt/);
  assert.match(html, /data-approval-id="ap-1"/);
  assert.match(html, /data-action="build-approve" data-approved="true" data-approval-id="ap-1" data-run-id="run-1">Allow/);
  assert.match(html, /data-action="build-approve" data-approved="false" data-approval-id="ap-1" data-run-id="run-1">Not now/);
});

test("a shell approval names the command in plain words", () => {
  const html = panel({
    turns: [
      turn({
        approvals: [{ id: "ap-2", run_id: "run-1", tool: "shell_run", target: "npm install", status: "pending" }],
      }),
    ],
  });
  assert.match(html, /Faraday wants to run a command/);
  assert.match(html, /npm install/);
  assert.doesNotMatch(html, /shell_run/);
});

test("busy state disables Send, disables the text area and shows Stop", () => {
  const html = panel({ busy: true, draft: "Sending" });
  assert.match(html, /<textarea[^>]* disabled>Sending<\/textarea>/);
  assert.match(html, /<button type="submit" class="[^"]*fa-app-primary[^"]*" data-action="build-send" disabled>Send<\/button>/);
  assert.match(html, /data-action="build-stop">Stop<\/button>/);
});

test("markup in prompts, answers, paths and names is escaped", () => {
  const unsafe = {
    name: '<img src=x onerror=alert(1)> & "P"',
    prompt: '<script>alert(1)</script> " &',
    text: '<b>answer</b> " &',
    path: '<img src=x>&.txt',
  };
  const emptyHtml = renderBuildPanel({
    project: { name: unsafe.name, path: "/work/p" },
    turns: [],
    draft: '<input value="x">',
  });
  assert.ok(!emptyHtml.includes("<img src=x"));
  assert.ok(!emptyHtml.includes("<input value="));
  assert.match(emptyHtml, /What should we build in &lt;img src=x onerror=alert\(1\)&gt; &amp; &quot;P&quot;\?/);

  const html = renderBuildPanel({
    project: { name: unsafe.name, path: "/work/p" },
    turns: [
      turn({
        prompt: unsafe.prompt,
        status: "streaming",
        text: unsafe.text,
        steps: [{ tool: "fs_write", target: unsafe.path, ok: true }],
        files: [unsafe.path],
        approvals: [{ id: 'a&1', run_id: 'r&1', tool: "fs_write", target: unsafe.path, status: "pending" }],
      }),
    ],
    draft: '<input value="x">',
    busy: false,
    error: "",
    approvals: [],
  });
  assert.ok(!html.includes("<script>"));
  assert.ok(!html.includes("<img src=x"));
  assert.ok(!html.includes("<input value="));
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt; &quot; &amp;/);
  assert.match(html, /&lt;b&gt;answer&lt;\/b&gt; &quot; &amp;/);
  assert.match(html, /&lt;img src=x&gt;&amp;\.txt/);
  assert.match(html, /data-approval-id="a&amp;1"/);
  assert.match(html, /data-run-id="r&amp;1"/);
});

test("the Changes panel lists changed files newest first and deduplicates them", () => {
  const html = renderShell({
    route: { tab: "build", project: project.path },
    projects: [project],
    sideTab: "changes",
    drawerOpen: true,
    turns: [
      turn({ id: "run-1", files: ["old.txt", "shared.txt"] }),
      turn({ id: "run-2", files: ["shared.txt", "new.txt"] }),
    ],
  });
  assert.deepEqual(html.match(/data-action="inspect-diff" data-file="[^"]+"/g), [
    'data-action="inspect-diff" data-file="new.txt"',
    'data-action="inspect-diff" data-file="shared.txt"',
    'data-action="inspect-diff" data-file="old.txt"',
  ]);
  assert.doesNotMatch(html, /Files Faraday creates or updates will show up here\./);
});

test("the Changes panel says what will appear when nothing changed yet", () => {
  const html = renderShell({
    route: { tab: "build", project: project.path },
    projects: [project],
    sideTab: "changes",
    drawerOpen: true,
  });
  assert.match(html, /Files Faraday creates or updates will show up here\./);
  assert.match(html, /What should we build in Bakery site\?/);
});

import { shellProps } from "../app-shell.js";

test("shellProps hands the selected project's turns and the busy flag to the render", () => {
  const state = {
    route: { tab: "build", project: "/work/bakery" },
    projects: [project],
    turnsByProject: {
      "/work/bakery": [turn({ prompt: "Make the header blue", status: "running", text: "On it" })],
      "/work/other": [turn({ prompt: "Something else" })],
    },
    chatBusy: true,
    errors: { chat: "" },
  };
  const props = shellProps(state);
  assert.equal(props.turns.length, 1);
  assert.equal(props.busy, true);
  const html = renderShell(props);
  assert.match(html, /Make the header blue/);
  assert.doesNotMatch(html, /Something else/);
  assert.match(html, /disabled/, "Send is disabled while a run is active");
});

test("shellProps with no project or no turns renders the landing hero, not an error", () => {
  const html = renderShell(shellProps({ route: {}, projects: [], turnsByProject: {}, errors: {} }));
  assert.match(html, /What would you like to build today\?/);
  assert.match(html, /data-action="build-send"/);
  const quiet = shellProps({ route: { project: "/x" }, turnsByProject: {}, errors: {} });
  assert.deepEqual(quiet.turns, []);
  assert.equal(quiet.busy, false);
});

test("shellProps carries the chat error into the render", () => {
  assert.equal(shellProps({ route: {}, errors: { chat: "The run failed." } }).error, "The run failed.");
});



function runRow(overrides = {}) {
  return {
    id: "run-1",
    workspace: "/work/bakery",
    status: "running",
    prompt: "Build it",
    created_at: "2026-11-28T10:00:00Z",
    updated_at: "2026-11-28T10:00:10Z",
    ...overrides,
  };
}

test("friendlyRunError turns server wording into something a person can act on", () => {
  assert.match(friendlyRunError("a run already owns this workspace"), /still working on this project/i);
  assert.match(friendlyRunError("a run already owns this workspace"), /Stop/);
  assert.match(friendlyRunError("the daily GPU allowance is spent"), /time/i);
  assert.match(friendlyRunError("the model is too hot to start"), /hot|cool/i);
  assert.equal(friendlyRunError("something unexpected"), "Something went wrong: something unexpected");
  assert.match(friendlyRunError(""), /Something went wrong/);
  assert.match(friendlyRunError(new Error("a run already owns this workspace")), /still working/i);
});

test("pickActiveRun selects the newest active run for the same project", () => {
  const runs = [
    runRow({ id: "older", status: "running", updated_at: "2026-11-28T10:00:00Z" }),
    runRow({ id: "newer", status: "awaiting_approval", updated_at: "2026-11-28T11:00:00Z" }),
    runRow({ id: "other", workspace: "/work/other", status: "running", updated_at: "2026-11-28T12:00:00Z" }),
  ];
  assert.equal(pickActiveRun(runs, "/work/bakery")?.id, "newer");
});

test("pickActiveRun ignores malformed rows and non-matching projects", () => {
  const runs = [null, 7, {}, { id: "x", workspace: "/work/other", status: "running" }, runRow({ id: "ok" })];
  assert.equal(pickActiveRun(runs, "/work/bakery")?.id, "ok");
  assert.equal(pickActiveRun(runs, "/work/missing"), null);
});

test("pickActiveRun falls back to the newest finished run when none are active", () => {
  const runs = [
    runRow({ id: "old-done", status: "succeeded", updated_at: "2026-11-28T09:00:00Z" }),
    runRow({ id: "new-failed", status: "failed", updated_at: "2026-11-28T11:00:00Z", reason: "boom" }),
    runRow({ id: "active-other", workspace: "/work/other", status: "running", updated_at: "2026-11-28T12:00:00Z" }),
  ];
  const picked = pickActiveRun(runs, "/work/bakery");
  assert.equal(picked?.id, "new-failed");
  assert.equal(picked?.status, "failed");
});

test("turnFromRun replays events into one turn", () => {
  const turn = turnFromRun({
    run: { id: "run-9", prompt: "Build it", status: "succeeded", session_id: "sess-1" },
    events: [
      { id: 1, kind: "run.started", run_id: "run-9", data: { prompt: "Build it", session_id: "sess-1" } },
      { id: 2, kind: "run.delta", run_id: "run-9", data: { text: "Hello " } },
      { id: 3, kind: "run.delta", run_id: "run-9", data: { text: "world" } },
      { id: 4, kind: "run.tool", run_id: "run-9", data: { tool: "fs_write", target: "a.txt", arguments: { path: "a.txt" }, result: { ok: true } } },
      { id: 5, kind: "run.done", run_id: "run-9", data: { status: "succeeded", text: "Hello world" } },
    ],
  });
  assert.equal(turn.id, "run-9");
  assert.equal(turn.status, "done");
  assert.equal(turn.text, "Hello world");
  assert.equal(turn.sessionId, "sess-1");
  assert.deepEqual(turn.files, ["a.txt"]);
  assert.equal(turn.steps.length, 1);
});

test("turnFromRun replays an awaiting-approval run with its card pending", () => {
  const turn = turnFromRun({
    run: { id: "run-a", prompt: "Change it", status: "awaiting_approval" },
    events: [
      { id: 1, kind: "run.started", run_id: "run-a", data: { prompt: "Change it" } },
      { id: 2, kind: "run.approval", run_id: "run-a", data: { approval_id: "ap-1", tool: "fs_write", target: "notes.txt", status: "pending" } },
    ],
  });
  assert.equal(turn.status, "awaiting_approval");
  assert.equal(turn.approvals.length, 1);
  assert.equal(turn.approvals[0].status, "pending");
  assert.equal(turn.approvals[0].id, "ap-1");
});

test("turnFromRun and reattachment preserve routing events across reloads", () => {
  const loaded = turnFromRun({
    run: { id: "run-route", prompt: "Build it", status: "succeeded" },
    events: [
      { kind: "run.started", run_id: "run-route", data: { route: "fast", seat: "Dispatcher", model: "Fast model", private: false } },
      { kind: "run.model_fallback", run_id: "run-route", data: { to: "Backup model" } },
    ],
  });
  assert.equal(loaded.routed.model, "Fast model");
  assert.equal(loaded.routed.fellBackTo, "Backup model");
  assert.equal(mergeReattachedTurn([], loaded)[0].routed.fellBackTo, "Backup model");
  const replaced = mergeReattachedTurn([{ ...loaded, routed: { model: "Earlier model" } }], loaded);
  assert.equal(replaced[0].routed.model, "Fast model");
  const partialReload = turnFromRun({
    run: { id: "run-route", prompt: "Build it", status: "succeeded" },
    events: [{ kind: "run.started", run_id: "run-route", data: {} }],
  });
  assert.equal(mergeReattachedTurn([loaded], partialReload)[0].routed.model, "Fast model");
});

test("turnFromRun replays a failed run with its plain-words reason", () => {
  const turn = turnFromRun({
    run: { id: "run-f", prompt: "Do it", status: "failed", reason: "The GPU was too hot" },
    events: [
      { id: 1, kind: "run.started", run_id: "run-f", data: { prompt: "Do it" } },
      { id: 2, kind: "run.failed", run_id: "run-f", data: { status: "failed", reason: "The GPU was too hot" } },
    ],
  });
  assert.equal(turn.status, "failed");
  assert.equal(turn.reason, "The GPU was too hot");
});

test("the main column grid gives topbar, error, needs strip, trust and body dedicated rows", async () => {
  const { readCss } = await import("./_css.mjs");
  const css = readCss("app.css");
  const mainMatch = css.match(/\.fa-main-col\s*\{[^}]*\}/);
  assert.ok(mainMatch, "expected .fa-main-col rule");
  assert.match(mainMatch[0], /grid-template-rows:\s*auto auto auto auto minmax\(0,\s*1fr\)/, "five children need five rows");
  for (const [selector, row] of [
    ["\\.fa-app-topbar", 1],
    ["\\.fa-app-error", 2],
    ["\\.fa-app-needs--strip", 3],
    ["#fa-app-trust", 4],
    ["\\.fa-app-body", 5],
  ]) {
    const block = css.match(new RegExp(`${selector}\\s*\\{[^}]*\\}`));
    assert.match(block ? block[0] : "", new RegExp(`grid-row:\\s*${row}\\b`), `${selector} is placed in row ${row}`);
  }
});

test("mergeReattachedTurn keeps the conversation a person already had", () => {
  const a = { id: "run-a", runId: "run-a", prompt: "first", text: "done" };
  const b = { id: "run-b", runId: "run-b", prompt: "second", text: "" };
  assert.deepEqual(mergeReattachedTurn([], b), [b]);
  assert.deepEqual(mergeReattachedTurn(undefined, b), [b]);
  assert.deepEqual(mergeReattachedTurn("nope", b), [b]);
  const b2 = { ...b, text: "now with text" };
  assert.deepEqual(mergeReattachedTurn([a, b], b2), [a, b2], "only the matching turn is replaced");
  assert.deepEqual(mergeReattachedTurn([a], b), [a, b], "a new turn is appended last");
  const byRun = { id: "other", runId: "run-a", prompt: "first", text: "replayed" };
  assert.deepEqual(mergeReattachedTurn([a, b], byRun), [byRun, b], "a matching runId replaces too");
});

test("mergeReattachedTurn never mutates its inputs", () => {
  const a = { id: "run-a", runId: "run-a", text: "x" };
  const turns = [a];
  const frozen = JSON.stringify(turns);
  const out = mergeReattachedTurn(turns, { id: "run-a", runId: "run-a", text: "y" });
  assert.equal(JSON.stringify(turns), frozen);
  assert.notEqual(out, turns);
  assert.equal(a.text, "x");
});

// --- the GPU, network and delegate approvals were all labelled "run a command" (review, 2026-11-28)
test("a GPU time approval asks, in plain words, whether to add computer time", () => {
  const html = panel({
    turns: [turn({ approvals: [{ id: "ap-g", run_id: "run-1", kind: "gpu", target: "gpu", status: "pending" }] })],
  });
  assert.match(html, /computer time/i);
  assert.match(html, /Add time/);
  assert.doesNotMatch(html, /run a command/);
  assert.match(html, /Not now/);
});

test("a network approval says Faraday wants to use the internet, not run a command", () => {
  const html = panel({
    turns: [turn({ approvals: [{ id: "ap-n", run_id: "run-1", kind: "network", target: "https://example.com/x", status: "pending" }] })],
  });
  assert.match(html, /internet/i);
  assert.match(html, /example\.com/);
  assert.doesNotMatch(html, /run a command/);
});

test("a delegation approval says another AI helper will receive the request", () => {
  const html = panel({
    turns: [turn({ approvals: [{ id: "ap-d", run_id: "run-1", kind: "delegate", target: "build:copilot", status: "pending" }] })],
  });
  assert.match(html, /another AI helper/i);
  assert.doesNotMatch(html, /run a command/);
});

test("a decided GPU approval shows the outcome, not the buttons", () => {
  const html = panel({
    turns: [turn({ approvals: [{ id: "ap-g", run_id: "run-1", kind: "gpu", target: "gpu", status: "approved" }] })],
  });
  assert.match(html, /Allowed/);
  assert.doesNotMatch(html, /Add time/);
});

test("a failed turn with an extend offer shows an Add time button", () => {
  const html = panel({
    turns: [turn({ status: "failed", reason: "no time", extend: { minutes: 30 } })],
  });
  assert.match(html, /data-action="build-extend"/);
  assert.match(html, /data-run-id="run-1"/);
  assert.match(html, /Add 30 minutes and try again/);
});

test("the Add time button needs a failed turn and an offer, and escapes its values", () => {
  assert.doesNotMatch(panel({ turns: [turn({ status: "failed" })] }), /build-extend/);
  assert.doesNotMatch(panel({ turns: [turn({ status: "done", extend: { minutes: 30 } })] }), /build-extend/);
  const hostile = panel({
    turns: [turn({ id: 'x"><b>', status: "failed", extend: { minutes: '30"><script>' } })],
  });
  assert.doesNotMatch(hostile, /<script>|<b>/);
  assert.doesNotMatch(panel({ turns: [turn({ status: "failed", extend: { minutes: 0 } })] }), /build-extend/);
});

test("a missing sandbox is explained in plain words without CLI jargon", () => {
  const text = "Faraday keeps commands in a sandbox, and bubblewrap is not usable here. Install it and try again.";
  const friendly = friendlyRunError(new Error(text));
  assert.equal(friendly, "The private safety container needs setup on this computer. Try switching or running setup.");
  assert.doesNotMatch(friendly, /bubblewrap/i);
});

test("plain-English copy updates for Undo this turn and screen approval labels", () => {
  const html = panel({
    turns: [
      turn({
        status: "done",
        text: "Updated",
        files: ["index.html"],
        approvals: [{ id: "ap-s", run_id: "run-1", kind: "screen", target: "Save button", whole_window: true, status: "pending" }],
      }),
    ],
  });
  assert.match(html, /Undo this turn \(1 file\)/);
  assert.doesNotMatch(html, /Revert this turn/);
  assert.match(html, /Full window/);
  assert.doesNotMatch(html, /Whole window shown\./);
});

test("the Add time button carries no state that a second click could reuse", () => {
  const html = panel({ turns: [turn({ status: "failed", extend: { minutes: 60 } })] });
  assert.equal((html.match(/data-action="build-extend"/g) || []).length, 1);
});


test("Allow all this turn appears only on non-network write and shell approvals", () => {
  const localWrite = panel({
    turns: [turn({ approvals: [{ id: "ap-w", run_id: "run-1", kind: "write", tool: "fs_write", target: "a.js", status: "pending" }] })],
  });
  assert.match(localWrite, /data-grant-run="true"[^>]*>Allow all this turn/);

  const netShell = panel({
    turns: [turn({ approvals: [{ id: "ap-n", run_id: "run-1", kind: "shell", tool: "shell_run", target: "curl x", network: true, status: "pending" }] })],
  });
  assert.doesNotMatch(netShell, /Allow all this turn/);

  const gpuCard = panel({
    turns: [turn({ approvals: [{ id: "ap-g", run_id: "run-1", kind: "gpu", target: "gpu", status: "pending" }] })],
  });
  assert.doesNotMatch(gpuCard, /Allow all this turn/);

  const autoTurn = panel({
    turns: [turn({ approvals: [{ id: "ap-a", run_id: "run-1", kind: "shell", target: "npm test", status: "approved", auto: true, auto_reason: "allowed for the rest of this turn" }] })],
  });
  assert.match(autoTurn, /Allowed — allowed for the rest of this turn/);
});
