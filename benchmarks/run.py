"""Measure AuditMaxxing on the synthetic repos and regenerate the README charts.

Each repo is scanned, fixed, then scanned again, so "after" is measured and not predicted.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import fixtures

ROOT = Path(__file__).resolve().parent.parent
BLUE, ORANGE, AQUA, INK, MUTED = "#257de0", "#f47230", "#00b894", "#191919", "#666666"
NAMES = {"instructions": "Instruction files", "memory-index": "Memory index",
         "skills": "Skill descriptions", "mcp": "MCP tools"}


def cli(repo, home, *args):
    return subprocess.run([sys.executable, str(ROOT / "bin" / "auditmaxxing"), *args, "--repo", str(repo)],
                          capture_output=True, text=True, check=True, env=dict(os.environ, HOME=str(home))).stdout


def measure(tmp, name, flags):
    repo, home = fixtures.build(tmp, name)
    before = json.loads(cli(repo, home, "scan", "--json", *flags))
    cli(repo, home, "--yes", "--quiet", *flags)
    after = json.loads(cli(repo, home, "scan", "--json", *flags))
    return {"repo": name, "before": before["before"], "after": after["before"],
            "saved_percent": round(100 * (before["before"] - after["before"]) / before["before"], 1),
            "by_source": {k: v["before"] for k, v in before["by_source"].items()},
            "percent_without_split": without_split(before, after),
            "memories": before["memories"]}


def without_split(before, after):
    """Percent saved if the instruction file had already been well organised."""
    split = before["by_source"]["instructions"]["before"] - after["by_source"]["instructions"]["before"]
    return round(100 * (before["before"] - after["before"] - split) / before["before"], 1)


def svg(width, height, body, title):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
            f'font-family="system-ui,sans-serif" font-size="14" fill="{INK}" role="img" aria-label="{title}">'
            f'<rect width="100%" height="100%" rx="8" fill="#ffffff"/>{body}</svg>\n')


def text(x, y, value, size=14, color=INK, anchor="start"):
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" text-anchor="{anchor}">{value}</text>'


def bar(x, y, width, color):
    return f'<rect x="{x}" y="{y}" width="{max(width, 2):.1f}" height="16" rx="3" fill="{color}"/>'


def hero(rows):
    before, after = sum(r["before"] for r in rows), sum(r["after"] for r in rows)
    rest = sum(r["percent_without_split"] * r["before"] for r in rows) / before
    body = (text(32, 62, f"{100 * (before - after) / before:.0f}% fewer startup tokens", 36)
            + text(32, 90, f"{len(rows)} synthetic test repos. Without splitting their oversized CLAUDE.md: {rest:.0f}%.", 14, MUTED)
            + text(32, 135, "Before") + bar(110, 121, 480, MUTED) + text(600, 135, f"{before:,}")
            + text(32, 167, "After") + bar(110, 153, 480 * after / before, BLUE) + text(118 + 480 * after / before, 167, f"{after:,}"))
    return svg(680, 195, body, "Startup tokens before and after")


def sources(rows):
    total = {k: sum(r["by_source"].get(k, 0) for r in rows) for k in NAMES}
    whole, peak = sum(total.values()), max(total.values())
    body = text(24, 34, "Startup tokens by source, before (synthetic repos)", 16)
    for i, (key, value) in enumerate(total.items()):
        y = 56 + 30 * i
        body += text(24, y + 13, NAMES[key]) + bar(170, y, 380 * value / peak, BLUE)
        body += text(178 + 380 * value / peak, y + 13, f"{value:,} ({value / whole:.0%})")
    return svg(680, 185, body, "Startup token share by source")


def memories(rows):
    total = {k: sum(r["memories"][k] for r in rows) for k in ("keep", "shorten", "archive")}
    peak = max(total.values())
    body = text(24, 34, "Memories in the synthetic repos", 16)
    for i, (key, color, label) in enumerate((("keep", BLUE, "Kept"), ("shorten", AQUA, "Shortened or moved"),
                                             ("archive", ORANGE, "Archived"))):
        y = 56 + 30 * i
        body += text(24, y + 13, label) + bar(190, y, 420 * total[key] / peak, color)
        body += text(198 + 420 * total[key] / peak, y + 13, total[key])
    return svg(680, 155, body, "Memories kept, shortened and archived")


def main():
    results = {}
    for mode, flags in (("tool_search", []), ("upfront", ["--mcp-upfront"])):
        with tempfile.TemporaryDirectory() as tmp:
            results[mode] = [measure(tmp, name, flags) for name in fixtures.REPOS]
    (ROOT / "benchmarks" / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    rows = results["tool_search"]
    for name, make in (("hero", hero), ("sources", sources), ("memories", memories)):
        (ROOT / "docs" / f"{name}.svg").write_text(make(rows))
    print("| Test repo | Before | After | Saved | Saved without the split | Before (upfront) | After (upfront) | Saved (upfront) |")
    print("|---|--:|--:|--:|--:|--:|--:|--:|")
    for a, b in zip(rows, results["upfront"]):
        print(f"| {a['repo']} | {a['before']:,} | {a['after']:,} | {a['saved_percent']}% | {a['percent_without_split']}% | "
              f"{b['before']:,} | {b['after']:,} | {b['saved_percent']}% |")


if __name__ == "__main__":
    main()
