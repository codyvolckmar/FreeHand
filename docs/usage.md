# Usage

## Commands

```bash
freehand status           # which credentials are there
cd your/project
freehand                  # interactive session, using local Ollama by default
freehand login --default  # switch to a ChatGPT plan (Plus or Pro)
freehand login anthropic --default  # switch to Anthropic and save an API key
freehand login ollama     # switch back to the local Ollama connection
freehand -c               # continue the last session here (--resume to pick one)
freehand -p "fix the failing test"   # headless: activity on stderr, the final summary on stdout
freehand -p "..." --json  # headless with one JSON event per line on stdout
freehand -c -p "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | freehand -p -  # headless: the task is read from standard input
freehand check            # a few small live requests that confirm the sign-in works end to end
freehand --provider anthropic        # Claude through the Anthropic API (ANTHROPIC_API_KEY)
freehand --provider openai-chat --api-base https://openrouter.ai/api/v1 --model <id> --api-key-env OPENROUTER_API_KEY
freehand models           # the models you can use (--provider for another provider's, --sync to refresh catalog)
freehand skills           # the skills a session here is told about
freehand acp              # ACP v1 over stdio for editors and other clients (see acp.md)
freehand web              # the same sessions in a browser window (see below)
freehand mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
freehand sessions         # list (--all), `sessions export <id> [-o page.html]`, `sessions rm <id>`
freehand stats            # token use over the last 7 days, next to Codex and Claude Code from their local logs
freehand doctor           # offline environment and security self-check (no API calls)
freehand gc               # reclaim disk space under ~/.freehand (--days 30, --dry-run)
freehand update           # upgrade with whichever tool installed Freehand (npm for freehand-local)
```

When no connection is configured, start Ollama locally and run `freehand`. The terminal lists the models Ollama
has installed and saves your selection for new sessions. Use `/model` to change it. Headless runs use the saved
model or the ID you pass with `--model`.

For an OpenAI Responses connection, Freehand can use a ChatGPT sign-in or an OpenAI API key. `/login` opens the
sign-in options. Freehand saves a pasted key in `~/.freehand/auth.json`.

## Providers

| Provider | Flag | Credentials |
|---|---|---|
| Ollama (default) | none | none for local Ollama |
| OpenAI Responses | `--provider openai-responses` | ChatGPT sign-in or `OPENAI_API_KEY` |
| Anthropic Messages | `--provider anthropic` | `freehand login anthropic` or `ANTHROPIC_API_KEY` |
| OpenAI-compatible Chat Completions | `--provider openai-chat --api-base <url> --api-key-env <VAR>` | the variable you name, or `freehand login --key-env <VAR>` |

Claude subscriptions cannot be used; Claude models need an API key.

Choose a frontier model, such as GPT-6-astra, Claude Opus 5.5 or Gemini 4 Carbon. Freehand leaves the decisions to the
model; with lower-tier models (GPT-6 Sol, Claude Sonnet 5.5, DeepSeek V4.1 Flash) the paper found each model's
first-party harness scoring higher.

`"provider": "anthropic"` in `~/.freehand/config.json` makes a provider the default, and so does
`freehand login anthropic --default`. The first credential you add decides it by itself. A saved key is kept in
`~/.freehand/auth.json`, which only your account can read; a key in the environment is passed on to commands.
Every setting is in [config.md](config.md).

## In a session

The conversation scrolls up: your messages, the model's replies as rendered Markdown, a run of commands as one line
("Read 2 files, ran 3 shell commands"), and a line whenever the model edits its own context. A command that failed
stays under that line with how it ended and the end of its output; Ctrl-O shows every command with all of its output.
While the model works, a line above the input names the command that is running and for how long. Below sit the
input and a footer with the model, context use and cost. The bar at the right of the footer fills as the context
does, with how full it is and how big the window is ("42% of 128K tokens"); for a local Ollama model the window is
the one Ollama loaded it with, not the model's own limit.

