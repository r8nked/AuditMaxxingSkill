"""Find everything an agent loads at startup."""
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

AGENTS = ("claude", "codex", "cursor")
INDEX_LINE_LIMIT = 200           # Claude Code loads the first 200 lines
INDEX_BYTE_LIMIT = 25 * 1024     # or 25KB of MEMORY.md, whichever comes first
SKILL_DESC_CAP = 1536            # Claude Code truncates each listed description here
SKILL_BUDGET = 0.01              # and keeps the whole listing within 1% of the context window


def estimate_tokens(text):
    """Offline estimate (about 4 characters per token). Not a tokenizer."""
    return (len(text) + 3) // 4


def loaded_index(text):
    head = "\n".join(text.splitlines()[:INDEX_LINE_LIMIT])
    return head.encode()[:INDEX_BYTE_LIMIT].decode(errors="ignore")


def skill_tokens(name, description, agents):
    if "claude" in agents:
        description = description[:SKILL_DESC_CAP]
    return estimate_tokens(f"{name}: {description}\n")


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_json(path):
    try:
        data = json.loads(read(path) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def frontmatter(text):
    """Return (dict, body). Handles the flat `key: value` subset agents use."""
    m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?", text, re.S)
    if not m:
        return {}, text
    meta, key = {}, None
    for line in m.group(1).splitlines():
        kv = re.match(r"\s*([\w-]+):\s*(.*)$", line)
        if kv:
            key, value = kv.group(1), kv.group(2).strip().strip("\"'")
            meta[key] = "" if value in (">", "|", ">-", "|-") else value
        elif key and line.startswith((" ", "\t")):
            meta[key] = (meta[key] + " " + line.strip()).strip()
    return meta, text[m.end():]


@dataclass
class Item:
    source: str          # instructions | memory-index | skills | rules | codex-memory | mcp
    name: str
    path: Path
    tokens: int          # loaded at every startup
    agents: tuple
    scope: str = "project"
    meta: dict = field(default_factory=dict)


@dataclass
class Env:
    repo: Path
    home: Path

    @classmethod
    def create(cls, repo, home=None):
        return cls(Path(repo).resolve(), Path(home or os.environ.get("HOME") or Path.home()).resolve())

    @property
    def claude_project(self):
        return self.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.repo))

    @property
    def memory_dir(self):
        return self.claude_project / "memory"

    def scope_of(self, path):
        return "project" if Path(path).is_relative_to(self.repo) else "global"


def _instructions(env):
    found, seen = [], set()

    def add(path, agents, depth=0):
        if not path.is_file():
            return
        for item in found:
            if item.path == path:
                item.agents = tuple(dict.fromkeys(item.agents + agents))
                return
        if path.resolve() in seen:
            return
        seen.add(path.resolve())
        text = read(path)
        found.append(Item("instructions", path.name, path, estimate_tokens(text), agents, env.scope_of(path)))
        if "claude" in agents and depth < 3:
            for ref in re.findall(r"(?m)(?:^|\s)@([\w~./-]+\.md)\b", text):
                target = env.home / ref[2:] if ref.startswith("~/") else path.parent / ref
                add(target, ("claude",), depth + 1)

    repo, home = env.repo, env.home
    own = [repo / "CLAUDE.md", repo / ".claude" / "CLAUDE.md", repo / "CLAUDE.local.md"]
    for path in own + [home / ".claude" / "CLAUDE.md"]:
        add(path, ("claude",))
    # Claude Code falls back to AGENTS.md when the repo has no CLAUDE.md.
    add(repo / "AGENTS.md", ("codex", "cursor") if any(p.is_file() for p in own) else AGENTS)
    add(home / ".codex" / "AGENTS.md", ("codex",))
    return found


def memory_dirs_index(env):
    path = env.memory_dir / "MEMORY.md"
    if not path.is_file():
        return []
    loaded = loaded_index(read(path))
    return [Item("memory-index", "MEMORY.md", path, estimate_tokens(loaded), ("claude",), "project")]


def _skills(env):
    items = []
    roots = [(env.repo / ".claude" / "skills", ("claude",)), (env.home / ".claude" / "skills", ("claude",)),
             (env.repo / ".codex" / "skills", ("codex",)), (env.home / ".codex" / "skills", ("codex",))]
    done = set()
    for root, agents in roots:
        if not root.is_dir() or root.resolve() in done:
            continue
        done.add(root.resolve())
        for skill in sorted(root.glob("*/SKILL.md")):
            meta, body = frontmatter(read(skill))
            name = meta.get("name") or skill.parent.name
            desc = meta.get("description", "")
            items.append(Item("skills", name, skill, skill_tokens(name, desc, agents), agents,
                              env.scope_of(skill), {"description": desc, "body": body.strip()}))
    return items


def _rules(env):
    items = []
    for path in sorted((env.repo / ".cursor" / "rules").rglob("*.md*")):
        meta, body = frontmatter(read(path))
        always = meta.get("alwaysApply", "").lower() == "true"
        loaded = body if always else meta.get("description", "")
        items.append(Item("rules", path.stem, path, estimate_tokens(loaded), ("cursor",), "project",
                          {"always": always, "body": body}))
    return items


def _codex_memories(env):
    items = []
    summary = env.home / ".codex" / "memories" / "memory_summary.md"
    if summary.is_file():
        items.append(Item("codex-memory", summary.name, summary, estimate_tokens(read(summary)), ("codex",), "global"))
    return items


def codex_memory_rows(env):
    """Codex's internal memory database, opened read-only. Audited, never edited."""
    db = env.home / ".codex" / "memories_1.sqlite"
    if not db.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = con.execute("SELECT thread_id, raw_memory, generated_at FROM stage1_outputs").fetchall()
        con.close()
        return rows
    except sqlite3.Error:
        return []


def scan(env):
    return (_instructions(env) + memory_dirs_index(env) + _skills(env) + _rules(env)
            + _codex_memories(env))


def totals(items, agent):
    out = {}
    for item in items:
        if agent in item.agents:
            out[item.source] = out.get(item.source, 0) + item.tokens
    return out
