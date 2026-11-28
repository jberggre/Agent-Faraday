# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.1.0] - 2026-11-28

First tagged release. Early software: developed and tested on Linux (x86-64, NVIDIA
GPU). The OpenAI-compatible and Anthropic adapters, `faraday learn` against real
assistants, and the macOS and Windows paths are tested against fakes only and have
**not been run** against live services or machines.

### Added
- `faraday run`: one agent run with tools, a sandbox and approvals, text,
  JSON and JSONL output, and a read-only mode.
- Plugin API with failure-isolated loading, `faraday plugins`, and `faraday ext`.
  Plugins can register web tabs, console views and validated config sections; the
  registry, `faraday plugins` and `faraday doctor` report them. Rendering tabs and
  views in the workbench and console is not built yet.
- `faraday learn`: asks the command-line assistants you have installed what they know
  about how you work, shows the cleaned answers (instruction-like lines and anything
  that looks like a secret are removed and listed) and saves only the facts you tick.
  Nothing is sent without approval.
- `faraday doctor` and background process tools.
- A close-watch temperature tier (`thermal.watch_at_c`): from that point up the card is
  sampled every 5 seconds and logged, with no extra alert.
- `faraday gpu status|extend|reset`: today's GPU-minute allowance. When a run reaches it, the
  run now asks you to extend it (and says the cost is wear on the card) instead of failing;
  an unattended run never grants it and ends with a hint to run `faraday gpu extend`.
  A run that is refused before it starts does not yet offer the prompt.
- Each approved file write is snapshotted first (under `~/.faraday/rollback`, kept 14 days),
  recording what the run left so your later edits are not overwritten. The `faraday rollback`
  command is **not built yet**; the snapshots are there to be restored from by hand.
- A resumed session gets a short summary of the turns it would otherwise drop.

### Fixed
- Starting a second `faraday run`, the console or the dashboard marked another live
  process's runs as failed; runs are now failed only when their owner has exited.
- A single model timeout ended a long run; an unreachable model is now retried twice.
- The control server answered some rejected requests (401, 404, 405, 429) without reading the
  request body, so a client still sending got a broken pipe and a kept-alive connection could
  misread the leftover bytes as the next request.
- Stopping a background process could silently skip processes after one signal failed, and
  missed a command the sandbox starts in its own session.
- Streamed answers could disappear from the console transcript.
- A run that spent its step budget could return no result.
- Resumed long runs could drop the current goal from the model context.