| Key | What it does |
|---|---|
| Enter | send; while the model works, the message is delivered at its next step |
| ↑, ↓ | go through what you sent; past the newest, back to what you were typing |
| ↑ on an empty input, while the model works | take back the last queued message before the model reads it |
| Ctrl-R | search what you sent (also while the model works); the pick goes in the input |
| Ctrl-F | find words in the conversation: Enter or `n` older, `N` newer, Esc closes |
| Alt-↑, Alt-↓ (Ctrl-↑, Ctrl-↓) | go to your previous or next message in the conversation |
| End | back to the newest, after scrolling |
| Alt-P | switch model |
| Ctrl-L | draw the screen again |
| Alt+Enter, Ctrl-J | new line (Shift+Enter too, in terminals that tell it apart) |
| Ctrl-A | select the whole message; Backspace or Delete then clears it, and typing replaces it |
| drag, then Backspace or Delete | take out the text you selected with the mouse (typing replaces it) |
| Shift+arrows, Shift+Home/End | select from the keyboard, also with `/mouse` off (the terminal then owns the mouse) |
| Ctrl-G, Ctrl-X Ctrl-E | write the message in `$VISUAL` or `$EDITOR`; what is saved comes back to send |
| Ctrl-Z | suspend to the shell; `fg` brings it back |
| Esc, Ctrl-C | stop the turn (the model call and the running command); the model keeps what it had written |
| Esc Esc | clear the input (↑ brings it back), or rewind to before one of your messages |
| Ctrl-V | paste an image (or drag an image file in) |
| Ctrl-O | show the commands' output in full (a running one as it comes), and fold it again |
| PgUp, PgDn | scroll the conversation |
| Ctrl-D | quit; the conversation stays in the terminal's scrollback (while the model works, a second Ctrl-D) |
| `?` | list the shortcuts |

Type `/` for commands and `@` for files (the model reads a file itself if it wants to). A long paste is shown
collapsed. Start a line with `!` to run a command yourself and share its output with the model; `!!` runs it without
sharing.

| Command | What it does |
|---|---|
| `/model`, `/effort`, `/thinking`, `/theme`, `/resume` | arrow-key pickers; `/model` also takes a name it does not list |
| `/theme auto` | follow terminal appearance where supported; run again to recheck the background |
| `/resume` keys | Ctrl-A every folder's sessions, Ctrl-R rename, Ctrl-D delete (to `~/.freehand/trash`) |
| `/resume continue [SESSION ID]` | open the selected session and start a turn immediately |
| `/init`, `/review` | ask the model to write an AGENTS.md for this repository, or to review the uncommitted changes |
| `/context` | open the model's editable transcript in `$EDITOR` |
| `/skills` | the skills this folder's sessions are told about |
| `/diff` | what the files changed since your last message (`/diff all`: the whole session; `/diff PATH` for one) |
| `/undo` | restore the files to before one of your messages, one turn at a time |
| `/copy` | copy the model's last reply as Markdown; `/copy N` the Nth from the end, `/copy code` a code block |
| `/fork` (or `/branch`) | go on in a copy of this session; it stays as it was (`--resume ID --fork` from the shell) |
| `/vim` | vim keys in the input, or the usual ones again (`editor_mode` in config) |
| `/computer` | let the model use this computer's screen, mouse and keyboard, or stop ([Computer use](#computer-use)) |
| `/mouse` | leave selection and scrolling to the terminal, or take them back (`mouse` in config) |
| `/update` | install the newest `freehand-local` from npm and restart this session |
| `/update off` / `on` | turn background installation off or on (`auto_update` in config) |
| `/telegram` | pair a Telegram bot with this session, or manage the existing connection |
| `/export` | save the session as a self-contained web page |
| `/status`, `/usage` | model, credentials, context, token use, MCP servers and skills |
| `/goal OBJECTIVE` | continue working toward an outcome in this terminal session |
| `/delegate TASK` | ask Freehand to split work among local agents |
| `/agents` | inspect the local team and find worker session IDs |
| `/goal`, `/goal pause`, `/goal resume`, `/goal clear` | show, pause, resume, or remove the current goal |
| `/goal budget N` | set the total number of automatic turns available to the goal |
| `/new` (or `/clear`), `/rename` | start a fresh session (in the same folder, as trusted as this one), name this one |
| `/mcp` | your MCP servers; pick one to list its tools (`/mcp NAME`) |
| `/login` | sign in from a provider picker or use `/login SERVICE` to switch directly |
| `/logout` | remove the ChatGPT sign-in or a saved key; asks which when there are several |
| `/help`, `/quit` (or `/exit`) | commands by group and the keys; leave |

With `auto`, supported terminals notify Freehand when their appearance changes. Other terminals are detected at
startup; run `/theme auto` again to request a fresh background reading. Explicit `light` and `dark` selections stay
fixed. If the terminal does not answer a fresh query, the current palette stays in use.

A word after `/` that is no command is not sent to the model: Freehand says so and offers the closest one.

### Switch providers inside a session

Run `/login openrouter` from the prompt, paste your API key into the hidden field if needed, and choose a model.
The current conversation switches to that connection, and Freehand remembers it for new sessions. Use the same
command again to reuse the saved credential and model, or `/login openrouter --replace` to enter a new key.
This also works for `/login anthropic`, `/login openai`, `/login gemini`, `/login deepseek`, `/login kimi`,
`/login chatgpt`, `/login copilot`, `/login ollama`, and the other built-in service presets.
`/login` still opens the provider picker. When a different model API requires another transcript format, Freehand
converts the conversation and leaves earlier provider-specific reasoning out of subsequent requests.
Telegram-connected sessions can complete the same login flow using the bot's prompts.

