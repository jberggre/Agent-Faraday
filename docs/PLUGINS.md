# Faraday Plugin & Add-on Guide

Faraday discovers plugins via Python entry points (`faraday.plugins`), local plugin directories (`~/.faraday/plugins/`), and Add-on directories.

## Plugin API (`faraday_ops/plugin_api.py`)

A plugin registers:
- **Tools**: Read, write, or network tools exposed to the workbench with explicit approval previews.
- **Hooks**: Lifecycle hooks validated by `faraday plugins` and `faraday doctor`.
- **MCP Servers**: Local or external MCP servers managed through the **Add-ons** tab or `faraday connectors`.

## Checking Plugins

```bash
faraday plugins   # list loaded and broken plugins
faraday doctor    # verify plugin health and dependencies
```

## Sharing Add-ons

From the **Add-ons** tab (or `faraday connect`), Faraday can export MCP server configurations to other installed CLIs (`claude`, `copilot`, `opencode`, `gemini`, `qwen`, `hermes`, `antigravity`).
