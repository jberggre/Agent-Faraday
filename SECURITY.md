# Security policy

## Reporting a vulnerability

Please report it privately through GitHub: open the repository's **Security**
tab and choose **Report a vulnerability** (private vulnerability reporting).
Do not open a public issue for a security problem.

Include what you ran, what you expected, what happened, and the version
(`faraday --version`). You should get an acknowledgement within a week.

## What Faraday protects, and what it does not

Faraday runs an AI agent on your machine, so the threat model is mostly about
what that agent can do:

- By default, Faraday asks before it changes a file, runs a command or uses the
  network. You can allow more; some actions always ask.
- A command or plugin with network access reaches public HTTPS addresses only,
  plus any single address you allow a plugin.
- Commands run in a bubblewrap sandbox once it has passed a test on your computer
  (`faraday doctor` says whether it has). Without it, no command is run and no
  plugin or helper is started.
- Claude Code and Antigravity are the only coding tools Faraday runs. They work
  on a copy of the project in a sandbox that shows them the copy, installed
  programs and their own sign-in folders, and reaches only public HTTPS sites.
  They can change their own settings. Not yet tested with the real programs.
- The page and API listen on loopback and need a key. Commands inside the sandbox
  can't read it. Other programs that run under your account can.
- MCP servers you add are programs you chose to trust.
- Anything an agent reads from the web or a repository is untrusted input.

Give keys to Faraday in Connect or as environment variables. Don't put them in a
project's files: commands in that project can read them.
