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

- Writes, shell commands and network calls need your approval unless you grant
  otherwise; approvals show a preview and expire.
- Agent shell commands run in a bubblewrap sandbox where it is available
  (`faraday doctor` says whether it is). Without it they run unsandboxed or are
  refused, depending on the mode.
- The browser workbench is bound to loopback and gated by a one-time capability.
- Plugins run in the Faraday process and can read its environment. Install only
  plugins you trust; the plugin API isolates failures, not malice.
- Anything an agent reads from the web or a repository is untrusted input.

Secrets are read from environment variables or a file outside the repository
and are not written to events or logs.
