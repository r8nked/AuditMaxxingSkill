"""Plan every change as final file contents, then apply with backup, archive and undo."""
import datetime
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import mcp, memory
from .scan import estimate_tokens, frontmatter, loaded_index, read, read_json, skill_tokens

DEFAULTS = {"min_sessions": 5, "description_limit": 300, "split_above_tokens": 800}


@dataclass
class Action:
    kind: str
    target: str
    reason: str
    saved: int = 0               # startup tokens
    source: str = ""
    agents: tuple = ("claude",)


@dataclass
class Plan:
    env: object
    changes: dict = field(default_factory=dict)   # Path -> new text, or None to remove
    actions: list = field(default_factory=list)
    archive: list = field(default_factory=list)   # {title, source, reason, score, content}
    notes: list = field(default_factory=list)     # suggestions AuditMaxxing will not apply itself

    def current(self, path):
        if path in self.changes:
            return self.changes[path] or ""
        return read(path)

    def saved(self, agent):
        out = {}
        for action in self.actions:
            if agent in action.agents:
                out[action.source] = out.get(action.source, 0) + action.saved
        return out


def settings(env):
    merged = dict(DEFAULTS)
    merged.update(read_json(env.repo / ".auditmaxxing" / "preset.json").get("settings", {}))
    return merged


def pins(env):
    return set(read_json(env.repo / ".auditmaxxing" / "preset.json").get("pins", []))


def _safe(env, path):
    """Never write through a symlink, and never rewrite a file that is not clean UTF-8."""
    if any(p.is_symlink() for p in [path, *path.parents] if p not in env.repo.parents and p not in env.home.parents):
        return False
    if path.suffix in (".md", ".mdc", ".json", ".toml") and path.is_file():
        try:
            path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            return False
    return True


def _hides_agents_md(dest):
    """A new CLAUDE.md stops Claude Code reading the AGENTS.md beside it."""
    return not dest.is_file() and (dest.parent / "AGENTS.md").is_file()


def _folder_for(env, refs):
    """The one subfolder every referenced path lives in, or None."""
    if not refs:
        return None
    dirs = [r if (env.repo / r).is_dir() else os.path.dirname(r) for r in refs]
    if not all(dirs):
        return None
    common = os.path.commonpath(dirs)
    if not common or common.split("/")[0].startswith(".") or not (env.repo / common).is_dir():
        return None
    return common


def _append(plan, path, block):
    old = plan.current(path)
    plan.changes[path] = (old.rstrip() + "\n\n" if old.strip() else "") + block.strip() + "\n"


def _loaded_tokens(text):
    return estimate_tokens(loaded_index(text))


def _edit_index(plan, mem, shorten):
    index = plan.env.memory_dir / "MEMORY.md"
    old = plan.current(index)
    if not old or not _safe(plan.env, index):
        return 0
    lines = []
    for line in old.splitlines():
        if f"]({mem.path.name})" in line:
            if not shorten:
                continue
            if len(line) > 120:   # cut only between sentences, never mid-thought
                first = re.match(r"(.*?\]\([^)]*\).{15,}?[.!?])(?=\s|$)", line)
                line = first.group(1) if first else line
        lines.append(line)
    new = "\n".join(lines) + "\n" if lines else ""
    if new == old:
        return 0
    plan.changes[index] = new
    return _loaded_tokens(old) - _loaded_tokens(new)


