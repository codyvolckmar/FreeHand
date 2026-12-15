# freehand-local

Freehand is a coding agent CLI for Linux and macOS. This package bundles the Python application and uses uv to
run it. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

Install the package with `uv` on your PATH and Ollama running with at least one model installed.
[Install Ollama](https://ollama.com/)

```sh
npm install -g freehand-local
cd your/project
freehand
```

Choose an installed model on the first run. Freehand remembers it for new sessions. Use `/model` to switch or
`freehand models` to list models from the terminal.

The package includes the on-demand `local-browser` skill. Configure it with `freehand mcp browser` to use
installed Playwright for browser control and site search. Add a keyed MCP endpoint from the Freehand prompt box
with `/mcp add {"name":"docs","url":"https://docs.example/mcp","key":"your-key"}`.
[Browser and MCP setup](https://github.com/robit-man/FreeHand/blob/main/docs/usage.md#mcp-servers)

For an optional local [Neural Commits companion](https://github.com/robit-man/neural-commits-bridge),
`freehand memory status` checks the connection and
`freehand memory read lab/voltage` reads an explicitly selected claim.
`freehand memory propose -` stages claim JSON from stdin for review in the companion.
Set `FREEHAND_MEMORY_CONNECTION` to the private `client.json` from the companion's `init` command
when using a custom state directory.
