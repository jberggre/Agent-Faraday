---
name: faraday-box
description: Faraday Box plugin bundle for Claude Code and Antigravity integration
disable-model-invocation: true
---

# Faraday Box Plugin

This skill provides the Faraday Box plugin bundle for integration with Claude Code and Antigravity.

## What's included

The plugin bundle contains:
- `/fbox` skill for box management commands
- `/faraday` skill for file review questions
- Hook integration for automatic policy enforcement
- MCP server configuration for stdio-based tool access

## Installation

The plugin is installed automatically when you install the Faraday Box package. The skills are registered with your tool's skill directory.

## Hook integration

When installed, Faraday Box adds a PreToolUse hook that classifies file paths before tools can access them. This provides automatic enforcement of box policy without requiring manual `/fbox` commands.

## MCP server

The plugin includes an MCP server configuration that exposes Faraday Box tools via stdio. This allows integration with tools that support the Model Context Protocol.

## Configuration

Box policy is configured in your Faraday config file under the `box:` section. See the Faraday documentation for available settings.