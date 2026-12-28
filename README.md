# AuditMaxxing: Cut Claude Code, Cursor and Codex Token Usage

![Startup tokens before and after on synthetic test repos](docs/hero.svg)

AuditMaxxing finds what your coding agent loads before you type anything, scores each memory against what the project actually uses, and trims the rest. Every change is previewed, backed up and reversible. Python 3.11+, no dependencies.

## Install

```sh
git clone https://github.com/developers-fun/AuditMaxxing ~/.claude/skills/auditmaxxing   # gives Claude Code /auditmaxxing
pipx install ~/.claude/skills/auditmaxxing                # optional: `auditmaxxing` on your PATH
```

Without `pipx`, run `python3 ~/.claude/skills/auditmaxxing/bin/auditmaxxing`.

## Commands

| Command | What it does |
|---|---|
| `auditmaxxing` (`/auditmaxxing`) | Full audit, preview, then fix after you say yes |
| `auditmaxxing scan` | Report only. `--dashboard` also writes the HTML page |
| `auditmaxxing memory` | Memory audit only |
| `auditmaxxing undo` | Restore the last backup |
| `auditmaxxing pin <file.md>` / `unpin` | Never touch this memory |
| `auditmaxxing auto on` / `off` | Apply without asking (only after one approved run) |
| `auditmaxxing reapply` | With auto on, run again if the configs changed |

Useful flags: `--repo PATH`, `--agent claude|codex|cursor`, `--yes`, `--dry-run`, `--no-start`, `--mcp-upfront`, `--context-window 1000000`, `--include-global`, `--start-project-servers`.

To reapply automatically, add `auditmaxxing reapply --quiet` as a `SessionStart` hook in your Claude Code settings. AuditMaxxing does not install it for you.

## Where the tokens go

![Startup token share by source](docs/sources.svg)

![Memories kept, shortened and archived](docs/memories.svg)

## Benchmarks

These three repos are **synthetic**, built by [`benchmarks/fixtures.py`](benchmarks/fixtures.py) with planted stale memories, a fake MCP server and an oversized `CLAUDE.md`. They show the tool works; they do not predict your savings. Reproduce with `python3 benchmarks/run.py`.

| Test repo | Before | After | Saved | Saved without the `CLAUDE.md` split | With MCP schemas loaded upfront |
|---|--:|--:|--:|--:|--:|
| web-app | 1,576 | 189 | 88.0% | 26.4% | 5,745 → 302 (94.7%) |
| python-api | 1,457 | 158 | 89.2% | 23.3% | 5,626 → 271 (95.2%) |
| monorepo | 1,467 | 137 | 90.7% | 22.2% | 5,636 → 250 (95.6%) |

### Bloated setup

[`benchmarks/stress.py`](benchmarks/stress.py): 80 project skills (20 duplicates), 40 global skills, and 12 MCP servers with 30 tools each, 3 of them used.

| MCP loading | Skills listing | MCP | Total | Saved |
|---|--:|--:|--:|--:|
| Tool search (default) | 2,000 → 2,000 | 2,420 → 72 | 4,420 → 2,072 | 53% |
| Upfront | 2,000 → 2,000 | 42,900 → 1,428 | 44,900 → 3,428 | 92% |

