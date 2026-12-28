"""Stress test: a heavily bloated skills folder and MCP setup, measured before and after."""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import fixtures

ROOT = Path(__file__).resolve().parent.parent
SERVERS, TOOLS, USED_SERVERS, USED_TOOLS = 12, 30, 3, 4
OWN, COPIES, GLOBAL = 60, 20, 40


def long_description(i):
    return (f"Use this skill for workflow {i}. " + "It also triggers on related requests, edge cases, synonyms, "
            "follow-up questions and anything that might plausibly need this workflow. " * 7).strip()


def build(tmp):
    repo, home = Path(tmp).resolve() / "repo", Path(tmp).resolve() / "home"
    fixtures.write(repo / "package.json", "{}")
    fixtures.write(repo / "src" / "index.js", "// fixture\n")

    def add(base, name, i):
        desc = long_description(i)
        if i % 3 == 0:   # a third use a multi-line YAML block
            desc = ">\n  " + desc.replace(". ", ".\n  ")
        fixtures.write(base / ".claude" / "skills" / name / "SKILL.md",
                       fixtures.skill(name, desc, f"Steps for workflow {i}."))

    for i in range(GLOBAL):
        add(home, f"global-{i}", i)
    for i in range(COPIES):      # project copies of global skills
        add(repo, f"global-{i}", i)
    for i in range(OWN):
        add(repo, f"project-{i}", 1000 + i)

    names = [f"server{i}" for i in range(SERVERS)]
    fixtures.write(repo / ".mcp.json", json.dumps({"mcpServers": {n: fixtures.server(n, TOOLS) for n in names}}))
    fixtures.write(home / ".claude.json", json.dumps({"projects": {str(repo): {"enabledMcpjsonServers": names}}}))
    project = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo))
    calls = [{"type": "tool_use", "name": f"mcp__server{s}__server{s}_{t}", "input": {}}
             for s in range(USED_SERVERS) for t in range(USED_TOOLS)]
    for n in range(6):
        fixtures.write(project / f"session{n}.jsonl",
                       json.dumps({"type": "assistant", "message": {"content": calls}}) + "\n")
    return repo, home


def cli(repo, home, *args):
    return subprocess.run([sys.executable, str(ROOT / "bin" / "auditmaxxing"), *args, "--repo", str(repo)],
                          capture_output=True, text=True, check=True, env=dict(os.environ, HOME=str(home))).stdout


def snapshot(*roots):
    return {str(p): p.read_bytes() for r in roots for p in r.rglob("*")
            if p.is_file() and ".auditmaxxing" not in p.parts and p.name != "auditmaxxing.json"}


def check(repo, home):
    """The trimmed setup must still be usable."""
    for path in [*repo.glob(".claude/skills/*/SKILL.md"), *home.glob(".claude/skills/*/SKILL.md")]:
        assert re.match(r"\A---\nname: [\w-]+\ndescription: \S.*\n---\n", path.read_text()) or \
            "description: >" in path.read_text(), f"broken frontmatter: {path}"
    local = json.loads((repo / ".claude" / "settings.local.json").read_text())
    denied = set(local["permissions"]["deny"])
    for s in range(USED_SERVERS):
        assert f"server{s}" not in local["disabledMcpjsonServers"], "turned off a used server"
        assert not any(f"mcp__server{s}__server{s}_{t}" in denied for t in range(USED_TOOLS)), "denied a used tool"


def main():
    print(f"{OWN + COPIES} project skills ({COPIES} duplicates), {GLOBAL} global skills, "
          f"{SERVERS} MCP servers x {TOOLS} tools ({USED_SERVERS} servers used, {USED_TOOLS} tools each)\n")
    for label, flags in (("default (tool search on)", []), ("default + --include-global", ["--include-global"]),
                         ("MCP upfront", ["--mcp-upfront"]),
                         ("MCP upfront + --include-global", ["--mcp-upfront", "--include-global"])):
        with tempfile.TemporaryDirectory() as tmp:
            repo, home = build(tmp)
            original = snapshot(repo, home)
            before = json.loads(cli(repo, home, "scan", "--json", *flags))
            cli(repo, home, "--yes", "--quiet", *flags)
            check(repo, home)
            after = json.loads(cli(repo, home, "scan", "--json", *flags))
            assert "Nothing to change" in cli(repo, home, "--yes", *flags), "second run still changes things"
            cli(repo, home, "undo")
            assert snapshot(repo, home) == original, "undo did not restore everything"
        print(label)
        for key in before["by_source"]:
            was, now = before["by_source"][key]["before"], after["by_source"].get(key, {}).get("before", 0)
            print(f"  {key:<14}{was:>8,} -> {now:>7,}")
        b, a = before["before"], after["before"]
        print(f"  {'TOTAL':<14}{b:>8,} -> {a:>7,}   {100 * (b - a) / b:.1f}% saved "
              f"(predicted after: {before['after']:,}); checks and undo passed\n")


if __name__ == "__main__":
    main()
