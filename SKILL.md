---
name: auditmaxxing
description: Audit and trim startup token usage (memories, instruction files, skills, MCP tools). Use for /auditmaxxing or when asked why context starts full.
---

# AuditMaxxing

Run the tool that ships with this skill. `<dir>` is the folder holding this file.
If `auditmaxxing` is not on PATH, use `python3 <dir>/bin/auditmaxxing`.

| Request | Command |
|---|---|
| `/auditmaxxing` | `auditmaxxing --dry-run`, then apply after approval |
| `auditmaxxing scan` | `auditmaxxing scan` |
| `auditmaxxing memory` | `auditmaxxing memory --dry-run`, then apply after approval |
| `auditmaxxing undo` | `auditmaxxing undo` |

## Full run

1. `auditmaxxing --dry-run` in the project root.
2. Show the user the token table, every proposed change with its reason, and the files that will be written or removed.
3. Ask whether to apply. Apply only after a yes: `auditmaxxing --yes`.
4. Report before, after and percent saved, the dashboard path, and that `auditmaxxing undo` restores it.

## Rules

- A memory's score is a heuristic. If the user says one is still true, run `auditmaxxing pin <file.md>` first.
- Do not add `--start-project-servers` or `--include-global` unless the user asks. The first runs commands taken from the repo; the second edits files shared by every project.
- Turn on `auditmaxxing auto on` only when the user asks for full auto.
