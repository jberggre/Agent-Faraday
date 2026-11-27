# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- `faraday run`: one agent run with tools, a sandbox and approvals, text,
  JSON and JSONL output, and a read-only mode.
- Plugin API with failure-isolated loading, `faraday plugins`, and `faraday ext`.
- `faraday doctor` and background process tools.

### Fixed
- Streamed answers could disappear from the console transcript.
- A run that spent its step budget could return no result.
- Resumed long runs could drop the current goal from the model context.
