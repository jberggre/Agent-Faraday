# Faraday

Faraday is a private command center for AI agents. It runs on your own computer, uses AI models on your own computer, and shows you every change before it lands. You can use it in the browser or in the terminal.

This is a beta. It is developed and used on Linux. It runs commands only on Linux, and only where its sandbox works. On macOS and Windows it can chat and read and change files, but it runs no commands. It has not been tested on either.

## What it does

- **Work.** Give it a project folder and a task. It reads the code, proposes changes, runs the checks, and keeps a receipt. Any run's file changes can be undone.
- **You decide.** By default it asks before it changes a file or runs a command. You can allow more, for one project or for a while. Plan, Review, Ask and Research modes can't change anything.
- **Local first.** Your main model runs in [Ollama](https://ollama.com), or in [llama-swap](https://github.com/mostlygeek/llama-swap) with Ollama as the fallback. Online models are optional and need your own key. Before anything goes to one, Faraday looks for secrets and private content and stops it.
- **Sandbox.** The commands it runs see the project and your installed programs, not your home folder, passwords or keys. No sandbox, no commands.
- **Privacy checks.** On from the start: files and text that match your private keywords and private folders stay on this computer.
- **Remember and remind.** Say "remember that...", "remind me..." or "every Monday..." in a chat. Faraday asks first. Reminders show in Faraday while it is running.
- **Long jobs.** Missions, loops and scheduled jobs have limits on time and steps, and one STOP switch ends them all.
- **Suggestions.** It looks around a few times a day and suggests ways to help. It never acts on them by itself. Looking through your documents is off until you turn it on, and only local models read them. See [docs/proactive-help.md](docs/proactive-help.md).
- **Attachments.** Add files to a chat: text, PDF, Word (.docx, .odt), PNG or JPEG. Only models on your computer read them.
- **Web pages.** It can read a public page or PDF. It asks before using the network, unless you have given full access. Addresses on your computer and local network are blocked. It can read a long page in parts and find a word in it.
- **Project rules.** If a project has an `AGENTS.md` (or `CLAUDE.md`) in its top folder, Faraday asks before following it, and asks again when it changes. It cannot give Faraday more permission. It asks the same way about `.faraday/rules.md`, and asks before writing any of these files.
- **Websites** (off until you turn it on in Connect, under Websites and pictures). Faraday gets its own empty browser. It never uses your browser or its sign-ins, never types passwords or payment details, and asks before it submits a form or presses a button that sends, buys or deletes. Pages of sites you sign in to are shown only to models on your computer.
- **Pictures** (off until you turn it on in the same place). Faraday makes pictures with ComfyUI on your computer, which you install and run yourself. Ask for one in a chat, then make another or change it. It needs ComfyUI with a checkpoint model, or your own workflow exported in API format and chosen on the Pictures card, where you approve any added nodes. Private chats use only the nodes that come with ComfyUI.
- **Waiting for renders.** If ComfyUI is running, Faraday waits for a render to finish before it calls a model on your computer.
- **Plugins** (MCP servers). What a plugin returns stays with the models on your computer unless you mark its results as public.
- **Bigger jobs.** When your model can't finish a job, Faraday can offer to hand it to Claude Code or the Antigravity CLI, if you have installed one, signed in and passed its check. It asks every time, and it is refused for chats that have seen your own files. The helper works on a copy in a sandbox. Other coding tools are not run. Not tested with the real programs yet.

## What you need

- Linux, to run commands. See above for macOS and Windows.
- [Node.js](https://nodejs.org) 22.18 or newer.
- [Ollama](https://ollama.com/download) and a model. Setup offers two:

| Model | Download | For |
| --- | --- | --- |
| `gemma4:12b` | about 8 GB | a graphics card with 12 GB of memory or more. Faraday is tested with this one the most. |
| `qwen3.5:4b` | about 4 GB | less memory, or no graphics card. Not tested with Faraday yet. |

- bubblewrap for the sandbox: `sudo apt install bubblewrap`. Without it, Faraday runs no commands, reads no PDFs, and starts no plugins or helpers.
- To read PDFs: `sudo apt install poppler-utils`.

## Start

```bash
git clone https://github.com/jberggre/Faraday.git
cd Faraday
npm install
node bin/faraday.mjs app
```

This builds the page the first time, starts Faraday on `http://127.0.0.1:3210` and opens your browser. Setup then helps you choose a model.

**Starting with the computer.** The first start on Linux also asks whether Faraday should start by itself when you log in, so it can look around and run your jobs without you starting it. Add it later with `node bin/faraday.mjs autostart add`, or turn it off with `node bin/faraday.mjs autostart remove`. It is a service for your own account and needs no administrator password. If Faraday already has a service on this computer, nothing is added. If you move Faraday's folder, add it again.

**Notices.** When Faraday needs your approval or an answer, has a suggestion or a draft, or finishes a long or scheduled job, it shows a desktop notice (Linux, with `notify-send` installed). A notice never holds anything from your chats or files. Turn notices off under Settings, Agent, Notifications.

**Damaged settings.** If `faraday.json`, `models.json` or `agents.json` in the `config` folder cannot be read, Faraday keeps it as `<name>.damaged-<date>` and does not write over it. After a damaged `faraday.json`, a warning shows in the app and every project is treated as private until you save your privacy settings.

**Safety copy.** Once a day Faraday copies your chats and settings into `backups/daily` in its data folder and keeps the last five days. Only your account can open the copies, Faraday's own tools cannot read them, and sign-in keys are not copied. A private chat you delete is taken out of them too, with its lines in the activity log. Things you asked Faraday to remember stay until you delete them on the Library page. They are on the same disk as the originals, so they do not replace a backup somewhere else. To go back to one: stop Faraday, copy that day's `faraday.db` (and, if you want them, the files in `config`) over the ones in the data folder, delete `faraday.db-wal` and `faraday.db-shm` if they are there, and start Faraday. Turn it off under Settings, Agent, Daily safety copy.

**Where it works.** A new install starts in `~/Faraday`, which Faraday creates, with a small sample project in it. If that folder already holds files, they are left as they are. If it is Faraday's own program folder (you downloaded it into your home folder), it uses `~/Faraday-work`. Set `FARADAY_WORK_DIR` before the first start to choose another folder, and use **Add workspace** at any time.

**Letting a browser in.** The first start on Linux asks whether to add **Open Faraday** to your apps menu. It starts Faraday if needed and opens it. Add it later with `node bin/faraday.mjs menu add`, or remove it with `node bin/faraday.mjs menu remove`. If you move Faraday's folder, add it again.

The page holds no key, so each browser is let in once. The start command and the menu entry do that for the browser they open. For another browser, or if you see "This browser isn't let in yet", run `node bin/faraday.mjs open`. It prints a link that works once, within ten minutes. After that your bookmark works.

Without a model you can look around with the Demo model. It gives canned answers, and Faraday only uses it when you ask for it.

**Ubuntu 24.04 and later** can block bubblewrap. Setup tells you when that happens. The fix asks for your password and can be undone:

```bash
bash scripts/fix-sandbox.sh
bash scripts/fix-sandbox.sh --undo
```

## In the terminal

```bash
node bin/faraday.mjs                 # the console
node bin/faraday.mjs work run "Fix the failing test" --workspace fixtures/calc-demo
node bin/faraday.mjs doctor          # what works on this computer, and what to fix
node bin/faraday.mjs status          # is it running?
node bin/faraday.mjs stop
node bin/faraday.mjs --help          # everything else
npm run model-check -- --model NAME  # score a local model on 24 made-up jobs (docs/model-check.md)
```

`npm link` makes it available as `faraday`.

## Your data

Everything is in `~/.local/share/faraday/v2`. Set `FARADAY_HOME` for another folder. Delete the folder to start over. Faraday only listens on your own computer.

## Know before you use it

- A command or plugin that you allow to use the network reaches public websites over HTTPS only. It can't reach your local network, printer or other services on your computer, and ssh and plain HTTP don't work. Programs that ignore proxy settings get no network. A plugin can be allowed single addresses, such as `127.0.0.1:11434`.
- A command allowed to use "services" can reach the printer: it can print files it can see and cancel print jobs.
- The page checker loads pages from this computer only. It can still reach other services running on this computer.
- Faraday leaves files that are not UTF-8 text unchanged.
- The website browser does not catch everything: a link or a search can change something on a site without asking, and typed text can reach a site before you approve a form. It has had little use on real websites.
- With Auto or Full access, and in scheduled jobs, pictures are made without asking. ComfyUI has no password, so anything that can reach it can see prompts and pictures.
- A render that starts after a model is already loaded can still run out of graphics memory.
- A redirect to another public website is followed without asking again.
- Attachments, plugins, web reading and hand-offs are tested with stand-ins, not yet with a real model or helper.

## Not finished

- No installer or automatic updates. To update: stop Faraday, `git pull`, `npm install`, `npm run build:web`, and start it again.
- Mail and calendar accounts are not connected, and it can't send mail.
- Voice is not built.

## The old version

Versions 0.1 and 0.2 were a different program, written in Python. It is kept in the [`python-version`](https://github.com/jberggre/Faraday/tree/python-version) branch and is no longer worked on. This version doesn't use its settings or data.

## Developing

See [CONTRIBUTING.md](CONTRIBUTING.md) and [ARCHITECTURE.md](ARCHITECTURE.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). The fonts Inter and JetBrains Mono have their own license, the SIL Open Font License, in `apps/web/public/fonts`.
