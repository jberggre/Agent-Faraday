# Operations commands

These commands scaffold sites, sweep them for health and security, take verified backups, supervise processes, send alerts and serve static sites to a second machine. Publishing a site to the internet is still a manual owner step.

## `faraday site`

`faraday site new "Name"` scaffolds a small Node site with no npm dependencies: static pages from `public/`, a `/api/health` snapshot and a `dashboard.html` with the same sections as the Example Shop server dashboard. It also writes a systemd user unit for hosting and registers the site, so the health sweep (`faraday check`) watches every site Faraday made, not only the main site. The registry is a small JSON file in Faraday's private home. Installing the unit and publishing the site through a tunnel stay owner actions: Faraday writes the files and says the commands, it does not change the system on its own.

Status: unit-tested; hosting the generated unit and publishing through a tunnel are owner steps.

## `faraday check`

`faraday check` runs one health sweep against the configured checks. It fails closed: a check kind it does not understand is CRITICAL, never OK, so a typo in config must not silently disable a watchdog. Every finding carries the observed value, so a Telegram alert says "disk 91.4%" rather than "disk problem". The sweep covers HTTP status, disk pressure, file freshness, backup snapshot recency and verification, daemon heartbeat, TLS certificate expiry, and site-specific `/api/health` snapshots.

Status: unit-tested; runs from the faraday-check.timer unit in deploy/systemd.

## `faraday watchman`

`faraday watchman` is the deterministic security sweep. No model, no GPU, no surprises. It runs four checks that a machine can actually make: dependencies (`npm audit --omit=dev --json` in the site directory), query construction (a static scan for template literals or string concatenation inside `prepare(` / `exec(`), surface (security headers and certificate expiry on the public URL), and privacy (camera EXIF in the directories a public image would be copied from). A check that cannot run reports `available: false` with the reason. It is never silently clean: "no findings" and "did not look" must not read the same in a digest.

Status: unit-tested; a run against a live site is not recorded here.

## `faraday backup`

`faraday backup` snapshots the knowledge database or the full Faraday state. With `--verify` it verifies a state snapshot (default: the latest one); with `--drill` it restores a state snapshot into a temp dir and proves its databases, sessions, declarations and goals read back. The `--state` flag snapshots databases, journals and config into the data backups directory. `--keep` sets how many snapshots to retain (default 7).

Status: unit-tested; an off-machine copy is an owner hook that ships empty.

## `faraday supervise`

`faraday supervise` watches the site process. It runs a supervisor that checks the site is healthy, optionally watches a tunnel unit, and uses a watchdog latch to enforce the one-alert/one-recovery contract. A single probe miss is deliberately not a fault; the latch keeps the failing state unchanged until the condition persists. `--once` runs a single tick, for a systemd timer.

Status: unit-tested.

## `faraday notify-test`

`faraday notify-test` sends a test Telegram message to prove the notification path is working. It uses the configured Telegram token and chat id from the environment (`FARADAY_TELEGRAM_TOKEN` and `FARADAY_TELEGRAM_CHAT_ID`). If the notifier does not deliver (no channel configured), it prints the message and reports that it was only printed, not delivered. `--json` prints the probe result as JSON.

Status: unit-tested.

## `faraday node`

`faraday node` manages a second machine that Faraday can host static sites on. The hub side is a token-gated TCP server that a node long-polls; the node side dials out to the hub and runs the one job it hands back. The only work a node accepts is a static site: `deploy` writes files under the node's own home and starts Python's own `http.server`; `stop` stops that server; `sites` lists them; `ping` answers with the measured platform. A deploy never carries a command. The file list is validated (relative paths only, bounded count and size) and the server is started from a fixed argv, so a compromised hub cannot turn a node into a remote shell.

Status: unit-tested; static sites only.

## `faraday rollback`

`faraday rollback` lists snapshot runs or undoes a run's file writes. Snapshots live outside the repository under a root directory the caller passes in. No git is needed, so it works in any folder. A rollback never overwrites work the owner did after the run: a file that no longer matches what the run left is refused unless forced, and only directories the run itself created are ever removed. `--step` restores only steps N and later; `--force` overwrites files changed since the run; `--workspace` names the project directory to restore into.

Status: unit-tested; it undoes a run's file writes, not a published release.

## Not built yet

- [planned] one-command publishing to this machine, Cloudflare and Coolify
- [planned] domain and TLS set-up
- [planned] secrets per app
- [planned] release history with rollback