A turn longer than 30 seconds rings the terminal bell when it ends; set `"notify": "system"` (macOS notification) or
`"off"` in `~/.freehand/config.json`.

The turn completion line includes average output tokens per second across its model calls. When the runner reports
decode timing, the rate uses generated tokens and decode time. Otherwise it uses output usage and model request time,
including prompt evaluation. Tool execution time is excluded from the rate.

### Telegram

Use `/telegram` from the terminal session you want to control remotely.

1. In Telegram, open [BotFather](https://t.me/BotFather), send `/newbot` and follow the prompts.
2. Paste the new bot's API token into Freehand's hidden token prompt.
3. Open the bot link Freehand displays and press Start, or send the displayed one-time code to the bot in a
   private chat within ten minutes. The first account to confirm becomes the session's Telegram admin.

Send prompts from Telegram and receive live thinking, responses, tool calls, running output and results as they
arrive. Telegram rich messages support Markdown headings, lists, tables, links and fenced code. Older Bot API
versions use formatted messages and live edits. Photos, documents, audio, video and other media can be sent to the
session. Telegram prompts
appear in the terminal with a blue Telegram marker, and prompts received during an active turn are queued.
Transient delivery errors are retried in the background. If rich messages repeatedly fail, Freehand switches to
compatible formatted messages and live edits for that connection.
Send `/help` for commands, `/status` to inspect the session or `/stop` to interrupt a turn. Slash commands use the
same command handler as the terminal. Reply with a number or text when a command presents a picker or asks a question.
`/update` updates and restarts the linked session, and `/context` and `/export` send session files to Telegram.
Explicit session switches from Telegram keep the bot paired within the original working folder.

Each bot is bound to a single saved session and its working folder. Create a separate bot for each project you
want to control. The connection resumes automatically with `freehand -c` or `freehand --resume ID` while that
terminal session is running. The paired admin has the same tool access and filesystem permissions as the
terminal's session. Pair only a Telegram account you trust with that access. Bot tokens are stored privately
in `~/.freehand/telegram/bindings.json`.

| Command | What it does |
|---|---|
| `/telegram status` | inspect the linked bot and connection state |
| `/telegram reconnect` | reconnect the saved pairing |
| `/telegram reset` | revoke the paired admin and issue a new confirmation code in the terminal |
| `/telegram release` | remove the pairing and disconnect the bot, from either interface |

#### Extending the Telegram integration

The model receives a short capability hint when the session is paired. It can discover Bot API methods on demand
in the [Telegram Bot API documentation](https://core.telegram.org/bots/api). The shell command uses the session's
paired bot credential internally.

```sh
freehand telegram info
freehand telegram events
freehand telegram event 1234
freehand telegram download FILE_ID ./received.pdf
freehand telegram call sendDocument '{"caption":"Your report"}' --chat --file document=report.pdf
freehand telegram call sendMessage '{"text":"Pick one","reply_markup":{"inline_keyboard":[[{"text":"Yes","callback_data":"yes"}]]}}' --chat
```

Incoming files and interactive events are available as authenticated update JSON and may be fetched when needed.
The `call` command accepts documented method names and arbitrary JSON parameters, and supports multipart uploads
including `attach://` references. `--chat` supplies the paired chat ID; `$chat` is also accepted in chat ID fields.
Use `freehand telegram subscribe '["message","callback_query","message_reaction"]'` for additional update types.
Freehand manages update polling and the pairing lifecycle.

### Reusable shell tools

Freehand can register scripts for repeated use in a working folder, across sessions. The registry stores commands
and descriptions privately under `~/.freehand/tools`, and the model can discover them without loading their source
into context. Save a script in the workspace or the directory returned by `freehand tools directory`.

```sh
freehand tools directory
freehand tools register --description "Send a report through Telegram" report -- python3 /path/to/report.py
freehand tools list
freehand tools show report
freehand tools run report ./report.pdf
freehand tools remove report
```

Registered tools run through the existing shell interface, with the active session environment. A Telegram-linked
session also exposes the built-in `telegram` capability in the tool list. A script can call `freehand telegram`
to implement its own file workflows, keyboards, callback handling and other Bot API features.

### Goals

Use `/goal` for work that should continue across turns. Give it the desired outcome, how to verify it, and the
constraints it should preserve. For example, `/goal Make the checkout regression test pass. Run the whole checkout
suite before finishing, and preserve the public API.`

You can also ask in a regular message, “Plan how to fix the checkout regression, then set it as a goal and work on
it.” The model uses `create_goal` to save the objective and verification criteria in this terminal session. The
goal continues once the planning turn finishes. Use `/goal` to inspect it and `/goal clear` to remove it before
setting a replacement for unfinished work.

Freehand saves the goal with its terminal session and starts another goal turn when the prompt is idle. Drafts and
queued messages take priority. The model chooses the work and reports the evidence behind completion or explains what
is blocking it. A turn that uses no tools and reports neither completion nor a blocker pauses the goal. An unfinished
turn after a restart also pauses it so you can review the existing changes before resuming.

`/goal pause` lets the current turn finish and prevents the next automatic turn. Esc stops the current turn and
pauses the goal. `/goal resume` continues a paused or blocked goal. The default budget is 32 automatic goal turns.
Use `/goal budget N` to raise the total and then resume if the budget was reached. Reopening an active goal in the
terminal continues it when idle. A fork starts without an active goal.

`/resume continue` and interactive `freehand -c` also resume an unfinished goal, including one paused after
an interruption. They use the goal's saved objective, notebook, and remaining turn budget. With no unfinished
goal, they start a continuation turn using the saved conversation.

In an npm installation, `/update` reopens the same session after verifying the new launcher. An update
requested during a turn waits for the current round to finish and saves any unfinished work for restart.
An active goal keeps its objective, notebook, and turn count. An idle session reopens at its prompt.

During an active goal turn, the model can use `note` to save findings, blockers, and commitments with short IDs
and evidence. It can link notes through those IDs, list notes, or mark them resolved. Each goal's notes live in
`<session>/.state/goal-notes/<goal-id>.json`, where they survive compaction and terminal restarts.

Freehand restores a short digest when the goal resumes or the transcript is shortened. Notes can also request
a check at a given time or watch a local file for changes. Freehand checks at model-call boundaries and surfaces
the reminder once per change or deadline. The model can save the note again to rearm it. File contents stay
on disk until the model reads them. Ordinary turns have no notebook tool or automatic reminders.

### Local agents

Use `/delegate` in the terminal or run `freehand agents --help`. Each worker has a saved session and
inherits its parent's workspace, model connection, and reasoning effort by default. With Ollama, workers
use the same broker endpoint and can share a resident model while keeping independent context.

Use `spawn` to start work, `send` for direct messages, `assign` to start a follow-up on an existing worker,
and `wait` or `inbox` to collect updates. A worker can message its parent, the lead, or another teammate.
Mail arrives on a regular model request, and results return to the agent that assigned the task. Workers
continue while the lead restarts. Use `interrupt` to stop a task or `close` when a worker is finished.

## What the model is given

The first message of a session carries the environment (cwd, OS, shell, date, git root), your own
`~/.freehand/AGENTS.md` if you keep one, every `AGENTS.md` from the repository root down to the current directory
(`CLAUDE.md` where a directory has no `AGENTS.md`), and one line per skill. The system prompt is
[`src/freehand/prompt.md`](../src/freehand/prompt.md): seven lines.

## Skills

A skill is a directory with a `SKILL.md` that opens with its name and description (the
[Agent Skills](https://agentskills.io) format):

```markdown
---
name: release
description: Cut a release: bump the version, tag, build, publish.
---
1. ...
```

Freehand looks in `~/.freehand/skills/`, and in a folder you trust also in `.agents/skills/` and
`.freehand/skills/` of the repository and of the current directory. The model is told each skill's name,
description and path, and reads the file itself when a task matches; nothing of a skill is in the context until
then. `freehand skills` (or `/skills`) lists what a session is told about. Without skills the first message is what
it was. `/NAME` (a skill's name) asks the model to use that skill.

### Your own commands

A Markdown file in `~/.freehand/commands/` (and, in a folder you trust, in `.freehand/commands/` of the repository)
is a command named after it, in the terminal and the browser: `/fix-issue 42` sends the text of `fix-issue.md`,
with `42` put in at `$ARGUMENTS` (or after the text). A `description:` between `---` lines at the top is shown in
the `/` menu. It sends a message as you would type it; Freehand's own commands keep their names.

## MCP servers

The model reaches MCP servers through bash commands.

```bash
freehand mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/notes   # a server started as a process
freehand mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'   # one over HTTP
freehand mcp                      # list them; `freehand mcp remove NAME` removes one
freehand mcp tools files          # a server's tools, one line each
freehand mcp tools files read_file   # one tool with its description and input schema
freehand mcp call files read_file '{"path": "todo.md"}'
```

Servers are kept under `mcp_servers` in `~/.freehand/config.json`. `${NAME}` in `--env` and `--header` values is
read from the environment at each call, so a token does not have to be in the file.

By default, a new session sees the names of registered servers. Add `--quiet` to leave the server out of
startup context. Link a skill with `--skill PATH`, where PATH is a skill directory or its `SKILL.md`.

```bash
freehand mcp add notes --skill ~/skills/notes -- /path/to/notes-mcp
```

A linked server and skill stay out of startup context. Find them using `freehand mcp list`, `freehand skills`,
or `/skills`. Use `/NAME` to invoke the skill. Tool schemas are fetched only when requested.
Freehand links the existing skill in place, including when it has supporting files. Removing the server drops
the link. The file and its directory stay on disk.

Stdio servers start per call unless registered with `--persistent`. A persistent server closes after five idle
minutes. Tools are all this client asks a server for. Server requests for sampling, roots, and elicitation
are declined. A repository cannot add servers.

### Add an authenticated MCP endpoint from the prompt box

Paste an MCP connection as one prompt in the terminal, web, or desktop.

```text
/mcp add {"name":"docs","url":"https://docs.example/mcp","key":"your-key"}
```

Freehand handles that prompt locally before a model turn. It keeps the key in its private credential file
and leaves the server out of startup context. Add `"header":"X-API-Key"` when the endpoint expects a raw key
in a custom header. The default is a Bearer token. An optional `"skill":"/path/to/skill"` links a skill.
Run `/mcp docs` in the terminal or `freehand mcp tools docs` to list the server's tools.

The shell tool can also submit the same JSON via `freehand mcp register` on stdin. Use the `/mcp add` form
when supplying a secret directly to Freehand so the model and conversation history never receive it.

### Local browser

Register the bundled `local-browser` skill and an installed Playwright Node CLI that offers `playwright mcp`.
Point to a local browser executable if Playwright cannot find one. Use `--firefox` for a Playwright Firefox build.

```bash
freehand mcp browser --playwright /path/to/playwright/cli.js --executable /path/to/chrome
freehand mcp browser --playwright /path/to/playwright/cli.js --executable /path/to/chrome --headed
freehand mcp tools local-browser
```

Use `/local-browser` or look it up with `freehand skills`. The first command runs a headless browser. The second
opens a window on the local graphical display when called. Both use an isolated browser profile per Freehand
conversation. A person can also interact with the headed window. For hosts that cannot launch the Chromium
sandbox, explicitly add `--no-sandbox` to the registration. This disables Chromium's process sandbox.

Browser control uses local stdio and starts on demand. Setup uses the Node, Playwright and browser you already
have. The browser connects directly to the sites you open.

Run `freehand mcp search-site https://docs.example/ "configuration options"` to search rendered pages from
one site. It follows same-origin links from the starting page, up to eight pages by default, and returns
matching URLs and excerpts. The query is matched locally. For a site's own search box, use the browser's
snapshot, click, and typing actions.

## Computer use

Computer use also runs through bash. Turn it on with `freehand --computer`, or with
`/computer` in a running session (kept for new sessions; `/computer` again turns it off). The session is then told
about `freehand computer`, which works the screen the way a person does:

```bash
freehand computer screenshot          # path of a screenshot, the pointer, and the text on screen with positions
freehand computer find "Sign in"      # click points of visible text (OCR; a misread letter, never another number)
freehand computer click 412 88        # also --button right, --count 2; move, drag X1 Y1 X2 Y2
freehand computer type "hello" && freehand computer key ctrl+s
freehand computer scroll down 5       # --at X Y to scroll somewhere else
freehand computer grid 5              # enlarge cell 5 of a 3x3 grid (grid 52 goes deeper) to aim precisely
freehand computer --no-shot key ctrl+l   # skip the screenshot when chaining
freehand computer view                # put the newest screenshot into the context as an image (or --view)
```

Coordinates are screenshot pixels (screenshots are at most 1280 pixels wide). Every action ends with a fresh
screenshot under `~/.freehand/screenshots` (the newest 40 are kept); the model views one as it views any image.
It needs X11 with `xdotool`, `scrot` (or `grim`) and ImageMagick, and `tesseract-ocr` for the text:
`sudo apt install xdotool scrot imagemagick tesseract-ocr`. `FREEHAND_DISPLAY=:99` aims at another display, such
as an Xvfb desktop, so the pointer you are using is left alone.

## In a browser, and the desktop app

```bash
freehand web              # opens http://127.0.0.1:<port>/ in your browser; Ctrl-C stops it
freehand web --no-open --port 8123
```

These are the same sessions as in the terminal: one started here continues there with `freehand --resume`, and the
other way round. The page is its own interface, not the terminal's redrawn.
See also the [interface controls guide](web-ui.md) for previews, code wrapping and panel shortcuts:

- **Conversations.** Use `+` beside **Conversations** to start without a project, or choose **No project** from
  **Work in** on the welcome page. The desktop app starts here when it has no saved selection; `freehand web` still
  starts in the folder you launched it from. No directory is created until you start a session. Each new session gets
  `~/.freehand/workspaces/<session-id>/` as its working directory (`$FREEHAND_HOME/workspaces/` with a custom home).
  Its files persist across restarts. These sessions appear directly in **Conversations**, separate from
  **Projects**. The session menu's **Copy working directory** gives you the path. Forks share that directory, just as
  project sessions share a folder; deleting a conversation or running `freehand gc` does not delete these files.
  Remove a workspace yourself when you no longer need it. Commands still run with your permissions, not in a sandbox.
- **Files in replies.** Click a local Markdown link (`[review](output/review.pdf)`) to open a document in its
  default application. Use the `⋯` next to it, or right-click it, for **Show in Finder** (macOS), **Open in Preview**
  (PDFs and images on macOS), **Preview in sidebar**, **Download**, and **Copy path**. Images in replies also
  have the right-click menu. Sidebar previews are read-only, with file tabs and Markdown source/rendered modes.
  Relative paths use that session's working directory, including **No project**; saved conversations work too.
  Paths with spaces can use angle brackets (`[review](<output/review draft.pdf>)`) or URL encoding (`%20`).
  Files must be in the working directory, the session directory, or a system temporary directory. Missing files
  show an error. Scripts, executables and unknown file types can be revealed or downloaded, not launched from a
  reply. Downloads are limited to 100 MB. Native actions run on the machine hosting Freehand, even in a browser.
- **The conversation.** Your messages, the model's replies as Markdown, and between them the model's work: what
  it thought, as quieter text (`show_thinking` makes that one line each to open, or hides it), and each run of
  commands as one line ("Ran 6 commands · 1 failed") that opens to the commands and their output as it comes.
  Where the model edited its own context, a rule crosses the conversation and says by how much; while a command
  that names the transcript runs, the rule says "The model is editing its context".
  While the model works, the line above the input says so ("Thinking", "Working", "Writing") and the input's
  edge breathes. When the turn is over, all of that folds into one line above the answer ("Worked for 2m 10s ·
  14 commands"), which opens again on a click.
- **What changed.** A chip in the header says how many files changed since your last message (since the one before
  it after an undo), even while the model works; it opens the diff, with "Undo these" (the terminal's `/undo`).
  **Split** compares old/new side by side; **Wrap** wraps long lines. Files can fold independently, and live
  refresh keeps the reading position. Panels can be resized by dragging their separators (arrow keys also work).
  Beside a narrow window's conversation the diff takes the sidebar's place; a click beside it closes it.
- **Going back.** Hover one of your messages: "back to here" rewinds the conversation, the files, or both, and
  puts the message back in the input with its images (the terminal's Esc Esc), to change and send again.
- **The model's context.** "Look inside the model's context" in the session's menu (`…`, which also says how full
  the context is and what the session has cost) opens the transcript the model reads and edits, item by item with
  its share of the tokens. It is for looking; nothing there changes it.
- **The input.** `/` lists the commands, `@` finds a file, `!command` runs in your own shell and shares the output
  with your next message (`!!command` does not share), images are pasted, dropped or attached; a text file attached
  or dropped goes with the message as a fenced block. In the desktop app, other files appear as removable cards
  with their name, type, size and an optional native preview; the model receives the local path. Hold Shift while
  dropping to insert an editable path instead. Your own commands (below) are listed after `/`. Enter while the
  model works sends the message to its next step, or, with a GPT-6 model at OpenAI, steers the response it is
  writing (below). Cmd/Ctrl-Enter queues a separate follow-up until the turn finishes; Shift-Enter adds a new line,
  and Esc stops the model. A queued message can be taken back ("take back") until the model reads it;
  ones a stop left unsent come back into the input. ↑ and ↓ go through what you sent, as in the terminal. What you
  type stays in the input when you pick a model, switch sessions or reload, and anything that comes back to the
  input (a rewound message, a suggestion) goes before it, never in its place, and Cmd+Z takes it back. A failed
  turn has "Try again", which sends the message once more. A word after `/` that is no command stays in the input
  to correct; a path such as `/usr/local/bin …` is sent. `!command` says it is running, and Esc stops it. Esc keeps
  what the model had written of its reply, for it to go on from. Math in replies ($…$, $$…$$, \(…\), \[…\]) is
  set as math.
- **Model and effort.** The chip by the send button opens one panel: type to narrow the models (a name the
  service does not list can still be used), ↑ ↓ and Enter pick one, and the reasoning effort is under them. The list
  is fetched when the page opens and kept, so the panel does not wait for a gateway. A model's star (⌘D for the
  highlighted one) keeps it among the favorites; favorites and recent choices are kept in this browser, separately
  from model configuration.
- **Finding things.** ⌘K opens a switcher for sessions (including their contents), projects and existing interface
  actions; the shortcut button beside Settings opens it too. In the desktop app ⌘F finds
  words in the conversation, opening folded work where they are (⌘G for the next). ⇧⌘O starts a new session in a
  browser, which keeps ⌘N for itself.
- **Settings.** General (how the model's thinking shows, the editor files open in, a notification when a reply is
  ready while you are elsewhere), Appearance (light or dark, type, density, language), Shortcuts, Models (sign in
  with ChatGPT or save an API key), Context, MCP servers (add, check, remove), Skills, Usage, Workspaces, Trash,
  Advanced (the defaults new conversations start with) and About.
- **Projects.** The sidebar lists the folders you have worked in, each with its sessions. `+` beside "Projects"
  adds a folder; `+` beside a project starts a session in it; its menu takes it off the list (the sessions stay,
  and working there again brings it back). "New conversation" starts one in the project you are in.
- **Sessions.** Search (the magnifier, across Conversations and Projects; it finds projects by name too), rename
  (F2, or Enter on the title), pin to the top, archive (off the list; the Conversations or project menu lists them,
  and search still finds them),
  export as a web page or Markdown, delete (the session moves to `~/.freehand/trash/`; nothing is erased). A
  session the terminal or another window is working on shows the work as it happens; what you send meanwhile waits
  in the input. With notifications on, a session that finishes in the background says so, and the tab's title
  starts with ● while one works.

Keys: `⌘N` / `Ctrl+N` new session, `⌘K` search sessions, `⌘B` the sidebar, `⌘/` every key, `⌘,` settings, `F2`
rename.

Not there: editing the transcript by hand (`/context` in the terminal opens it in your editor).

The server listens on 127.0.0.1 only and answers only requests that carry the token in the address it printed (the
page keeps it in this origin's storage, not a cookie). Anyone who has that address while the server runs can run
commands as you, so do not share it, and do not put the port behind a proxy.

The desktop app in [`desktop/`](../desktop/README.md) is a window around this page, with the system's folder dialog,
an application menu, and a mark in the Dock when a turn ends in the background. Its server keeps running when the
app quits, so turns that are running carry on, and the app shows them when it opens again; the server ends by itself
after ten minutes with nothing running and no window open.

## Headless runs

`freehand -p TASK` works on one task and prints the model's summary on stdout; what it does on the way goes to
stderr. The exit status is 0 when the run ended normally, 1 on an error or a reached usage limit, 2 when it could
not start (no credentials, no task) and 130 when interrupted.

- `-p -` reads the task from standard input. Standard input is read only when asked for like this.
- `-c -p TASK` sends TASK as the next message of the most recent session in this directory, and
  `--resume ID -p TASK` of a given one. The session keeps its provider; `--model` and `--effort` apply to this run.
- Nobody is asked whether to trust the folder, so a folder you have not trusted runs without its `AGENTS.md` and
  project skills, and stderr says so when it has them.
- A task or message that is a slash command of the kind that is a message (your own, a trusted project's, a
  skill, `/init`, `/review`) is sent as the text it stands for, as in the terminal. Freehand's own commands
  (`/model`, `/undo`, ...) are interactive only.

With `--json`, stdout carries one JSON object per line instead:

| `type` | Fields | When |
|---|---|---|
| `session` | `schema`, `id`, `path`, `version`, `resumed` | first |
| `model_call` | `turn` | before each request to the model |
| `text`, `reasoning` | `delta` | as the reply or a reasoning summary streams |
| `tool_start` | `name`, `args` | before a tool runs |
| `tool_end` | `name`, `result` | after it |
| `context_edit` | counts before and after, `when` | the model (or you) edited the transcript |
| `compaction_start`, `compaction`, `compaction_failed` | token estimates, archive path or error | optional auto-compaction |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a failed model call is tried again (its streamed text is sent again) |
| `result` | `status`, `summary`, `session`, `model`, `usage` | last |

`schema` is 1. It goes up when an event changes its meaning or loses a field; new events and new fields do not
change it, so ignore what you do not know.

## Trust and permissions

Freehand has no sandbox and does not ask before a command runs. Every command the model runs, and every MCP server it
calls, does whatever your account can do: read and write any of your files, use the network, push with your git
credentials. That is by design: you draw the boundary around Freehand, not inside it. For a repository or a task
you do not trust, run Freehand in a container or a VM ([container.md](container.md) has a ready setup).

The first interactive start in a folder asks whether you trust it; the answer is kept per repository under `projects`
in `~/.freehand/config.json`. Trust decides one thing: whether the folder's `AGENTS.md` (or `CLAUDE.md`) and its
project skills (`.agents/skills/`, `.freehand/skills/`) go into the first message of a session. A folder you have
not trusted cannot add instructions to the model that way. It does not limit what commands can do.

What still keeps a mistake small:

- **Undo.** `/undo` and rewinding restore the working directory's files from per-turn snapshots (below). They do not
  undo anything outside it, anything a command sent over the network, or a `git push`.
- **Environment.** `shell_environment_policy` in `config.json` keeps variables out of commands, for example
  `{"ignore_default_excludes": false}` to leave out every `*KEY*`, `*SECRET*` and `*TOKEN*` variable
  ([config.md](config.md)).
- **Hooks.** A `pre_bash` hook in `config.json` sees every command first and can refuse it, which is where a policy
  of your own goes (for example, no `git push`).

See the [security model](security.md).

## Undo

Before each of your messages the files are snapshotted into a private repository for the folder, shared by its
sessions, in `~/.freehand/snapshots/` (in a git repository it reads the project's own objects instead of copying
them, and never writes to your repository, index or branches); `/undo` restores them, one turn at a time. Files your `.gitignore` excludes are not
snapshotted, nor are files over 1 MB (data, media, archives) or folders that can be made again (`node_modules`,
`.venv`, `venv`, `__pycache__`, tool caches); a file left out once stays out for the session. The snapshot is taken
while the model is first called, so it does not hold the model up; the model's first command waits for it. Undo
is off when the working directory is your home directory.

## Files

| Path | Contents |
|---|---|
| `~/.freehand/auth.json` | credentials (mode 0600): the ChatGPT sign-in and saved API keys |
| `~/.freehand/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.freehand/AGENTS.md` | your own instructions for every session |
| `~/.freehand/skills/` | your skills |
| `~/.freehand/sessions/` | one directory per session: transcript, journal, call trace, its list of snapshots |
| `~/.freehand/snapshots/` | one repository per folder worked in, holding the snapshots of all its sessions |
| `~/.freehand/models.json` | cached model list and context windows |

## Prices

The cost shown to you and to the model comes from a built-in table of list prices
(`PRICING` in [`runtime/agent.py`](../src/freehand/runtime/agent.py), with the date each block was read). Providers
change prices; when the table is out of date, set `pricing_per_token` in a session's `config.json`. A model the table
does not know shows no cost rather than a wrong one. With a ChatGPT sign-in the figure is what the tokens would cost
at API prices, not what you are charged.

## Steering a running response

A message you send while the model works normally waits for its next step: after the command it is running, before
it is called again. With the GPT-6 family at OpenAI (a ChatGPT sign-in or an OpenAI API key), the interactive
session and the browser instead use the Responses API's WebSocket mode and send the message into the response the
model is writing (`response.steer`). The service lets the model finish the item it is on (a paragraph of its reply,
a thought, a tool call) and continues in a new response that has your message, so the model changes course without
first finishing what it was doing. A response that ends in a command is not continued by the service; your message
then goes with the command's output, as before. `"mid_turn_steering": false` in `config.json` turns this off,
`true` turns it on for a gateway that supports it; headless runs never use it.

### Optional fixed-threshold context compaction

By default, the model decides what to keep by editing its own transcript. To enable automatic rolling summaries,
open **Settings → Context** in the browser or desktop app: turn on **Summarize automatically**, set where it
starts (a token threshold), and choose how much recent context to keep. Save for new conversations, or for the current conversation and
new defaults. A running turn finishes before the setting changes. Turning it off restores model-managed behavior
for future requests; existing summaries remain. While it is off, a last-resort fallback still summarizes once
if the context would no longer fit the model's window. See [configuration](config.md#optional-context-compaction) for
JSON settings, per-model overrides, archives, token estimates and the information that summaries may lose.

## Local Neural Commits memory

`freehand-local` bundles the [Neural Commits adapter](https://github.com/robit-man/neural-commits-bridge).
Launch Freehand normally and use `/memory` for status, `/memory init` to bind the current local Ollama
model, or `/memory read lab/voltage` to read an approved claim. The adapter runs in the Freehand process.
The first proposal can initialize the private catalog for the configured local Ollama model.
An existing default companion catalog can be opened directly.

```sh
freehand memory status
freehand memory read lab/voltage --field value
freehand memory propose proposal.json
```

The scope ID is explicit. Read returns the selected fields and their active revision. Use
`/memory approve CANDIDATE RECEIPT.json` from the terminal interface after independent review,
or `/memory rollback SCOPE ANCESTOR EPOCH` to restore an approved ancestor.
For a separate loopback service, set `FREEHAND_MEMORY_CONNECTION` to its private connection file.
