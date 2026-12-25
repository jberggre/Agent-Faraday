# Changelog

## Unreleased

- Security: private and "This computer only" text can no longer reach online models, a password is refused before it is kept, and an approval for a command lasts only for that chat.
Security: private chats and projects no longer reach online models through a remote or cloud Ollama model, a later turn, an outer project, a subagent, a Library document or a remembered fact. Passwords are refused in more wordings and in reminders. The data folder is closed to other accounts. A yes to a shell command is kept for one chat, not the project. Approval cards strip hidden text-direction characters and say when a preview is cut.

- Linking Claude Code and Antigravity: a harmless warning no longer fails the check, the waiting card says where to paste a code, and a closed sign-in window is noticed.
- Security: a paired device can no longer get past its limits with an unusual address, such as a doubled slash.
- A finished answer given near the step limit is kept, marked as not tested, instead of being lost to the request to run a check.
- File search and the file list now say when they skipped files or stopped early, so "No matches" is not read as "not there".
- A damaged settings file is kept aside instead of being replaced, and Faraday says so. After a damaged faraday.json every project stays on this computer until you save your privacy settings again.
- "Remember my password is..." is refused before the approval card, and the refused text is not written to events, approvals or the activity log. What you typed stays in the chat.
- Deleting a private chat now also removes its activity-log lines, and rewrites the database, its log, the safety copies and backups made by hand so its text is not left in them.
- A correct answer that mentions images is no longer replaced by "No new picture was made". The note is only added under a claim of a made picture, and only when picture making is on.
- Security: every tool that reads files now skips sign-in, key and token files, and a paired device can no longer pair or remove other devices.
- Security: helper sign-ins stay out of reach of tools, commands and helpers in a project that holds your home folder, and sign-in addresses are not kept in saved text.
- Setup, "What to try": a built-in list of models from known makers with sizes, licenses and one recommendation. The Hugging Face search behind it now offers only models from known makers.
- Allowances: a share left is shown only when use was counted or the service reported it. Services that are not connected are listed apart, with no bar.
- Today names the model that answers instead of counting routes, and Paired devices no longer says Tailscale is ready.
- Menus stay inside the window at every width and zoom.
- Writing a letter or a single page no longer makes the model talk about tests, and its first answer is kept.
- A full answer is no longer replaced when it merely sounds like a promise to act.
- A web search that the search site blocks now says so and what to do, instead of reporting no results. A tool called by a wrong name is answered with the closest one the chat may use. The card for typing on a website says whether Enter is pressed.
- Desktop notices for a waiting approval or question, a new suggestion or draft, and a long or scheduled job that ends.
- The first start on Linux offers to start Faraday when you log in (`faraday autostart add` or `remove`).
- A safety copy of chats and settings is kept for each of the last five days.
- In a chat you can say "remember that...", "remind me..." or "every Monday...". Faraday asks before it keeps anything, shows due reminders at the top of the page, and you can delete them on the Library and Automate pages. Memory search now matches word by word. What a chat with a local model remembers stays with local models until you share it on the Library page.
- Security: a data folder moved under a system folder such as /opt stays hidden from commands.
- A new install starts in its own folder, `~/Faraday`, with examples for everyday jobs. Someone already using Faraday keeps their workspaces.
- Setup offers Claude Code and Antigravity only, and lists of outside apps show what is on this computer.
- Claude Code and Antigravity each have one button that installs (from the maker's own installer, shown first), signs you in through the maker's own window and checks it. The check stops in seconds when a sign-in is needed, can be cancelled, and no sign-in address or code is kept.
- AMD graphics memory is read on Linux, and Intel and Apple graphics are named instead of "no graphics card".
- Security: the project idea scan, and "Use it" on a code draft, no longer run programs that a command planted in git settings. Commands cannot rewrite git settings through a link to the project or move Faraday's data folder, and merging a lane never writes through a link.
- Security: when a project folder holds Faraday's data folder (such as your home folder), Faraday's key, records and settings stay out of reach of its tools, commands and helpers.
- The Pictures card can take your own ComfyUI workflow, shows any added nodes for your yes, and makes a test picture.
- An empty folder is now listed as empty, and a repeated identical call is told what to do before the run is stopped.
- Faraday can use websites in its own browser, and make pictures with ComfyUI on this computer. Both are off until turned on in Connect, under Websites and pictures.
- Faraday waits for ComfyUI renders before calling a local model.
- `npm run model-check -- --model NAME` scores a local model on 24 made-up jobs with automatic checks (docs/model-check.md).


- A file written without a name is asked for again, then given a new name that you approve. A command that fails for want of network says how to run it with network.
- Commands run only in a working sandbox. A command or plugin with network access reaches public HTTPS addresses only. `.faraday/rules.md` is asked about before use. Files that are not UTF-8 are left unchanged.
- Privacy checks are on for new installs again. An owner whose checks an earlier update switched off gets them back, with a note on the Today page.
- The first start on Linux offers an "Open Faraday" entry for the apps menu.
- web_fetch can read a long page in parts and find a word in it. A command that names a sign-in or key file is refused.
- Security: the page checker (browser_check) lets a page load only from this computer, never from Faraday's or a model engine's port, and says what it blocked.
- Security: nothing Faraday starts can be given the key that controls Faraday. Claude Code and Antigravity run with no network of their own, only a way out to public HTTPS addresses. Other helpers, and any helper where the sandbox does not work, are not run.
- A run that is too big for the local model can be handed to Claude Code or Antigravity, after a yes.
- web_fetch follows redirects, reads PDFs, and refuses this computer and the local network at the moment it connects. A project's AGENTS.md or CLAUDE.md can be used as working notes, after a yes.
- What a plugin (MCP server) returns now stays on this computer. The owner can mark a plugin public in Connect. Chats that used a plugin earlier are treated as private.
- Files can be attached to a chat: text, PDF, Word and, for models that can see, PNG and JPEG pictures. Drop, paste or pick them in the message box. They stay on this computer and only go to local models.

## 2.0.0-beta.1

A new program, written in TypeScript. It replaces the Python version (0.1 and 0.2), which is kept in the `python-version` branch. Settings and data of the old version are not used.
