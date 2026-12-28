"""Build synthetic repos plus a matching fake HOME. Nothing real is read or written."""
import json
import os
import re
import sys
import time
from pathlib import Path

FAKE = Path(__file__).with_name("fake_mcp.py")


def write(path, text, age_days=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if age_days:
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))


def server(prefix, count):
    return {"command": sys.executable, "args": [str(FAKE), prefix, str(count)]}


def skill(name, description, body):
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n"


# name: (manifest files, source files, {memory: (type, hook, body, age in days)})
REPOS = {
    "web-app": (
        {"package.json": json.dumps({"dependencies": {"next": "15", "react": "19"}, "devDependencies": {"vitest": "3"},
                                     "scripts": {"dev": "next dev", "test": "vitest"}}),
         "pnpm-lock.yaml": "lockfileVersion: 9\n"},
        ["app/page.tsx", "app/api/route.ts", "lib/db.ts"],
        {
            "package-manager": ("project", "Package manager", "Use npm to install packages in this repo.", 90),
            "legacy-auth": ("project", "Auth helper", "Sessions are validated in `lib/auth/session.ts`. Run `npm run auth:sync` after edits.", 60),
            "django-admin": ("project", "Admin panel", "The Django admin lives behind the VPN; never expose it publicly.", 80),
            "stop-time": ("project", "Stop time", "For this PR only, stop at midnight and do not push.", 40),
            "api-routes": ("project", "API route shape", "API routes in `app/api/route.ts` return typed errors, never throw. The retired `app/api/old.ts` did throw.", 5),
            "test-runner": ("feedback", "Test runner", "Use vitest for tests and keep `app/page.tsx` free of data fetching.", 3),
            "db-access": ("project", "Database access", "All database reads go through `lib/db.ts` so that queries stay logged and typed.", 2),
            "db-copy": ("project", "Database access again", "All database reads go through `lib/db.ts` so that queries stay logged and typed.", 20),
        }),
    "python-api": (
        {"pyproject.toml": '[project]\nname = "api"\ndependencies = ["fastapi", "sqlalchemy"]\n[project.optional-dependencies]\ndev = ["pytest"]\n',
         "uv.lock": "version = 1\n"},
        ["api/main.py", "api/models.py", "tests/test_main.py"],
        {
            "flask-blueprints": ("project", "Blueprints", "Register every Flask blueprint inside `api/factory.py` before startup.", 100),
            "poetry": ("project", "Installs", "Always use poetry to add dependencies.", 70),
            "tonight": ("project", "Tonight", "Just for today, skip the slow integration tests.", 30),
            "models": ("project", "Models", "SQLAlchemy models stay in `api/models.py`; migrations are reviewed by hand.", 4),
            "tests": ("feedback", "Testing", "Run pytest from the repo root; fixtures live in `tests/test_main.py`.", 2),
        }),
    "monorepo": (
        {"package.json": json.dumps({"dependencies": {"react": "19", "express": "5"}}), "Makefile": "build:\n\techo ok\n"},
        ["web/src/App.tsx", "server/index.js"],
        {
            "deploy": ("project", "Deploy", "Deploy with `make deploy-prod` and then `scripts/smoke.sh`.", 50),
            "vue-store": ("project", "Store", "The Vue store in `web/store/index.ts` holds the cart; Redux was never adopted.", 90),
            "server-entry": ("project", "Server entry", "Server middleware is ordered in `server/index.js`: logging first, then auth.", 6),
        }),
}

CLAUDE_MD = """# Project rules

- Keep changes small and explain what was verified.

## Source layout

{sections}
"""


def build(root, name):
    """Create repo `name` under `root`; return (repo, home)."""
    manifests, sources, memories = REPOS[name]
    repo, home = Path(root).resolve() / name / "repo", Path(root).resolve() / name / "home"
    for path, text in manifests.items():
        write(repo / path, text)
    for path in sources:
        write(repo / path, "// fixture\n")
    folder = sources[0].split("/")[0]
    guide = "".join(f"- Guideline {i} for `{sources[0]}`: keep components small, typed and covered by tests.\n" for i in range(45))
    write(repo / "CLAUDE.md", CLAUDE_MD.format(sections=f"Start in `{folder}`.\n\n## Working in {folder}\n\n{guide}"))

    project = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo))
    index = []
    for key, (kind, hook, body, age) in memories.items():
        write(project / "memory" / f"{key}.md", f"---\nname: {key}\ndescription: {hook}\ntype: {kind}\n---\n\n{body}\n", age)
        index.append(f"- [{hook}]({key}.md) - {body}")
    write(project / "memory" / "MEMORY.md", "\n".join(index) + "\n")

    long = "Use this skill when the user wants a release checklist. " + "It covers changelogs, tags, smoke tests and rollback. " * 8
    write(repo / ".claude" / "skills" / "release" / "SKILL.md", skill("release", long, "Follow the release checklist."))
    write(home / ".claude" / "skills" / "review" / "SKILL.md", skill("review", "Review a diff.", "Read the diff, then report."))
    write(repo / ".claude" / "skills" / "review" / "SKILL.md", skill("review", "Review a diff.", "Read the diff, then report."))

    write(repo / ".mcp.json", json.dumps({"mcpServers": {"records": server("records", 12), "unused": server("unused", 25)}}))
    write(home / ".claude.json", json.dumps({"projects": {str(repo): {"enabledMcpjsonServers": ["records", "unused"]}}}))
    for n in range(6):
        rows = [{"type": "user", "message": {"content": f"fix {sources[0]} and run the tests"}},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "name": "mcp__records__records_0", "input": {"query": "database queries models server"}},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "pytest vitest " + " ".join(sources)}}]}}]
        write(project / f"session{n}.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    return repo, home
