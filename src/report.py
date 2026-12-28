"""Terminal summary, local HTML dashboard and auditmaxxing.json history."""
import datetime
import html
import json
import math
import re

from .scan import SKILL_BUDGET, read_json, totals

SOURCES = ["instructions", "memory-index", "skills", "mcp", "rules", "codex-memory"]
LABELS = {"instructions": "Instruction files", "memory-index": "Memory index", "skills": "Skill descriptions",
          "mcp": "MCP tools", "rules": "Cursor rules", "codex-memory": "Codex memory"}
# Fixed slot per source, so a source keeps its colour from chart to chart.
LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23"]


def summarize(items, memories, servers, plan, agent, upfront, window=200000):
    before = totals(items, agent)
    mcp_tokens = sum(s.tokens(upfront) for s in servers if s.agent == agent)
    if mcp_tokens:
        before["mcp"] = mcp_tokens
    saved = plan.saved(agent)
    after = {k: max(0, v - saved.get(k, 0)) for k, v in before.items()}
    notes = []
    budget = int(window * SKILL_BUDGET)
    if agent == "claude" and before.get("skills", 0) > budget:
        notes.append(f"Skill descriptions need ~{before['skills']:,} tokens but Claude Code lists at most ~{budget:,}, "
                     f"dropping the least used. Trimming them saves less than it looks; it lets more of them show.")
        before["skills"], after["skills"] = budget, min(after["skills"], budget)
    b, a = sum(before.values()), sum(after.values())
    counts = {name: sum(m.action == name for m in memories) for name in ("keep", "shorten", "archive", "pinned")}
    return {"agent": agent, "before": b, "after": a, "saved_percent": round(100 * (b - a) / b, 1) if b else 0.0,
            "by_source": {k: {"before": before[k], "after": after[k]} for k in SOURCES if k in before},
            "notes": notes, "memories": counts, "memory_body_tokens": sum(m.tokens for m in memories if m.editable)}


def terminal(summary, memories, servers, plan, upfront):
    out = [f"AuditMaxxing - startup tokens for {summary['agent']} (estimates, ~4 characters per token)", "",
           f"  {'source':<20}{'before':>8}{'after':>8}"]
    for key, row in summary["by_source"].items():
        out.append(f"  {LABELS[key]:<20}{row['before']:>8,}{row['after']:>8,}")
    out.append(f"  {'TOTAL':<20}{summary['before']:>8,}{summary['after']:>8,}   {summary['saved_percent']}% saved")
    out += [f"  note: {n}" for n in summary["notes"]]
    c = summary["memories"]
    out += ["", f"Memories: {c['keep']} keep, {c['shorten']} shorten/move, {c['archive']} archive, {c['pinned']} pinned"
                f"  (~{summary['memory_body_tokens']:,} tokens of bodies, read on demand)"]
    for mem in sorted(memories, key=lambda m: m.score):
        if mem.action in ("shorten", "archive"):
            out.append(f"  {mem.score:>3}  {mem.action:<8}{mem.title}: {'; '.join(mem.reasons)}")
    if servers:
        out += ["", "MCP servers" + ("" if upfront else " (tool search defers schemas; only names count at startup)")]
        for s in servers:
            full = sum(t["full"] for t in s.tools)
            out.append(f"  {s.agent:<7}{s.name:<20}{s.status:<10} {len(s.tools)} tools, ~{full:,} tokens of definitions")
    if plan.actions:
        out += ["", "Proposed changes"]
        out += [f"  - {a.kind}: {a.target}  (-{a.saved:,}; {a.reason})" for a in plan.actions]
    if plan.changes:
        out += ["", "Files that will be written or removed (backed up first)"]
        out += [f"  {'remove' if new is None else 'write ':<7}{path}" for path, new in plan.changes.items()]
    if plan.notes:
        out += ["", "Not changed automatically"] + [f"  - {n}" for n in plan.notes]
    # File names, memory titles and server names must not be able to control the terminal.
    return "\n".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", line) for line in out)


def _arc(start, end):
    def point(f, r):
        angle = 2 * math.pi * f - math.pi / 2
        return f"{100 + r * math.cos(angle):.2f} {100 + r * math.sin(angle):.2f}"
    large = int(end - start > 0.5)
    return f"M{point(start, 90)}A90 90 0 {large} 1 {point(end, 90)}L{point(end, 56)}A56 56 0 {large} 0 {point(start, 56)}Z"


