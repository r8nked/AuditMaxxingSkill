"""Command line entry point."""
import argparse
import hashlib
import json
import sys

from . import __version__, fix, mcp, memory, profile, report, scan
from .scan import AGENTS, Env, read, read_json


def audit(env, args, memory_only=False):
    items = scan.scan(env)
    prof = profile.build(env)
    mems = memory.load(env, fix.pins(env))
    memory.score(mems, env, prof, [read(i.path) for i in items if i.source == "instructions"])
    servers = []
    if not memory_only:
        servers = mcp.probe(mcp.discover(env), env, start=not args.no_start, start_project=args.start_project_servers)
    plan = fix.build_plan(env, items, mems, servers, prof, memory_only=memory_only,
                          include_global=args.include_global, upfront=args.mcp_upfront)
    summary = report.summarize(items, mems, servers, plan, args.agent, args.mcp_upfront, args.context_window)
    return mems, servers, plan, summary


def fingerprint(env):
    """Changes when anything the agents load changes."""
    paths = [i.path for i in scan.scan(env)] + [s.path for s in mcp.discover(env) if s.path.name != ".claude.json"]
    paths += sorted(env.memory_dir.glob("*.md"))
    digest = hashlib.sha256()
    for path in sorted(set(paths)):
        digest.update(str(path).encode() + read(path).encode())
    digest.update(json.dumps([s.config for s in mcp.discover(env)], sort_keys=True, default=str).encode())
    return digest.hexdigest()


def _save_preset(env, plan):
    path = fix.state_dir(env) / "preset.json"
    preset = read_json(path)
    preset.setdefault("settings", fix.settings(env))
    preset.setdefault("pins", [])
    preset["last_changes"] = [f"{a.kind}: {a.target}" for a in plan.actions]
    path.write_text(json.dumps(preset, indent=2) + "\n")


def run(env, args, memory_only):
    fix.state_dir_check(env)
    mems, servers, plan, summary = audit(env, args, memory_only)
    if not args.quiet:
        print(report.terminal(summary, mems, servers, plan, args.mcp_upfront))
    if not plan.changes:
        fix.save_repo_state(env, fingerprint=fingerprint(env))
        if not args.quiet:
            print("\nNothing to change.")
        return 0
    auto = fix.repo_state(env).get("auto", False)
    if args.dry_run:
        print("\nPreview only. Nothing was changed.")
        return 0
    if not (args.yes or auto):
        if not sys.stdin.isatty():
            print("\nPreview only. Rerun with --yes to apply.")
            return 0
        if input("\nApply these changes? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 0
    backup = fix.apply(plan)
    _save_preset(env, plan)
    report.record(env, summary)
    page = fix.state_dir(env) / "dashboard.html"
    page.write_text(report.dashboard(summary, plan.archive))
    fix.save_repo_state(env, reviewed=True, fingerprint=fingerprint(env))
    if not args.quiet:
        print(f"\nApplied. Backup: {backup}\nDashboard: {page}\nUndo with: auditmaxxing undo")
    return 0


def parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".", help="project folder (default: current)")
    common.add_argument("--agent", choices=AGENTS, default="claude", help="whose startup total to report")
    common.add_argument("--no-start", action="store_true", help="do not start any MCP server")
    common.add_argument("--start-project-servers", action="store_true",
                        help="also start unapproved servers from the repo's configs (runs their commands)")
    common.add_argument("--mcp-upfront", action="store_true", help="count full tool schemas (tool search off)")
    common.add_argument("--context-window", type=int, default=200000,
                        help="model context size, which sets Claude Code's skill listing budget (default 200000)")
    common.add_argument("--include-global", action="store_true", help="also edit skills under your home folder")
    common.add_argument("--yes", action="store_true", help="apply without asking")
    common.add_argument("--dry-run", action="store_true", help="preview only")
    common.add_argument("--quiet", action="store_true")
    common.add_argument("--json", action="store_true", help="scan: print the summary as JSON")
    common.add_argument("--dashboard", action="store_true", help="scan: also write the HTML report")
    common.add_argument("--force", action="store_true", help="undo: overwrite files edited since")
    p = argparse.ArgumentParser(prog="auditmaxxing", parents=[common],
                                description="Trim what Claude Code, Codex and Cursor load at startup.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("command", nargs="?", default="fix",
                   choices=["fix", "scan", "memory", "undo", "pin", "unpin", "auto", "reapply"])
    p.add_argument("value", nargs="?", help="memory file for pin/unpin, on/off for auto")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    env = Env.create(args.repo)
    if not env.repo.is_dir():
        raise SystemExit(f"Not a folder: {env.repo}")
    if args.command == "scan":
        mems, servers, plan, summary = audit(env, args)
        print(json.dumps(summary, indent=2) if args.json else report.terminal(summary, mems, servers, plan, args.mcp_upfront))
        if args.dashboard:
            page = fix.state_dir(env) / "dashboard.html"
            page.write_text(report.dashboard(summary, plan.archive))
            print(f"\nDashboard: {page}", file=sys.stderr)
        return 0
    if args.command == "undo":
        backup, count = fix.undo(env, args.force)
        # Do not let full auto immediately redo what was just undone.
        fix.save_repo_state(env, auto=False)
        print(f"Restored {count} files from {backup}. Full auto is off.")
        return 0
    if args.command in ("pin", "unpin"):
        if not args.value:
            raise SystemExit("Usage: auditmaxxing pin <memory-file.md>")
        path = fix.state_dir(env) / "preset.json"
        preset = read_json(path)
        current = set(preset.get("pins", []))
        current.add(args.value) if args.command == "pin" else current.discard(args.value)
        preset["pins"] = sorted(current)
        path.write_text(json.dumps(preset, indent=2) + "\n")
        print(f"Pinned: {', '.join(preset['pins']) or 'none'}")
        return 0
    if args.command == "auto":
        if args.value not in ("on", "off"):
            raise SystemExit("Usage: auditmaxxing auto on|off")
        if args.value == "on" and not fix.repo_state(env).get("reviewed"):
            raise SystemExit("Run `auditmaxxing` once and approve the preview before turning on full auto.")
        fix.save_repo_state(env, auto=args.value == "on")
        print(f"Full auto {args.value} for {env.repo}")
        return 0
    if args.command == "reapply":
        state = fix.repo_state(env)
        if not state.get("auto") or state.get("fingerprint") == fingerprint(env):
            return 0
    return run(env, args, memory_only=args.command == "memory")