def plan_memories(plan, memories):
    env = plan.env
    for mem in memories:
        action = mem.action
        if action in ("keep", "pinned"):
            continue
        why = "; ".join(mem.reasons)
        if not mem.editable:
            plan.notes.append(f"{mem.title} scored {mem.score} ({why}). Codex owns this database, so remove it from Codex.")
            continue
        if not _safe(env, mem.path):
            continue
        original = read(mem.path)
        entry = {"title": mem.title, "source": str(mem.path), "reason": why, "score": mem.score, "content": original}
        if action == "archive":
            plan.changes[mem.path] = None
            plan.archive.append(entry)
            plan.actions.append(Action("archive memory", mem.title, why, _edit_index(plan, mem, False), "memory-index"))
            continue
        kept = memory.without_stale(mem)
        folder = _folder_for(env, mem.refs)
        dest = env.repo / folder / "CLAUDE.md" if folder else None
        if folder and kept and _safe(env, dest) and not _hides_agents_md(dest):
            _append(plan, dest, f"## {mem.title}\n\n{kept}")
            plan.changes[mem.path] = None
            plan.archive.append(dict(entry, reason=f"moved to {folder}/CLAUDE.md; {why}"))
            plan.actions.append(Action("move memory", f"{mem.title} -> {folder}/CLAUDE.md", why,
                                       _edit_index(plan, mem, False), "memory-index"))
            continue
        saved = _edit_index(plan, mem, True)
        if kept and kept != mem.body:
            head = re.match(r"\A---\r?\n.*?\r?\n---\r?\n", original, re.S)
            plan.changes[mem.path] = (head.group(0) + "\n" if head else "") + kept + "\n"
            plan.archive.append(dict(entry, reason=f"shortened; {why}"))
        if saved or mem.path in plan.changes:
            plan.actions.append(Action("shorten memory", mem.title, why, saved, "memory-index"))
        else:
            plan.notes.append(f"{mem.title} scored {mem.score} ({why}) but has no safe automatic shortening.")


def _sections(text):
    """Split on level-2 headings, ignoring headings inside code fences."""
    parts, fenced = [[]], False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if line.startswith("## ") and not fenced:
            parts.append([])
        parts[-1].append(line)
    return ["".join(p) for p in parts]


def plan_instructions(plan, items, limit):
    env = plan.env
    for item in items:
        # Only CLAUDE.md files: a nested AGENTS.md is not reliably loaded on demand by every agent.
        if item.source != "instructions" or item.scope != "project" or item.tokens <= limit or not _safe(env, item.path) \
                or item.name != "CLAUDE.md":
            continue
        if item.path.parent not in (env.repo, env.repo / ".claude"):
            continue
        parts = _sections(plan.current(item.path))
        kept = [parts[0]]
        for section in parts[1:]:
            refs, broken = [], False
            for line in section.splitlines():
                for ref in memory._path_refs(line):
                    clean = ref.removeprefix("./").rstrip("/")
                    if (env.repo / clean).exists():
                        refs.append(clean)
                    else:
                        broken = True
            folder = None if broken or memory.PIN_MARK in section else _folder_for(env, refs)
            dest = env.repo / folder / item.path.name if folder else None
            if not folder or not _safe(env, dest) or _hides_agents_md(dest):
                kept.append(section)
                continue
            _append(plan, dest, section)
            title = section.splitlines()[0].lstrip("# ")
            plan.actions.append(Action("split instructions", f"{item.name} '{title}' -> {folder}/{item.path.name}",
                                       f"only concerns {folder}/", estimate_tokens(section), "instructions", item.agents))
        if len(kept) != len(parts):
            plan.changes[item.path] = "".join(kept).rstrip() + "\n"


def plan_rules(plan, items):
    env = plan.env
    for item in items:
        if item.source != "rules" or not item.meta["always"] or not _safe(env, item.path):
            continue
        body = item.meta["body"]
        if memory.PIN_MARK in body:
            continue
        refs = [r.removeprefix("./").rstrip("/") for l in body.splitlines() for r in memory._path_refs(l)]
        folder = _folder_for(env, refs) if refs and all((env.repo / r).exists() for r in refs) else None
        if not folder:
            continue
        text = plan.current(item.path)
        head = re.match(r"\A---\r?\n(.*?)\r?\n---", text, re.S)
        lines = [l for l in head.group(1).splitlines() if not l.startswith(("alwaysApply:", "globs:"))]
        lines += [f"globs: {folder}/**", "alwaysApply: false"]
        plan.changes[item.path] = "---\n" + "\n".join(lines) + text[head.end(1):]
        saved = item.tokens - estimate_tokens(frontmatter(text)[0].get("description", ""))
        plan.actions.append(Action("scope rule", f"{item.name} -> {folder}/**", f"only concerns {folder}/",
                                   saved, "rules", item.agents))


