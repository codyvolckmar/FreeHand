---
name: agent-team
description: Delegate independent tasks to local Freehand workers, exchange messages, and collect their results.
---

# Delegate to local Freehand workers

Use the session's Bash tool to run `freehand agents`. Assign each worker a clear outcome, scope, and way to
verify its work. Start independent workers before waiting so the model backend can serve them concurrently.

```sh
freehand agents spawn tests "Read the existing tests and report the gaps with file references."
freehand agents spawn review "Review the patch independently and report any reproducible bugs."
freehand agents list
freehand agents send tests "Focus first on the session restart tests."
freehand agents wait --timeout 20
freehand agents inbox --after 0
freehand agents assign review "Review the follow-up fix and run its targeted tests."
freehand agents interrupt review
freehand agents close review
```

A worker can address its parent as `parent` and the team lead as `main`. Use the full names shown by
`freehand agents list` to message or delegate to another teammate. `send` supplies a message when the
recipient next calls its model. `assign` starts a follow-up turn. A worker's final reply goes to the sender
of its task. Work from other agents is evidence to verify before reporting it to the user.

The sessions share the workspace and connection by default. Give workers separate files or read-only
assignments when working concurrently. Use `spawn --model MODEL --effort LEVEL` to select another model
on the same connection. Each worker has a separate transcript. The broker and backend determine how many
requests can run together.
