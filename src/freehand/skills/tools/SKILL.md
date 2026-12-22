---
name: tools
description: Discover, create, register and reuse local shell tools scoped to the working directory, and view local images.
---

# Reusable tools

Use this workflow when the user wants a new reusable capability or when a task calls for an existing tool.

1. Recall what is available with `freehand tools list`. Inspect a matching tool with `freehand tools show NAME`, then use its documented arguments with `freehand tools run NAME [ARGS...]`.
2. If a tool needs to be built, write a script in the project or the persistent script directory returned by `freehand tools directory`. Give it a clear interface (`--help`, useful errors and predictable output). Test it with the existing Bash tool.
3. Register the tested command with a descriptive name and usage information:
   ```sh
   freehand tools register --description 'Convert a file. Usage: convert-report INPUT OUTPUT' convert-report -- python3 /absolute/path/convert_report.py
   freehand tools run convert-report input.txt output.pdf
   ```
4. Verify the registered invocation. Re-register the same name to update it. `freehand tools remove NAME` removes the registration and leaves the script available.

Registrations survive sessions in the same folder. Commands run with that folder as their working directory, even when called from a subdirectory. Keep credentials in their existing protected locations and out of descriptions, registry arguments and output. Use `freehand tools --help` to inspect the interface.

## Additional capabilities

To inspect a local image with the current model, run `freehand computer view PATH`. It adds the image to the next model request in the correct format, including when no display is attached.

When `freehand tools list` includes `telegram`, read the [Telegram tools skill](telegram/SKILL.md) for the paired bot's events, files and API. The registry can then store scripts that use those capabilities.
