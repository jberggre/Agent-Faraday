/** The services and accounts Faraday is connected to, in the App. Built with text nodes only. */

const STATE = { true: "On", false: "Off" };

/** Owner words into what the connector routes take. */
export function connectorBody({ name, summary = "", command = "", args = "", needs = "", url = "" }) {
  const lines = (text) => String(text).split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  const body = { name: String(name).trim(), summary: String(summary).trim(), needs: lines(needs) };
  if (String(url).trim()) body.url = String(url).trim();
  else Object.assign(body, { command: String(command).trim(), args: lines(args) });
  return body;
}

export class ServicesView {
  constructor({ document, api, confirm = (text) => globalThis.confirm(text) }) {
    this.document = document;
    this.api = api;
    this.confirm = confirm;
    this.root = this.node("div", "fa-app-services");
    this.said = this.node("p", "fa-app-dash-empty");
    this.said.setAttribute?.("role", "status");
    this.list = this.node("div");
    this.form = null;
    this.loadedAt = -Infinity;
  }

  node(tag, className = "", text = "") {
    const made = this.document.createElement(tag);
    if (className) made.className = className;
    if (text) made.textContent = text;
    return made;
  }

  button(text, act) {
    const made = this.node("button", "fa-app-secondary", text);
    made.type = "button";
    made.addEventListener("click", async () => {
      made.disabled = true;
      try {
        await act();
      } catch (error) {
        this.say(error?.message || "That did not work.");
      } finally {
        made.disabled = false;
      }
    });
    return made;
  }

  say(text) {
    this.said.textContent = text;
  }

  /** The page is redrawn often; this keeps its own node, so nothing typed is lost. */
  attach(mount) {
    if (!mount) return;
    if (!this.root.parentNode || this.root.parentNode !== mount) mount.append(this.root);
    if (!this.form) this.build();
    if (Date.now() - this.loadedAt > 15_000) void this.load();
  }

  build() {
    this.form = this.addForm();
    this.root.append(this.said, this.list, this.form);
  }

  async load() {
    this.loadedAt = Date.now();
    const [services, accounts] = await Promise.all([
      this.api.get("/connectors").catch((error) => ({ error: error?.message || "could not be read" })),
      this.api.get("/accounts/list").catch((error) => ({ error: error?.message || "could not be read" })),
    ]);
    this.list.replaceChildren(this.services(services), this.accounts(accounts));
  }

  card(title) {
    const card = this.node("article", "fa-app-dash-card");
    card.append(this.node("h3", "", title));
    return card;
  }

  services(payload) {
    const card = this.card("Services");
    card.append(this.node("p", "", "A service runs a program on this computer, outside the sandbox, or contacts its address. Every use still asks you."));
    if (payload.error) card.append(this.node("p", "", `Services could not be read: ${payload.error}`));
    if (payload.owner_file_error) card.append(this.node("p", "", payload.owner_file_error));
    for (const row of (payload.rows || []).filter((item) => item.kind === "mcp")) card.append(this.service(row));
    return card;
  }

  service(row) {
    const box = this.node("section", "fa-app-service");
    box.append(this.node("strong", "", String(row.name || row.id)), this.node("small", "", ` ${row.enabled ? STATE.true : STATE.false}`));
    if (row.summary) box.append(this.node("p", "", String(row.summary)));
    const where = row.mcp?.url || [].concat(row.mcp?.command || [], row.mcp?.args || []).join(" ");
    box.append(this.node("code", "", String(where)));
    for (const name of row.missing_env || []) box.append(this.secret(name));
    const actions = this.node("div", "fa-app-approval-actions");
    const id = row.id;
    if (row.enabled) {
      actions.append(this.button("Turn off", async () => this.after(await this.api.post("/connectors/disable", { id }), "Off.")));
    } else {
      const on = this.button("Turn on", async () => {
        if (!this.confirm(`Turn on ${row.name || id}? This starts: ${where}${/^(npx|uvx|pipx|bunx)\b/.test(where) ? "\nIt downloads that program from the internet the first time." : ""}`)) return;
        this.say("Starting it to see what it can do.");
        if (!row.installed) await this.api.post("/connectors/install", { id });
        const reply = await this.api.post("/connectors/enable", { id }, { timeoutMs: 60_000 });
        this.after(reply, `On. It offers ${(reply?.tools || []).length === 1 ? "1 tool" : `${(reply?.tools || []).length} tools`}.`);
      });
      on.disabled = (row.missing_env || []).length > 0;
      actions.append(on);
    }
    if (row.owner) {
      actions.append(this.button("Remove", async () => {
        if (this.confirm(`Remove ${row.name || id}?`)) this.after(await this.api.post("/connectors/remove", { id }), "Removed.");
      }));
    }
    box.append(actions);
    return box;
  }

  /** A key goes straight to the secrets file. It is never shown again and never kept in the page. */
  secret(name) {
    const row = this.node("label", "fa-app-service-field");
    const input = this.node("input");
    input.type = "password";
    input.autocomplete = "off";
    row.append(this.node("span", "", `${name} (needed)`), input, this.button("Save key", async () => {
      const value = input.value;
      input.value = "";
      if (!value.trim()) return;
      this.after(await this.api.post("/workbench/connectors/secret", { env: name, env_name: name, value }), "Saved.");
    }));
    return row;
  }

  accounts(payload) {
    const card = this.card("Accounts, read-only");
    if (payload.error) card.append(this.node("p", "", `Accounts could not be read: ${payload.error}`));
    for (const row of payload.accounts || []) {
      card.append(this.node("p", "", `${row.label} (${row.provider}): ${(row.reads || []).join(", ")}`));
    }
    for (const problem of payload.problems || []) card.append(this.node("p", "", `Could not be read: ${problem}`));
    if (!payload.error && !(payload.accounts || []).length) card.append(this.node("p", "fa-app-dash-empty", "No account is connected."));
    card.append(this.node("p", "", "Connect one in a terminal, where your password is typed and never shown:"));
    for (const line of [
      "faraday accounts add google --label Home --client FILE",
      "faraday accounts add microsoft --label Work --client-id ID",
      "faraday accounts add imap --label Mail --preset fastmail --user you@example.com",
      "faraday accounts add ics --label Calendar --url",
    ]) card.append(this.node("code", "fa-app-service-line", line));
    return card;
  }

  addForm() {
    const form = this.node("form", "fa-app-dash-card");
    form.append(this.node("h3", "", "Add your own service"));
    const inputs = {};
    for (const [key, label, long] of [
      ["name", "Name"], ["summary", "What it is for"], ["command", "Program to run"], ["args", "Arguments, one per line", true],
      ["url", "Or an https address"], ["needs", "Names of keys it needs, one per line (not the keys)", true],
    ]) {
      const row = this.node("label", "fa-app-service-field");
      inputs[key] = this.node(long ? "textarea" : "input");
      row.append(this.node("span", "", label), inputs[key]);
      form.append(row);
    }
    const save = this.node("button", "fa-app-primary", "Add");
    save.type = "submit";
    form.append(save);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      save.disabled = true;
      try {
        const values = Object.fromEntries(Object.entries(inputs).map(([key, input]) => [key, input.value]));
        this.after(await this.api.post("/connectors/add", connectorBody(values)), "Added. It is off until you turn it on.");
        for (const input of Object.values(inputs)) input.value = "";
      } catch (error) {
        this.say(error?.message || "It could not be added.");
      } finally {
        save.disabled = false;
      }
    });
    return form;
  }

  after(reply, text) {
    this.say(reply?.ok === false ? reply.reason || "That did not work." : text);
    void this.load();
  }
}
