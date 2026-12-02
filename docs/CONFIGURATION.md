# Faraday Configuration

## Config Locations

- **Shipped defaults**: `config/config.yaml` (or `config/config.example.yaml` in public exports).
- **Owner overrides**: `~/.faraday/config.yaml` (or `$FARADAY_HOME/config.yaml`).
- **Secrets**: `~/.config/faraday/secrets.env` (mode `0600`), never stored in git or passed on process `argv`.

## Editing Settings

- **In the App**: Open **Dashboard -> Settings** to toggle booleans, pick options from dropdowns, preview changes, and apply them in one click.
- **Via CLI**: Run `faraday init` for guided first-time configuration.

## Key Sections

- `ui.default`: `app` (browser Build & Dashboard) or `dashboard`.
- `models` / `seats`: Local Ollama models (`local-fast`, `local-builder`, `local-architect`) and opt-in hosted seats.
- `offload.chain`: Ordered list of external coding CLIs (`opencode-zen`, `opencode-mimo`, `copilot`, `gemini`, `qwen`, `faraday-moe`).
- `workbench.review_folder`: Destination for `put_for_review` (defaults to `~/Desktop/Review_Models`).
