"""Profile what the project actually uses: dependencies, files, scripts, session logs."""
import json
import os
import re
import sqlite3
import tomllib
from collections import Counter
from dataclasses import dataclass, field

from .scan import read, read_json

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next",
             "target", "Pods", "DerivedData", ".build", ".auditmaxxing"}
MAX_FILES = 40000
MAX_SESSIONS = 30


@dataclass
class Profile:
    files: set = field(default_factory=set)      # repo-relative paths, files and dirs
    names: set = field(default_factory=set)      # basenames
    deps: set = field(default_factory=set)
    scripts: set = field(default_factory=set)
    make_targets: set = field(default_factory=set)
    manifests: list = field(default_factory=list)
    languages: Counter = field(default_factory=Counter)
    sessions: int = 0
    agent_sessions: Counter = field(default_factory=Counter)
    session_text: str = ""                       # what the user typed and tools were given
    tool_calls: Counter = field(default_factory=Counter)
    truncated: bool = False


def _toml(path):
    try:
        return tomllib.loads(read(path))
    except tomllib.TOMLDecodeError:
        return {}


def _requirement_name(spec):
    m = re.match(r"\s*([A-Za-z0-9_.\-]+)", spec)
    return m.group(1).lower() if m else ""


def _manifest(p, path):
    name = path.name
    before = len(p.manifests)
    if name == "package.json":
        data = read_json(path)
        for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            p.deps.update(k.lower() for k in data.get(key, {}))
        p.scripts.update(data.get("scripts", {}))
        p.manifests.append(name)
    elif name == "pyproject.toml":
        data = _toml(path)
        project = data.get("project", {})
        specs = list(project.get("dependencies", []))
        for group in project.get("optional-dependencies", {}).values():
            specs += group
        specs += list(data.get("tool", {}).get("poetry", {}).get("dependencies", {}))
        p.deps.update(filter(None, map(_requirement_name, specs)))
        p.scripts.update(project.get("scripts", {}))
        p.manifests.append(name)
    elif name.startswith("requirements") and name.endswith(".txt"):
        p.deps.update(filter(None, (_requirement_name(l) for l in read(path).splitlines()
                                    if not l.startswith(("#", "-")))))
        p.manifests.append(name)
    elif name in ("go.mod", "Cargo.toml", "Gemfile", "Package.swift", "composer.json", "pom.xml", "build.gradle"):
        p.deps.update(t.lower() for t in re.findall(r"[A-Za-z][\w\-./]{2,}", read(path)))
        p.manifests.append(name)
    elif name == "Makefile":
        p.make_targets.update(re.findall(r"(?m)^([\w.-]+)\s*:(?!=)", read(path)))
    return len(p.manifests) > before


def profile_files(env):
    p = Profile()
    count = 0
    for root, dirs, files in os.walk(env.repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        rel = os.path.relpath(root, env.repo)
        prefix = "" if rel == "." else rel + "/"
        for d in dirs:
            p.files.add(prefix + d)
            p.names.add(d)
        for f in files:
            count += 1
            p.files.add(prefix + f)
            p.names.add(f)
            suffix = os.path.splitext(f)[1]
            if suffix:
                p.languages[suffix] += 1
            if prefix.count("/") <= 3:
                _manifest(p, env.repo / prefix / f)
        if count > MAX_FILES:
            p.truncated = True
            break
    return p


def _claude_sessions(env):
    logs = sorted(env.claude_project.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
    for log in logs[:MAX_SESSIONS]:
        texts, calls = [], []
        lines = read(log).splitlines()
        for sidechain in sorted(log.with_suffix("").rglob("*.jsonl")):   # subagents of this session
            lines += read(sidechain).splitlines()
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isMeta") or row.get("isCompactSummary"):
                continue
            message = row.get("message")
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if row.get("type") == "user" and isinstance(content, str):
                texts.append(content)
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    calls.append(block.get("name", ""))
                    given = json.dumps(block.get("input", {}))
                    # Reading a memory is upkeep, not evidence the project uses it.
                    if "/memory/" not in given:
                        texts.append(given)
                elif block.get("type") == "text" and row.get("type") == "user":
                    texts.append(block.get("text", ""))
        yield texts, calls


def _codex_sessions(env):
    db = env.home / ".codex" / "state_5.sqlite"
    if not db.is_file():
        return
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = con.execute("SELECT rollout_path FROM threads WHERE cwd = ? ORDER BY updated_at DESC LIMIT ?",
                           (str(env.repo), MAX_SESSIONS)).fetchall()
        con.close()
    except sqlite3.Error:
        return
    for (path,) in rows:
        texts, calls = [], []
        for line in read(path).splitlines():
            try:
                payload = json.loads(line).get("payload", {})
            except (ValueError, AttributeError):
                continue
            kind = payload.get("type")
            if kind in ("function_call", "custom_tool_call"):
                name = payload.get("name", "")
                namespace = payload.get("namespace")
                calls.append(f"{namespace}__{name}" if namespace else name)
                texts.append(str(payload.get("arguments") or payload.get("input") or ""))
            elif kind == "user_message":
                texts.append(str(payload.get("message", "")))
        if texts or calls:
            yield texts, calls


def _cursor_sessions(env):
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(env.repo)).strip("-")
    base = env.home / ".cursor" / "projects" / slug / "agent-transcripts"
    for log in sorted(base.rglob("*.jsonl"))[:MAX_SESSIONS]:
        text = read(log)
        yield [text], re.findall(r'"name"\s*:\s*"(mcp_[\w-]+)"', text)


def build(env):
    p = profile_files(env)
    chunks = []
    for agent, source in (("claude", _claude_sessions), ("codex", _codex_sessions), ("cursor", _cursor_sessions)):
        for texts, calls in source(env):
            p.sessions += 1
            p.agent_sessions[agent] += 1
            chunks += texts
            p.tool_calls.update(calls)
    p.session_text = "\n".join(chunks).lower()
    return p
