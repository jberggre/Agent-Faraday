---
name: faraday
description: Faraday Box review command for asking questions about boxed files
disable-model-invocation: true
---

# /faraday

The `/faraday` command runs a local model review on specific files or asks questions about boxed content.

## Usage

Type `/faraday` followed by a question and optional file paths:

```
/faraday review the authentication code src/auth.py
/faraday check for secrets in config files
/faraday explain what this file does
```

## What it does

The command extracts file paths from your question, classifies them against box policy, and runs a local model review if the files are boxed. The review uses your configured local model (Ollama, llama.cpp, etc.) to analyze the content and provide findings.

## Examples

```
/faraday review src/app.py for security issues
/faraday check .env for exposed credentials
/faraday analyze the database configuration
```

## Privacy

All processing happens locally. Your files never leave your machine unless you explicitly configure a cloud model. The review engine respects box policy and will refuse to process files that are outside the workspace or exceed size limits.