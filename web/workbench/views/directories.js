/** Search in other tools' add-on directories. Nothing is asked before a press, and everything found is a stranger's: text nodes only. */

const SLOW = { timeoutMs: 280_000 }; // longer than the host waits, so its reason is shown
const array = (value) => (Array.isArray(value) ? value : []);
const say = (error) => (error instanceof Error ? error.message : String(error));
const day = (value) => String(value || "").slice(0, 10);
const DIRECTORY = { claude: "Claude's", copilot: "Copilot's", gemini: "Gemini's" };
const safeKey = (value) => String(value || "").replace(/[^a-zA-Z0-9_-]/g, "-");

function containsNode(root, target) {
  for (let node = target; node; node = node.parentNode) {
    if (node === root) return true;
  }
  return false;
}

function firstNode(root, wanted) {
  if (wanted(root)) return root;
  for (const child of root.children || []) {
    const found = firstNode(child, wanted);
    if (found) return found;
  }
  return null;
}

const findNodeById = (root, id) => (id ? firstNode(root, (n) => n.id === id) : null);
const PRESSABLE = new Set(["BUTTON", "INPUT"]);

function findCardFallback(root, cardKey) {
  const card = findNodeById(root, `directories-card-${cardKey}`);
  if (!card) return null;
  return firstNode(card, (n) => PRESSABLE.has(n.tagName) && !n.disabled) || findNodeById(root, `directories-card-title-${cardKey}`);
}