**Skills show no token saving here.** Claude Code keeps the skill listing within about 1% of the context window ([docs](https://code.claude.com/docs/en/skills)) and drops descriptions of the least used skills. Trimming a bloated folder lets more descriptions fit; it only saves tokens once the listing is under that budget.

## An archived memory

From the `web-app` test repo:

> **package-manager** (score 15/100): "Use npm to install packages in this repo."
>
> Removed because: it contradicts the code (says npm, lockfile is pnpm), and it has not come up in the last 6 sessions.

## How scoring works

Each memory starts at 100 and loses points for evidence that it is stale:

| Signal | Points |
|---|--:|
| One-time instruction ("for this PR only") | −65 |
| Repeats another memory, `CLAUDE.md` or `AGENTS.md` | −65 |
| Contradicts a newer memory or the lockfile | −65 |
| Names a file, folder, script or make target that is gone | −35 to −65 |
| Names a library the project does not depend on | −35 to −50 |
| Points into another repo | −45 |
| Not mentioned in recent sessions (needs 3+; skips `user` and `feedback` memories) | −20 |

**70–100** keep. **40–69** move into a folder's `CLAUDE.md` if it only concerns that folder, otherwise drop the stale sentences; if neither is safe, it is listed for you to decide. **0–39** archive.

These are pattern checks, not understanding. They will miss contradictions phrased in unusual ways and can misjudge a memory, which is why the preview and pins exist.

## Everything else it trims

- **`CLAUDE.md`** over about 800 tokens: `##` sections that only concern one folder move to that folder. A folder that has its own `AGENTS.md` is left alone, because a new `CLAUDE.md` would hide it.
- **Cursor rules** with `alwaysApply` that only concern one folder get a `globs` scope.
- **Skills**: identical project copies (same files) are archived and descriptions over 300 characters are shortened. Shorter descriptions may change when a skill triggers.
- **MCP**: with 5 or more session logs, a server that was never called is turned off (Claude Code `.mcp.json`, project Cursor and Codex configs). In Claude Code, unused tools of a used server are denied in `.claude/settings.local.json`. A rarely used tool counts as unused if no log shows it, so read that list.

## Safety

- The first run is a preview. Without a terminal, nothing changes unless you pass `--yes`.
- Originals go to `.auditmaxxing/backup/<date>/`, removed text to `.auditmaxxing/archive/<date>/`. That folder ignores itself in git.
- `undo` refuses to overwrite files you edited afterwards, unless you pass `--force`.
- `undo` only restores backups made on this machine, so a cloned repo cannot plant one.
- Symlinked and non-UTF-8 files are never rewritten.
- **Counting MCP tools starts your MCP servers.** Servers you configured yourself are started; servers from a repo's config are started only if you already approved them in Claude Code, or you pass `--start-project-servers`. `--no-start` starts none.
- Files outside the repo are left alone, except this project's Claude memory folder (and global skills with `--include-global`).

## What it does not measure

- Token counts are estimates (about 4 characters per token), not a tokenizer.
- The system prompt, built-in tools, plugin skills, plugin MCP servers and claude.ai connectors are not counted. With many of those, your real startup context is much larger than the report.
- Claude Code loads only the `MEMORY.md` index at startup, so archiving a memory saves its index line there. The body is saved only when the agent would have read it.
- Claude Code usually defers MCP schemas (tool search), so only tool names count unless you pass `--mcp-upfront`.
- MCP servers that need OAuth show as failed and are never turned off.
- Codex's memory database is audited and reported, never edited.
- Cursor and Codex support has less testing than Claude Code; the tests run Claude Code fixtures only.
- Windows is untested; CI covers macOS and Linux.

## Compared with mcp-bloat

There are several projects by this name. This compares [pranayasharma/mcp-bloat](https://github.com/pranayasharma/mcp-bloat), from its README in December 2026.

| | AuditMaxxing | mcp-bloat |
|---|---|---|
| MCP tool token audit | Yes | Yes, also prompts and resources |
| Clients | Claude Code, Codex, Cursor | Those plus Claude Desktop, Windsurf, VS Code, Gemini CLI |
| Exact tokenizer option, CI budget | No | Yes |
| **Memory audit** | **Yes** | No |
| Instruction files and skills | Yes | No |
| **Automatic fixes and undo** | **Yes** | No (read-only) |

If you only want to measure MCP servers, mcp-bloat covers more clients.

## FAQ

**Can it delete my memories?** It moves them to the archive. `auditmaxxing undo` puts them back.

**Why did my total barely change?** Most likely there is little stale content, or your large costs are in things listed under "What it does not measure".

**Why was a server not turned off?** Too few session logs, it failed to start, it needs sign-in, or it is configured outside the repo (the report tells you where).

## Development

```sh
python3 -m unittest discover -s tests
python3 benchmarks/run.py
```

GitHub topics: `claude-code` `mcp` `cursor` `codex` `agent-skills`
