# Freehand

## Quick start

```sh
npm install -g freehand-local
cd your/project
freehand
```

Use macOS, Linux, or WSL2 with Node.js 18 or later and npm. Freehand automatically installs missing uv and Python
dependencies on first launch. Start Ollama with at least one model installed.
Run `ollama list` to see installed models or `ollama pull MODEL` to add one. For coding tasks, choose a model
that supports tools.
[Install Ollama](https://ollama.com/download) · [Ollama models](https://ollama.com/search?c=tools)

On first launch, choose whether to trust the folder, then select an Ollama model. Freehand remembers your choice
for new sessions. Use `/model` or Alt+P to switch models. A running Qwen4 Hyperdrive installation is detected
automatically. Use `freehand login hyperdrive` to select it when another connection is already configured.

On a workstation with a compatible `llama-server` and the Ollama GPU negotiator, Freehand automatically accelerates
local GGUF models with n-gram speculative decoding for coding turns. It keeps the same Ollama model picker and
uses the regular Ollama API when a compatible server or GPU lease is unavailable.
[Local inference settings](docs/config.md#local-inference-acceleration)

Run `/telegram` to link a bot to the current session and work from your phone with live thinking, tool output,
Markdown replies and queued prompts. [Telegram setup](docs/usage.md#telegram)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme-header-dark.svg?v=bold-2">
    <img src="docs/assets/readme-header-light.svg?v=bold-2" alt="Freehand. Give the model a freehand!" width="640">
  </picture>
</p>

Freehand is a coding agent for your terminal. The model gets a shell and manages its own context. You can
interrupt a turn, resume a session, or open the same conversation in a browser.

[![npm version](https://img.shields.io/npm/v/freehand-local)](https://www.npmjs.com/package/freehand-local)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[Install and upgrade](#install) · [Model providers](#model-providers) · [Browser and desktop](#browser-and-desktop) ·
[Security](#security) · [Development](#development)

## Install

The `freehand-local` npm package includes the Freehand Python wheel. On first launch, it provisions uv if needed
and uv prepares its Python 3.12 environment. Sessions check npm once a day and install a newer release for the next launch
(`"auto_update": false` in `config.json` turns that off); `/update` or `freehand update` installs one now. Native Windows support is coming soon.

To install from this checkout, run `uv tool install --reinstall .` in the repository root.

## Commands

| Command | What it does |
|---|---|
| `freehand models` | List models from the active connection |
| `freehand --model MODEL` | Start a session using a specific model |
| `freehand -p "summarize this project"` | Run one task with the saved model and print the reply to stdout |
| `freehand -c` | Continue the latest session in this directory |
| `freehand --resume` | Pick a saved session |
| `freehand web` | Open the browser interface |
| `freehand --computer` | Let the session use this computer's screen, mouse and keyboard (`/computer` later) |

Pass `--model MODEL` with `-p` if you have yet to save a model. [Commands and keyboard shortcuts](docs/usage.md)

## Model providers

Freehand uses Ollama at `http://localhost:11434/v1` when there is no configured connection. Local Ollama needs no API key.

| Connection | How to use it |
|---|---|
| Ollama (default) | `freehand`, or `freehand login ollama` to switch back |
| ChatGPT plan | `freehand login --default` |
| OpenAI API key | `freehand login openai --default` |
| Anthropic API key | `freehand login anthropic --default` |
| OpenRouter (hundreds of models, one key) | `/login`, then **Paste an OpenRouter API key**: the key, then a model to pick. Or `freehand login openrouter --default` |
| GitHub Copilot | Install the SDK and run `freehand login copilot --default`. [Copilot setup](docs/copilot.md) |
| OpenAI-compatible service | Set the endpoint and model in Settings. [Gateway setup](docs/gateway.md) |

Connections and model settings are shared across the terminal, web, and desktop. For Amazon Bedrock, Azure, Vertex
AI, and other services, see the full provider setup. [Configuration](docs/config.md) · [Usage](docs/usage.md#providers)

In the terminal, OpenAI-compatible servers that stream `prompt_progress` show a teal **prefill** meter with the
runner's prompt token count. It updates at 200 ms intervals during prefill and returns to **context** as decoding starts.
The same HTTP stream carries progress from a remote server.

## Browser and desktop

Run `freehand web` to open the browser interface. It includes files, changes, a terminal, and model settings.
In Settings, you can configure new connections and change the one used for new conversations.
[Web UI](docs/web-ui.md) · [Workbench](docs/workbench.md)

<p align="center">
  <img src="docs/assets/desktop-demo.webp" width="900" alt="A coding session and file changes in Freehand desktop.">
</p>

The desktop app is in beta. See the desktop guide for preview installers and how to build it with Node 22.12 or
later. [Desktop](desktop/README.md)

## Security

Freehand runs shell commands with your account's permissions. Use a container or VM when working with code you do
not trust. Freehand loads project `AGENTS.md` files and project skills after you trust the folder.
[Security model](docs/security.md) · [Containers](docs/container.md)

## The idea

Freehand gives the model a short runtime description and one `bash` tool. The model chooses how to approach the
task, run commands, and manage its context. The interface shows token use, cost where available, and elapsed time.
You can keep sessions, export conversations, and rewind to an earlier turn. [ACP for editors](docs/acp.md)

## Upstream benchmarks

The upstream Freehand paper reports benchmark results with GPT-6-astra, Claude Opus 5.5, and Gemini 4 Carbon. The
study found the harness scored highest and cost least in the reported settings with those models. Performance
varied with smaller models. [Paper](https://arxiv.org/abs/2612.02442) ·
[Benchmark reproduction](docs/benchmarks.md)

<p align="center">
  <img src="docs/assets/readme-header-benchmarks.png" alt="Upstream Freehand benchmark scores, costs, and task times.">
</p>

## Development

```sh
uv sync --extra dev
uv run freehand
uv run pyflakes src tests .github/scripts
uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- uv run --no-sync pytest -q --suite=core
```

To build the npm tarball, run `python3 scripts/build-npm.py` with uv and npm on your PATH. The tarball in `dist/`
contains the wheel built from the checkout. [Contributing](CONTRIBUTING.md) · [Repository instructions](AGENTS.md)

<!-- agentopt-series:start -->
## 🧭 AgentOpt Series

Freehand is part of the **AgentOpt** series from Microsoft Research. Each project tackles one part of an agent system: its skills, its training environments, the evaluator that judges it, or the harness it runs in. Projects are listed by release date.

| Project | What it does | Paper | Code | Project page |
|---|---|---|---|---|
| SkillLens | Studies what makes model-generated skills useful, from experience to extraction to use | [arXiv](https://arxiv.org/abs/2605.23899) | [Code](https://github.com/microsoft/SkillLens) | [Project page](https://microsoft.github.io/SkillLens/) |
| SkillOpt | Trains reusable natural-language skills for frozen agents | [arXiv](https://arxiv.org/abs/2605.23904) | [Code](https://github.com/microsoft/SkillOpt) | [Project page](https://microsoft.github.io/SkillOpt/) |
| Resource2Skill | Distills human tutorials and resources into executable agent skills | [arXiv](https://arxiv.org/abs/2606.29538) | [Code](https://github.com/microsoft/Resource2Skill) | [Project page](https://microsoft.github.io/Resource2Skill/) |
| EnvOpt | Builds the training environments an agent needs | [arXiv](https://arxiv.org/abs/2611.41901) | [Code](https://github.com/microsoft/EnvOpt) | [Project page](https://microsoft.github.io/EnvOpt/) |
| EvalOpt | Evolves evaluators for open-ended tasks from human feedback | [arXiv](https://arxiv.org/abs/2612.02431) | [Code](https://github.com/microsoft/EvalOpt) | [Project page](https://microsoft.github.io/EvalOpt/) |
| **Freehand** (this repo) | An agent harness that leaves the decisions to the model | [arXiv](https://arxiv.org/abs/2612.02442) | [Code](https://github.com/microsoft/FreeHand) | [Project page](https://microsoft.github.io/FreeHand/) |

More AgentOpt projects are on the way. Overview: [AgentOpt series page](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series:end -->


## Citation

If you find Freehand useful in your research, please cite:

```bibtex
@article{zeng2026freehand,
  title  = {Freehand: The Bitter Lesson Comes to Agent Harnesses},
  author = {Zeng, Zezi and Zhao, Yuke and Tian, Muzhao and Yang, Yifan and Dai, Qi and Liu, Bei and Qiu, Kai
            and Zhao, Xinyi and Tian, Yurun and Li, Ji and Zhuang, Bohan and Zhu, Jihua and Luo, Chong},
  journal = {arXiv preprint arXiv:2612.02442},
  year   = {2026}
}
```

## Trademarks

This project may contain trademarks or logos for projects, products, or services. Authorized use of Microsoft
trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause confusion or imply Microsoft
sponsorship. Any use of third-party trademarks or logos are subject to those third-party's policies.

Freehand is not affiliated with or endorsed by OpenAI, Anthropic or Google. ChatGPT, Codex, Claude, Claude Code,
Gemini and Gemini CLI are trademarks of their owners and are named here only to describe compatibility.

## License

MIT. See [LICENSE](LICENSE).