def _shorten(description, limit):
    if len(description) <= limit:
        return description
    cut = description[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return cut[:end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0].rstrip(",;:") + "..."


def _identity(item):
    return item.agents, item.name, item.meta["description"], item.meta["body"]


def _contents(folder):
    return {str(f.relative_to(folder)): f.read_bytes() for f in folder.rglob("*") if f.is_file()}


def plan_skills(plan, items, limit, include_global):
    env = plan.env
    skills = sorted((i for i in items if i.source == "skills"), key=lambda i: i.scope == "project")  # global first
    seen = {}
    for item in skills:
        if item.scope != "project" and not include_global:
            if len(item.meta["description"]) > limit:
                plan.notes.append(f"skill {item.name} (global) has a long description; rerun with --include-global.")
            seen.setdefault(_identity(item), item)
            continue
        folder = item.path.parent
        if not _safe(env, folder) or memory.PIN_MARK in read(item.path):
            continue
        twin = seen.setdefault(_identity(item), item)
        if twin is not item:
            files = [f for f in folder.rglob("*") if f.is_file() or f.is_symlink()]
            if any(f.is_symlink() for f in files) or _contents(folder) != _contents(twin.path.parent):
                continue   # scripts or references differ, so it is not a copy
            for f in files:
                plan.changes[f] = None
            plan.archive.append({"title": item.name, "source": str(folder), "score": None,
                                 "reason": f"duplicate of skill at {twin.path.parent}", "content": read(item.path)})
            plan.actions.append(Action("archive duplicate skill", item.name, f"same as {twin.path.parent}",
                                       item.tokens, "skills", item.agents))
            continue
        short = _shorten(item.meta["description"], limit)
        if short == item.meta["description"]:
            continue
        text = read(item.path)
        head = re.match(r"\A---\r?\n.*?\r?\n---", text, re.S)
        block, n = re.subn(r"(?m)^description:.*(\r?\n[ \t]+.*)*", lambda _: "description: " + json.dumps(short, ensure_ascii=False),
                           head.group(0), count=1)
        if n:
            plan.changes[item.path] = block + text[head.end():]
            plan.actions.append(Action("shorten skill description", item.name,
                                       f"{len(item.meta['description'])} -> {len(short)} characters",
                                       item.tokens - skill_tokens(item.name, short, item.agents), "skills", item.agents))


def plan_mcp(plan, servers, profile, min_sessions, upfront):
    env = plan.env
    local_path = env.repo / ".claude" / "settings.local.json"
    local = read_json(local_path)
    local_broken = not _safe(env, local_path) or (local_path.is_file() and read(local_path).strip() and not local)
    off, deny = [], []
    for server in servers:
        if server.disabled or server.status != "ok" or not server.tools:
            continue
        seen = profile.agent_sessions[server.agent]
        calls = mcp.calls_for(server, profile)
        if seen < min_sessions:
            plan.notes.append(f"MCP {server.name} ({server.agent}): only {seen} session logs, need {min_sessions} before turning it off.")
            continue
        if calls:
            unused = [t for t in server.tools if t["name"] not in calls]
            if server.agent == "claude" and unused and not local_broken:
                deny += [server.rule(t["name"]) for t in unused]
                plan.actions.append(Action("deny unused tools", f"{server.name}: {len(unused)} of {len(server.tools)}",
                                           f"not called in {seen} sessions",
                                           sum(t["full" if upfront else "deferred"] for t in unused), "mcp"))
            continue
        saved, reason = server.tokens(upfront), f"never called in {seen} sessions"
        action = Action("turn off MCP server", f"{server.name} ({server.agent})", reason, saved, "mcp", (server.agent,))
        if server.path == env.repo / ".mcp.json" and not local_broken:
            off.append(server.name)
        elif server.agent == "cursor" and server.scope == "project" and _safe(env, server.path):
            data = json.loads(plan.current(server.path))
            entry = data["mcpServers"].pop(server.name)
            plan.changes[server.path] = json.dumps(data, indent=2) + "\n"
            plan.archive.append({"title": server.name, "source": str(server.path), "reason": reason, "score": None,
                                 "content": json.dumps(entry, indent=2)})
        elif server.agent == "codex" and server.scope == "project" and _safe(env, server.path):
            text, n = re.subn(rf'(?m)^(\[mcp_servers\.("?){re.escape(server.name)}\2\][ \t]*)$', r"\1\nenabled = false",
                              plan.current(server.path))
            if not n or re.search(r"(?m)^enabled\s*=\s*true", text):
                plan.notes.append(f"MCP {server.name} (codex) is {reason}; set enabled = false in {server.path}.")
                continue
            plan.changes[server.path] = text
        else:
            plan.notes.append(f"MCP {server.name} ({server.agent}) is {reason}. It is configured outside this repo "
                              f"({server.path}); turn it off there.")
            continue
        plan.actions.append(action)
    if off or deny:
        if off:
            local["disabledMcpjsonServers"] = sorted(set(local.get("disabledMcpjsonServers", [])) | set(off))
        if deny:
            rules = local.setdefault("permissions", {})
            rules["deny"] = sorted(set(rules.get("deny", [])) | set(deny))
        plan.changes[local_path] = json.dumps(local, indent=2) + "\n"


def build_plan(env, items, memories, servers, profile, *, memory_only=False, include_global=False, upfront=False):
    plan = Plan(env)
    config = settings(env)
    plan_memories(plan, memories)
    if not memory_only:
        plan_instructions(plan, items, config["split_above_tokens"])
        plan_rules(plan, items)
        plan_skills(plan, items, config["description_limit"], include_global)
        plan_mcp(plan, servers, profile, config["min_sessions"], upfront)
    return plan


# ---------- apply / undo ----------

def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _home_state(env):
    path = env.home / ".auditmaxxing" / "state.json"
    return path, read_json(path)


def repo_state(env):
    return _home_state(env)[1].get(str(env.repo), {})


def save_repo_state(env, **values):
    path, data = _home_state(env)
    data.setdefault(str(env.repo), {}).update(values)
    _private_write(path, json.dumps(data, indent=2).encode())


def _trust(env, manifest):
    """Remember, outside the repo, that we wrote this manifest."""
    known = repo_state(env).get("backups", {})
    known[manifest.parent.name] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    save_repo_state(env, backups=known)


def _private_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _new_dir(base):
    stamp = datetime.date.today().isoformat()
    base.mkdir(parents=True, exist_ok=True)
    n = 1
    while (base / (stamp if n == 1 else f"{stamp}.{n}")).exists():
        n += 1
    out = base / (stamp if n == 1 else f"{stamp}.{n}")
    out.mkdir()
    return out


def state_dir_check(env):
    """A repo could ship these as links that point somewhere else."""
    path = env.repo / ".auditmaxxing"
    for part in (path, path / "backup", path / "archive", path / "preset.json", path / "dashboard.html",
                 path / ".gitignore", env.repo / "auditmaxxing.json"):
        if part.is_symlink():
            raise SystemExit(f"Refusing to run: {part} is a symlink.")


def state_dir(env):
    state_dir_check(env)
    path = env.repo / ".auditmaxxing"
    path.mkdir(exist_ok=True)
    ignore = path / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n")   # backups and archives can hold private memories
    return path


def apply(plan):
    """Back up everything first, then write. Returns the backup folder."""
    if not plan.changes:
        return None
    env = plan.env
    for path in plan.changes:
        if not _safe(env, path) or not (path.is_relative_to(env.repo) or path.is_relative_to(env.home)):
            raise SystemExit(f"Refusing to write through a link or outside the project: {path}")
    state = state_dir(env)
    backup = _new_dir(state / "backup")
    entries, outputs = [], {}
    for i, (path, new) in enumerate(plan.changes.items()):
        saved = None
        if path.is_file():
            saved = f"files/{i}"
            original = path.read_bytes()
            _private_write(backup / saved, original)
        data = None
        if new is not None:
            crlf = saved and b"\r\n" in original
            data = (new.replace("\r\n", "\n").replace("\n", "\r\n") if crlf else new).encode()
        outputs[path] = data
        entries.append({"path": str(path), "backup": saved, "mode": path.stat().st_mode & 0o777 if saved else None,
                        "backup_sha": hashlib.sha256(original).hexdigest() if saved else None,
                        "after": None if data is None else hashlib.sha256(data).hexdigest()})
    manifest = backup / "manifest.json"
    _private_write(manifest, json.dumps({"changes": entries}, indent=2).encode())
    _trust(env, manifest)
    removed = [path for path, data in outputs.items() if data is None and path.is_file()]
    if plan.archive or removed:
        archive = _new_dir(state / "archive")
        _private_write(archive / "archive.json", json.dumps(plan.archive, indent=2).encode())
        for i, path in enumerate(removed):   # keep a copy of everything removed, binaries included
            _private_write(archive / "removed" / str(i) / path.name, path.read_bytes())
    for path, data in outputs.items():
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    for path, new in plan.changes.items():   # drop skill folders that are now empty
        if new is None and ".claude/skills/" in str(path) or new is None and ".codex/skills/" in str(path):
            for parent in path.parents:
                if parent.name == "skills" or not parent.is_dir() or any(parent.iterdir()):
                    break
                parent.rmdir()
    return backup


def _order(folder):
    date, _, n = folder.name.partition(".")
    return date, int(n or 1)


def undo(env, force=False):
    """Restore the newest backup that has not been restored yet."""
    base = env.repo / ".auditmaxxing" / "backup"
    for backup in sorted(base.iterdir() if base.is_dir() else [], key=_order, reverse=True):
        manifest = read_json(backup / "manifest.json")
        if manifest and not manifest.get("restored"):
            break
    else:
        raise SystemExit("Nothing to undo.")
    known = repo_state(env).get("backups", {}).get(backup.name)
    if known != _sha(backup / "manifest.json"):
        raise SystemExit(f"Refusing to restore {backup}: this machine did not write it, or it was altered.")
    allowed = [env.repo, env.memory_dir, env.home / ".claude" / "skills", env.home / ".codex" / "skills"]
    changed = []
    for entry in manifest["changes"]:
        path = Path(os.path.normpath(entry["path"]))
        # The manifest lives in the repo, so do not trust it to name arbitrary files.
        if not any(path.is_relative_to(root) for root in allowed) or not _safe(env, path) or ".git" in path.parts:
            raise SystemExit(f"Refusing to restore outside AuditMaxxing's scope: {path}")
        if entry["backup"] and not re.fullmatch(r"files/\d+", entry["backup"]):
            raise SystemExit("Backup manifest is malformed.")
        if entry["backup"] and _sha(backup / entry["backup"]) != entry["backup_sha"]:
            raise SystemExit(f"Refusing to restore: the saved copy of {path} was altered.")
        if _sha(path) != entry["after"]:
            changed.append(str(path))
    if changed and not force:
        raise SystemExit("These files changed after AuditMaxxing wrote them:\n  " + "\n  ".join(changed)
                         + "\nRun `auditmaxxing undo --force` to overwrite them.")
    for entry in manifest["changes"]:
        path = Path(entry["path"])
        if entry["backup"]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((backup / entry["backup"]).read_bytes())
            path.chmod(entry["mode"])
        else:
            path.unlink(missing_ok=True)
    manifest["restored"] = True
    _private_write(backup / "manifest.json", json.dumps(manifest, indent=2).encode())
    _trust(env, backup / "manifest.json")
    return backup, len(manifest["changes"])
