# freehand-local

Freehand is a coding agent CLI for Linux and macOS. This package bundles the Python application and uses uv to
run it. Missing uv, Python 3.12, and Python package dependencies are installed automatically on first launch.

Install with Node.js 18 or later and npm. For the default Ollama provider, start Ollama with a model installed.
[Install Ollama](https://ollama.com/)

```sh
npm install -g freehand-local
cd your/project
freehand
```

Choose an installed model on the first run. Freehand remembers it for new sessions. Use `/model` to switch or
`freehand models` to list models from the terminal. A running Qwen4 Hyperdrive installation is detected and
registered automatically; `freehand login hyperdrive` makes it the default connection.

Inside a session, run `/login openrouter`, `/login anthropic`, `/login openai`, `/login ollama` or another supported
service to sign in and switch the current conversation. Saved credentials can be reused.

With a compatible llama-server and Ollama GPU negotiator, local GGUF models automatically use n-gram
speculative decoding when a GPU scope is available. Set `FREEHAND_LOCAL_INFERENCE=ollama` to use regular Ollama.
[Local acceleration settings](https://github.com/robit-man/FreeHand/blob/main/docs/config.md#local-inference-acceleration)

Run `/telegram` to pair a Telegram bot with your active session, stream model thinking and tool output, and send
prompts or commands from your phone. [Telegram setup](https://github.com/robit-man/FreeHand/blob/main/docs/usage.md#telegram)

The package includes the on-demand `local-browser` skill. Configure it with `freehand mcp browser` to use
installed Playwright for browser control and site search. Add a keyed MCP endpoint from the Freehand prompt box
with `/mcp add {"name":"docs","url":"https://docs.example/mcp","key":"your-key"}`.
[Browser and MCP setup](https://github.com/robit-man/FreeHand/blob/main/docs/usage.md#mcp-servers)

The package bundles the [Neural Commits adapter](https://github.com/robit-man/neural-commits-bridge).
Start Freehand normally and use `/memory` or `freehand memory status` to see the local catalog.
`freehand memory read lab/voltage` reads an approved claim by scope, and
`freehand memory propose -` stages claim JSON for independent review through `/memory approve`.

Registered local workflow providers receive a project scope on inference requests. Both terminal and headless
sessions emit the scope with their turn-completion hook so a workflow verifier can check the result.
[Workflow registration](https://github.com/robit-man/FreeHand/blob/main/docs/config.md#commands-trust-and-hooks)
