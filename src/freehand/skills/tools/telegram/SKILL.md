---
name: telegram-tools
description: Build and recall tools for the paired Telegram bot, its incoming events, files, messages and callbacks.
---

# Telegram tools

Use the current pairing through `freehand telegram`, or equivalently `freehand tools run telegram`. Start with `freehand telegram info` and `freehand telegram --help`. Read the relevant [Telegram Bot API documentation](https://core.telegram.org/bots/api) when you need a method or object definition. Freehand supplies the bot credentials and enforces the paired private chat. It owns update polling and connection management.

- Receive updates with `freehand telegram events` and `freehand telegram event UPDATE_ID`. The latter returns the original authenticated update JSON, including message IDs, attachments, `file_id` and callback data. Consult [Update](https://core.telegram.org/bots/api#update) and [Message](https://core.telegram.org/bots/api#message).
- Download an attachment with `freehand telegram download FILE_ID PATH`. See [getFile](https://core.telegram.org/bots/api#getfile). View a downloaded image with `freehand computer view PATH`.
- Send a file with `freehand telegram call sendDocument '{"caption":"Report"}' --chat --file document=report.pdf`. For photos, audio, media groups and other uploads, choose the appropriate method from [available methods](https://core.telegram.org/bots/api#available-methods) and see [sending files](https://core.telegram.org/bots/api#sending-files). Repeat `--file FIELD=PATH` for multipart attachments and use `attach://FIELD` where the method requires an attachment reference.
- Send a message with `freehand telegram call sendMessage '{"text":"Ready"}' --chat`. See [formatting options](https://core.telegram.org/bots/api#formatting-options), [inline keyboards](https://core.telegram.org/bots/api#inlinekeyboardmarkup) and [answerCallbackQuery](https://core.telegram.org/bots/api#answercallbackquery) for interactions.
- Pass a JSON object as the method's argument, or `-` to read it from standard input. `--chat` supplies the paired chat ID. The `"$chat"` placeholder can be used for chat IDs inside JSON. `freehand telegram subscribe '["callback_query"]'` enables optional incoming update types, and `[]` restores the defaults.

Keep bot tokens inside Freehand. Use its event interface for incoming updates. Respect the API's rate limits and retry delay. A network failure while sending a new message may leave its delivery uncertain, so check before repeating a send.

For repeated operations, follow the [parent tools skill](../SKILL.md) to create, test, register and recall your scripts. Keep API-specific details in scripts and consult the relevant documentation when needed.