function joined(words) {
  return words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`;
}

export function whereFound(entry) {
  const names = array(entry?.in).map((id) => DIRECTORY[id]).filter(Boolean);
  return `Not checked by Faraday. In ${joined(names)} ${names.length === 1 ? "directory" : "directories"}`;
}

export class DirectoriesView {
  constructor({ document, api, confirm = (text) => globalThis.confirm(text) }) {
    Object.assign(this, {
      document,
      api,
      confirm,
      words: "",
      results: [],
      directories: [],
      hosts: [],
      open: new Map(),
      tools: null,
      busy: "",
      looking: false,
      lookFailed: false,
      pendingFocus: null,
      message: "",
      loaded: false,
      turn: 0,
    });
    this.root = this.node("section", "fa-app-directories");
    this.root.setAttribute("aria-label", "Add-ons from other tools' directories");
    this.render();
  }

  node(tag, className = "", text = "") {
    const made = this.document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    return made;
  }

  button(text, run, { primary = false, off = false, id = "", cardKey = "" } = {}) {
    const made = this.node("button", primary ? "fa-app-primary" : "fa-app-secondary", text);
    made.type = "button";
    if (id) made.id = id;
    if (cardKey) made.cardKey = cardKey;
    made.disabled = off || Boolean(this.busy);
    made.addEventListener("click", () => void run());
    return made;
  }

  captureFocus() {
    const active = this.document?.activeElement;
    if (!active || !containsNode(this.root, active)) return null;
    const isInput = active === this.input;
    return {
      id: active.id || "",
      cardKey: active.cardKey || "",
      isInput,
      start: isInput && typeof active.selectionStart === "number" ? active.selectionStart : null,
      end: isInput && typeof active.selectionEnd === "number" ? active.selectionEnd : null,
    };
  }

  restoreFocus(saved) {
    if (!saved) return;
    let target = findNodeById(this.root, saved.id);
    if (target && target.disabled) target = null;
    if (!target && saved.cardKey) target = findCardFallback(this.root, saved.cardKey);
    if (!target || target.disabled) return;
    target.focus?.();
    if (saved.isInput && saved.start !== null && saved.end !== null) {
      try {
        target.setSelectionRange?.(saved.start, saved.end);
      } catch {
        // ignore inputs that reject selection range
      }
    }
  }

  attach(mount) {
    if (!mount) return;
    if (this.root.parentNode !== mount) mount.append(this.root);
    if (!this.loaded) {
      this.loaded = true;
      void this.look("");
    }
  }

  async step(label, run) {
    if (this.busy) return;
    this.pendingFocus = this.captureFocus();
    this.busy = label;
    this.message = label;
    this.render();
    try {
      this.message = (await run()) || "";
    } catch (error) {
      this.message = say(error);
    }
    this.busy = "";
    this.render();
  }

  /** Looks in the copy on this computer. */
  async look(words) {
    if (this.busy) return;
    const nextWords = String(words || "").trim();
    if (this.looking && nextWords === this.words) return;
    this.pendingFocus = this.pendingFocus || this.captureFocus();
    const turn = ++this.turn;
    this.words = nextWords;
    this.looking = true;
    this.lookFailed = false;
    this.render();
    try {
      const said = await this.api.get("/addons/directories", this.words ? { q: this.words } : {});
      if (turn !== this.turn) return; // a later search has been typed
      this.directories = array(said.directories);
      this.hosts = array(said.hosts).map(String);
      this.results = array(said.results);
      this.lookFailed = false;
      this.message = this.words && !this.results.length ? "Nothing found." : "";
    } catch (error) {
      if (turn !== this.turn) return;
      this.lookFailed = true;
      this.message = say(error);
    } finally {
      if (turn === this.turn) {
        this.looking = false;
        this.render();
      }
    }
  }

  refresh() {
    if (this.busy) return Promise.resolve();
    const where = this.hosts.length ? joined(this.hosts) : "the directories";
    if (!this.confirm(`Faraday will ask ${where} for the lists of add-ons that Claude, Copilot and Gemini offer. It sends nothing about you or your projects.`)) return Promise.resolve();
    const turn = ++this.turn;
    this.looking = false;
    this.lookFailed = false;
    return this.step("Asking the directories…", async () => {
      const said = await this.api.post("/addons/directories/refresh", {}, SLOW);
      if (turn !== this.turn) return "";
      this.directories = array(said.directories);
      this.open.clear();
      const found = await this.api.get("/addons/directories", this.words ? { q: this.words } : {});
      if (turn !== this.turn) return "";
      this.results = array(found.results);
      return "";
    });
  }

  seeTools() {
    return this.step("Looking at your tools…", async () => {
      this.tools = array((await this.api.post("/addons/tools", {}, SLOW)).tools);
      return "";
    });
  }

  see(entry) {
    if (!this.confirm(`Faraday will fetch ${entry.repository} at version ${String(entry.commit).slice(0, 12)} and read it. Nothing in it is run.`)) return Promise.resolve();
    return this.step("Fetching it…", async () => {
      const found = await this.api.post("/addons/directories/fetch", { key: entry.key, commit: entry.commit }, SLOW);
      const chosen = { connections: new Set(array(found.connections).map((row) => row.name)), skills: new Set(array(found.skills).map((row) => row.name)) };
      this.open.set(entry.key, { found, chosen, done: null });
      return "";
    });
  }

  install(entry, opened) {
    const connections = [...opened.chosen.connections];
    const skills = [...opened.chosen.skills];
    if (!connections.length && !skills.length) {
      this.message = "Tick at least one item first.";
      this.render();
      return Promise.resolve();
    }
    const what = [...connections.map((name) => `connection ${name}`), ...skills.map((name) => `skill ${name}`)].join("\n");
    if (!this.confirm(`Add these from ${entry.publisher}, ${entry.repository}, version ${String(entry.commit).slice(0, 12)}?\n\n${what}\n\nNot checked by Faraday. They are added turned off.`)) return Promise.resolve();
    return this.step("Adding…", async () => {
      const said = await this.api.post("/addons/directories/install", { key: entry.key, commit: entry.commit, connections, skills }, SLOW);
      opened.done = array(said.results);
      return "";
    });
  }

  // -- drawing --------------------------------------------------------------------------------
  render() {
    const savedFocus = this.captureFocus() || (!this.busy && !this.looking ? this.pendingFocus : null);
    if (!this.busy && !this.looking) this.pendingFocus = null;
    const typed = this.input?.value ?? this.words;
    const parts = [this.node("h2", "", "More add-ons from other tools")];
    const form = this.node("form", "fa-app-directories-search");
    this.input = this.node("input");
    this.input.id = "directories-search";
    this.input.type = "search";
    this.input.placeholder = "Search Claude's, Copilot's and Gemini's directories";
    this.input.setAttribute("aria-label", "Search other tools' directories");
    this.input.value = typed;
    const go = this.node("button", "fa-app-secondary", "Search");
    go.id = "directories-search-btn";
    go.type = "submit";
    go.disabled = Boolean(this.busy) || (this.looking && String(this.input.value || "").trim() === this.words);
    this.input.addEventListener("input", () => {
      if (!this.busy) go.disabled = this.looking && String(this.input.value || "").trim() === this.words;
    });
    form.append(this.input, go);
    form.addEventListener("submit", (event) => {
      event.preventDefault?.();
      void this.look(this.input.value);
    });
    parts.push(form, this.ages());
    const message = this.node("p", "fa-app-directories-message", this.message);
    message.setAttribute("role", "status");
    parts.push(message);
    const list = this.node("div", "fa-app-directories-list");
    for (const entry of this.results) list.append(this.card(entry));
    parts.push(list, this.toolList());
    this.root.replaceChildren(...parts);
    this.restoreFocus(savedFocus);
  }

  ages() {
    const box = this.node("div", "fa-app-directories-ages");
    const read = this.directories.filter((row) => row.at);
    box.append(this.node("p", "", read.length
      ? `Read from this computer's copy: ${read.map((row) => `${row.name} ${row.count} (${day(row.at)})`).join(", ")}.`
      : "Nothing has been read yet. Faraday asks the directories only when you press the button."));
    for (const row of this.directories.filter((item) => item.failed)) {
      box.append(this.node("p", "fa-app-directories-bad", `${row.name} directory could not be read: ${row.failed}.${row.at ? ` Its copy is from ${day(row.at)}.` : ""}`));
    }
    box.append(this.button(read.length ? "Read them again" : "Read the directories", () => this.refresh(), { id: "directories-refresh-btn" }));
    if (this.lookFailed) box.append(this.button("Try again", () => this.look(this.words), { id: "directories-retry-btn" }));
    return box;
  }

  card(entry) {
    const key = safeKey(entry.key);
    const card = this.node("article", "fa-app-directories-card");
    card.id = `directories-card-${key}`;
    const title = this.node("h3", "", String(entry.name || ""));
    title.id = `directories-card-title-${key}`;
    title.tabIndex = -1;
    title.setAttribute("tabindex", "-1");
    card.append(title, this.node("p", "", String(entry.summary || "")));
    card.append(this.node("p", "fa-app-directories-from", `${whereFound(entry)}. By ${entry.publisher}. ${entry.repository}${entry.path ? ` (${entry.path})` : ""}${entry.license ? `. License they state: ${entry.license}` : ""}`));
    const opened = this.open.get(entry.key);
    if (opened) card.append(this.opened(entry, opened));
    else if (entry.commit) card.append(this.button("See what is in it", () => this.see(entry), { id: `directories-see-${key}`, cardKey: key }));
    else card.append(this.node("p", "fa-app-directories-from", "No fixed version, so Faraday cannot fetch it."));
    return card;
  }

  opened(entry, opened) {
    const key = safeKey(entry.key);
    const { found, chosen, done } = opened;
    const box = this.node("div", "fa-app-directories-parts");
    box.append(this.node("p", "", `Version ${entry.commit}. License: ${found.license || "not one of the open ones, so it cannot be added"}.`));
    const rows = [
      ...array(found.connections).map((row) => ["connections", row.name, row.url ? `Connection ${row.name}: ${row.url}` : `Connection ${row.name}: runs ${[row.command, ...array(row.args)].join(" ")}`, array(row.needs).length ? [`Needs ${joined(array(row.needs))}`] : []]),
      ...array(found.skills).map((row) => ["skills", row.name, `Skill ${row.name}: ${row.description}`, array(row.warnings)]),
    ];
    for (const [kind, name, text, notes] of rows) {
      const label = this.node("label", "fa-app-directories-part");
      const tick = this.node("input");
      tick.id = `directories-pick-${key}-${kind}-${safeKey(name)}`;
      tick.type = "checkbox";
      tick.checked = chosen[kind].has(name);
      tick.disabled = !found.license || Boolean(done) || Boolean(this.busy);
      tick.addEventListener("change", () => {
        if (tick.checked) chosen[kind].add(name);
        else chosen[kind].delete(name);
      });
      label.append(tick, this.node("span", "", text));
      box.append(label);
      for (const note of notes) box.append(this.node("p", "fa-app-directories-bad", String(note)));
    }
    if (!rows.length) box.append(this.node("p", "", "There is nothing in it that Faraday can add."));
    const left = array(found.left_out);
    if (left.length) {
      const details = this.node("details");
      details.append(this.node("summary", "", `${left.length} left out`));
      for (const row of left) details.append(this.node("p", "", `${row.what}: ${row.why}`));
      box.append(details);
    }
    if (done) {
      for (const row of done) {
        const said = { added: "added, turned off", already: "already there" }[row.state] || `not added: ${row.reason}`;
        box.append(this.node("p", row.state === "refused" ? "fa-app-directories-bad" : "", `${row.kind} ${row.name}: ${said}`));
      }
    } else if (rows.length && found.license) box.append(this.button("Add the ticked ones", () => this.install(entry, opened), { primary: true, id: `directories-install-${key}`, cardKey: key }));
    return box;
  }

  toolList() {
    const box = this.node("div", "fa-app-directories-tools");
    box.append(this.node("h2", "", "Already in your tools"));
    if (!this.tools) {
      box.append(this.node("p", "", "Faraday can ask each tool on this computer which plugins it has, and read its connections from its settings. It starts no connection and changes nothing."), this.button("Look", () => this.seeTools(), { id: "directories-tools-btn" }));
      return box;
    }
    for (const tool of this.tools) {
      box.append(this.node("h3", "", String(tool.name || "")));
      for (const [title, part] of [["Plugins", tool.plugins], ["Connections", tool.connections]]) {
        const items = array(part?.items).map((item) => `${item.name}${item.on === false ? " (off)" : ""}${item.ours ? " (shared by Faraday)" : ""}`);
        const text = part?.ok === false ? `could not be read: ${part.reason}` : items.length ? items.join(", ") : "none";
        box.append(this.node("p", part?.ok === false ? "fa-app-directories-bad" : "", `${title}: ${text}`));
      }
    }
    box.append(this.button("Look again", () => this.seeTools(), { id: "directories-tools-btn" }));
    return box;
  }
}
