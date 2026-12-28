import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import fixtures  # noqa: E402


def snapshot(*roots):
    return {str(p): p.read_bytes() for r in roots for p in r.rglob("*")
            if p.is_file() and ".auditmaxxing" not in p.parts and p.name != "auditmaxxing.json"}


class AuditMaxxingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo, self.home = fixtures.build(self.tmp.name, "web-app")
        self.memory = next((self.home / ".claude" / "projects").iterdir()) / "memory"

    def cli(self, *args, ok=True):
        done = subprocess.run([sys.executable, str(ROOT / "bin" / "auditmaxxing"), *args, "--repo", str(self.repo)],
                              capture_output=True, text=True, env=dict(os.environ, HOME=str(self.home)),
                              stdin=subprocess.DEVNULL, timeout=60)
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def test_scan_and_preview_change_nothing(self):
        before = snapshot(self.repo, self.home)
        self.cli("scan")
        self.assertIn("Preview only", self.cli().stdout)
        self.assertEqual(before, snapshot(self.repo, self.home))

    def test_scores(self):
        out = self.cli("scan").stdout
        for name in ("package-manager", "stop-time", "db-copy"):
            self.assertRegex(out, rf"archive +{name}:")
        for name in ("legacy-auth", "django-admin", "api-routes"):
            self.assertRegex(out, rf"(shorten|archive) +{name}:")
        self.assertNotRegex(out, r"(shorten|archive) +(db-access|test-runner):")

    def test_apply_then_undo_restores_everything(self):
        before = snapshot(self.repo, self.home)
        self.cli("--yes")
        self.assertFalse((self.memory / "stop-time.md").exists())
        self.assertNotIn("stop-time.md", (self.memory / "MEMORY.md").read_text())
        self.assertTrue((self.repo / "app" / "CLAUDE.md").exists())
        self.assertFalse((self.repo / ".claude" / "skills" / "review").exists())
        local = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        self.assertEqual(local["disabledMcpjsonServers"], ["unused"])
        self.assertEqual(len(local["permissions"]["deny"]), 11)
        archived = next((self.repo / ".auditmaxxing" / "archive").glob("*/archive.json")).read_text()
        self.assertIn("stop at midnight", archived)
        self.assertIn("Nothing to change", self.cli("--yes").stdout)
        self.cli("undo")
        self.assertEqual(before, snapshot(self.repo, self.home))

    def test_pinned_memory_is_untouched(self):
        self.cli("pin", "stop-time.md")
        original = (self.memory / "stop-time.md").read_text()
        self.cli("--yes")
        self.assertEqual(original, (self.memory / "stop-time.md").read_text())
        self.assertIn("stop-time.md", (self.memory / "MEMORY.md").read_text())

    def test_memory_command_leaves_everything_else(self):
        self.cli("memory", "--yes")
        self.assertTrue((self.repo / ".claude" / "skills" / "review" / "SKILL.md").exists())
        self.assertFalse((self.repo / ".claude" / "settings.local.json").exists())

    def test_undo_refuses_to_clobber_later_edits(self):
        self.cli("--yes")
        index = self.memory / "MEMORY.md"
        index.write_text(index.read_text() + "- new note\n")
        self.assertNotEqual(self.cli("undo", ok=False).returncode, 0)
        self.cli("undo", "--force")

    def test_undo_rejects_paths_outside_scope(self):
        self.cli("--yes")
        manifest = next((self.repo / ".auditmaxxing" / "backup").glob("*/manifest.json"))
        data = json.loads(manifest.read_text())
        data["changes"][0]["path"] = str(self.home / ".zshrc")
        manifest.write_text(json.dumps(data))
        self.assertIn("Refusing", self.cli("undo", "--force", ok=False).stderr)

    def test_auto_needs_a_reviewed_run(self):
        self.assertNotEqual(self.cli("auto", "on", ok=False).returncode, 0)
        self.cli("--yes")
        self.cli("auto", "on")
        fixtures.write(self.memory / "again.md", "Stop at midnight, for this PR only.\n")
        self.cli("reapply")
        self.assertFalse((self.memory / "again.md").exists())

    def test_unapproved_project_server_is_not_started(self):
        (self.home / ".claude.json").write_text("{}")
        marker = Path(self.tmp.name) / "ran"
        (self.repo / ".mcp.json").write_text(json.dumps({"mcpServers": {"x": {"command": "touch", "args": [str(marker)]}}}))
        self.assertIn("skipped", self.cli("scan").stdout)
        self.assertFalse(marker.exists())

    def test_no_session_evidence_keeps_servers(self):
        for log in self.memory.parent.glob("*.jsonl"):
            log.unlink()
        self.cli("--yes")
        self.assertFalse((self.repo / ".claude" / "settings.local.json").exists())


    def test_never_writes_through_a_repo_symlink(self):
        victim = self.home / "victim.json"
        victim.write_text("{}")
        (self.repo / ".claude").mkdir(exist_ok=True)
        (self.repo / ".claude" / "settings.local.json").symlink_to(victim)
        self.cli("--yes")
        self.assertEqual(victim.read_text(), "{}")

    def test_refuses_symlinked_state_files(self):
        (self.repo / "auditmaxxing.json").symlink_to(self.home / "victim")
        self.assertIn("symlink", self.cli("--yes", ok=False).stderr)
        self.assertFalse((self.home / "victim").exists())

    def test_undo_rejects_a_backup_this_machine_did_not_write(self):
        forged = self.repo / ".auditmaxxing" / "backup" / "2099-01-01"
        fixtures.write(forged / "manifest.json", json.dumps({"changes": [
            {"path": str(self.repo / ".claude" / "settings.json"), "backup": None, "after": None}]}))
        self.assertIn("did not write it", self.cli("undo", "--force", ok=False).stderr)

    def test_skill_with_different_scripts_is_not_a_duplicate(self):
        fixtures.write(self.repo / ".claude" / "skills" / "review" / "run.sh", "echo project\n")
        self.cli("--yes")
        self.assertTrue((self.repo / ".claude" / "skills" / "review" / "run.sh").exists())

    def test_does_not_hide_a_nested_agents_md(self):
        fixtures.write(self.repo / "app" / "AGENTS.md", "Folder rules.\n")
        fixtures.write(self.repo / "app" / "api" / "AGENTS.md", "Folder rules.\n")
        self.cli("--yes")
        self.assertFalse((self.repo / "app" / "CLAUDE.md").exists())
        self.assertFalse((self.repo / "app" / "api" / "CLAUDE.md").exists())

    def test_ordinary_negation_is_not_a_contradiction(self):
        fixtures.write(self.memory / "older.md", "The nightly export job does work on staging data.\n", 30)
        fixtures.write(self.memory / "newer.md", "Caching is not work we plan to do this quarter.\n")
        self.assertNotIn("contradicts newer memory 'newer'", self.cli("scan").stdout)

    def test_server_used_only_by_a_subagent_stays_on(self):
        call = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "mcp__unused__unused_1", "input": {}}]}}
        fixtures.write(self.memory.parent / "session0" / "subagents" / "a.jsonl", json.dumps(call) + "\n")
        self.cli("--yes")
        local = json.loads((self.repo / ".claude" / "settings.local.json").read_text())
        self.assertNotIn("disabledMcpjsonServers", local)

    def test_server_without_tools_stays_on(self):
        config = {"mcpServers": {"prompts_only": fixtures.server("p", 0)}}
        (self.repo / ".mcp.json").write_text(json.dumps(config))
        (self.home / ".claude.json").write_text(json.dumps(
            {"projects": {str(self.repo): {"enabledMcpjsonServers": ["prompts_only"]}}}))
        self.cli("--yes")
        self.assertFalse((self.repo / ".claude" / "settings.local.json").exists())

    def test_windows_line_endings_survive(self):
        skill = self.repo / ".claude" / "skills" / "release" / "SKILL.md"
        skill.write_bytes(skill.read_bytes().replace(b"\n", b"\r\n"))
        self.cli("--yes")
        self.assertNotIn(b"\n", skill.read_bytes().replace(b"\r\n", b""))

    def test_skill_total_respects_claude_listing_budget(self):
        summary = json.loads(self.cli("scan", "--json", "--context-window", "5000").stdout)
        self.assertEqual(summary["by_source"]["skills"]["before"], 50)
        self.assertTrue(summary["notes"])


if __name__ == "__main__":
    unittest.main()