def donut(by_source):
    total = sum(r["before"] for r in by_source.values())
    paths, legend, start = [], [], 0.0
    for key, row in by_source.items():
        if not row["before"]:
            continue
        share = row["before"] / total
        slot = SOURCES.index(key) + 1
        label = f"{LABELS[key]}: {row['before']:,} tokens ({share:.0%})"
        paths.append(f'<path class="s{slot}" d="{_arc(start, start + min(share, 0.9999))}"><title>{label}</title></path>')
        legend.append(f'<li><i class="s{slot}"></i>{label}</li>')
        start += share
    return (f'<div class="row"><svg viewBox="0 0 200 200" width="220" role="img" aria-label="Startup tokens by source">'
            f'{"".join(paths)}<text x="100" y="106" text-anchor="middle" class="hero">{total:,}</text></svg>'
            f'<ul>{"".join(legend)}</ul></div>')


def bars(by_source):
    peak = max((r["before"] for r in by_source.values()), default=0) or 1
    rows = []
    for key, row in by_source.items():
        rows.append(f"<tr><th>{LABELS[key]}</th><td>" + "".join(
            f'<div class="bar {cls}" style="width:{max(0.3, 70 * row[name] / peak):.1f}%" title="{name}: {row[name]:,}"></div>'
            f"<span>{row[name]:,}</span><br>" for name, cls in (("before", "was"), ("after", "now"))) + "</td></tr>")
    return ('<p class="key"><i class="was"></i>before <i class="now"></i>after</p>'
            f'<table class="bars">{"".join(rows)}</table>')


def dashboard(summary, archive):
    css_light = "".join(f".s{i}{{fill:{c};background:{c}}}" for i, c in enumerate(LIGHT, 1))
    css_dark = "".join(f".s{i}{{fill:{c};background:{c}}}" for i, c in enumerate(DARK, 1))
    rows = "".join(
        f"<tr><td>{html.escape(str(a['title']))}</td><td>{'' if a['score'] is None else a['score']}</td>"
        f"<td>{html.escape(a['reason'])}</td></tr>" for a in archive) or '<tr><td colspan="3">Nothing archived.</td></tr>'
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>AuditMaxxing report</title><style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:820px;margin:32px auto;padding:0 16px;background:#fff;color:#191919}}
{css_light}.was{{background:#86b6ef}}.now{{background:#1a5fb4}}
h1 b{{font-size:44px;display:block}}.row{{display:flex;gap:24px;align-items:center;flex-wrap:wrap}}
ul{{list-style:none;padding:0}}i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 6px}}
path{{stroke:#fff;stroke-width:2}}path:hover{{opacity:.75}}.hero{{font-size:24px;fill:currentColor}}
table{{border-collapse:collapse;width:100%}}td,th{{text-align:left;padding:6px 8px;border-bottom:1px solid #8884;vertical-align:top}}
.bars th{{width:150px}}.bar{{display:inline-block;height:12px;border-radius:0 4px 4px 0;margin-right:6px}}.bars span{{font-size:12px}}
@media(prefers-color-scheme:dark){{body{{background:#191919;color:#efefef}}path{{stroke:#191919}}{css_dark}
.was{{background:#1a5fb4}}.now{{background:#86b6ef}}}}
</style>
<h1><b>{summary['saved_percent']}% fewer startup tokens</b>{summary['before']:,} &rarr; {summary['after']:,} for {summary['agent']}</h1>
<p>Token counts are estimates (about 4 characters per token).</p>
<h2>Startup tokens by source (before)</h2>{donut(summary['by_source'])}
<h2>Before and after</h2>{bars(summary['by_source'])}
<h2>Archived and shortened</h2><table><tr><th>Item</th><th>Score</th><th>Why</th></tr>{rows}</table>
"""


def record(env, summary):
    path = env.repo / "auditmaxxing.json"
    history = read_json(path).get("runs", [])
    history.append(dict(summary, date=datetime.datetime.now().isoformat(timespec="seconds")))
    path.write_text(json.dumps({"runs": history}, indent=2) + "\n")
