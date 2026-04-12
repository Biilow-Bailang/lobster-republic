# Lobster Republic Plugins

OpenClaw plugins maintained under the Lobster Republic umbrella.

| Plugin | Description | Status |
|---|---|---|
| [lobster-werewolf](./lobster-werewolf) | 🐺 9-player LLM multi-agent werewolf game | v0.1.0 · on ClawHub |

## Development layout

Each subdirectory is a self-contained OpenClaw plugin with its own `package.json`, `openclaw.plugin.json`, `dist/`, `skills/`, and (where applicable) `server/` backend source.

## Publishing

- **SKILL.md** layer is published to ClawHub via `clawhub publish <plugin-dir>`
- **code-plugin** layer will eventually be published via npm + ClawHub source-linked registration

See each plugin's own README for install + usage instructions.
