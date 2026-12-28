"""Score each memory 0-100 against the project profile, with a reason for every penalty."""
import re
from dataclasses import dataclass, field
from pathlib import Path

from .scan import codex_memory_rows, estimate_tokens, frontmatter, read

KEEP, SHORTEN = 70, 40
PIN_MARK = "auditmaxxing:pin"

LIBRARIES = {
    "react": r"\bReact\b", "vue": r"\bVue(\.js)?\b", "@angular/core": r"\bAngular\b", "svelte": r"\bSvelte\b",
    "next": r"\bNext\.?js\b", "django": r"\bDjango\b", "flask": r"\bFlask\b", "fastapi": r"\bFastAPI\b",
    "express": r"\bExpress(\.js)?\b(?= (app|server|route|middleware))|\bExpress\.js\b",
    "tailwindcss": r"\b[Tt]ailwind\b", "prisma": r"\bPrisma\b", "jest": r"\b[Jj]est\b", "vitest": r"\b[Vv]itest\b",
    "pytest": r"\bpytest\b", "mocha": r"\bMocha\b", "redux": r"\bRedux\b", "supabase": r"\b[Ss]upabase\b",
    "firebase": r"\b[Ff]irebase\b", "stripe": r"\bStripe\b", "graphql": r"\bGraphQL\b",
    "sqlalchemy": r"\bSQLAlchemy\b", "rails": r"\bRails\b", "laravel": r"\bLaravel\b",
    "electron": r"\bElectron\b", "playwright": r"\b[Pp]laywright\b", "cypress": r"\bCypress\b",
    "webpack": r"\b[Ww]ebpack\b", "vite": r"\bVite\b",
}
ONE_TIME = re.compile(r"\b(for this (pr|pull request|session|task|run) only|just (this once|for today|for now)"
                      r"|only for (today|tonight|this (pr|session|task))|stop at (midnight|\d)|until (tonight|tomorrow)"
                      r"|this time only)\b", re.I)
EXTENSIONS = r"(py|js|jsx|ts|tsx|go|rs|rb|java|kt|swift|c|cc|cpp|h|cs|php|sh|md|mdc|json|toml|yaml|yml|sql|css|html)"
LOCKFILES = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm", "bun.lockb": "bun",
             "bun.lock": "bun", "uv.lock": "uv", "poetry.lock": "poetry", "Pipfile.lock": "pipenv"}
FAMILIES = [{"npm", "pnpm", "yarn", "bun"}, {"uv", "poetry", "pipenv"}]
STOPWORDS = set("about after again always before being could should would their there these those which while "
                "with when where what from this that have into only other than then them they your user project "
                "memory never prefer using uses used make made like want need file files code".split())


@dataclass
class Memory:
    key: str                 # stable id used for pins
    title: str
    path: Path
    body: str
    kind: str = ""
    mtime: float = 0.0
    pinned: bool = False
    editable: bool = True
    score: int = 100
    reasons: list = field(default_factory=list)
    refs: list = field(default_factory=list)       # existing repo paths it mentions
    stale: list = field(default_factory=list)      # regexes matching claims about things that are gone

    @property
    def action(self):
        if self.pinned:
            return "pinned"
        return "keep" if self.score >= KEEP else "shorten" if self.score >= SHORTEN else "archive"

    @property
    def tokens(self):
        return estimate_tokens(self.body)

    def penalize(self, points, reason):
        self.score = max(0, self.score - points)
        self.reasons.append(reason)


def load(env, pins=()):
    memories = []
    for path in sorted(env.memory_dir.glob("*.md")) if env.memory_dir.is_dir() else []:
        if path.name == "MEMORY.md" or path.is_symlink():
            continue
        text = read(path)
        meta, body = frontmatter(text)
        memories.append(Memory(
            path.name, meta.get("name") or path.stem, path, body.strip(), meta.get("type", ""),
            path.stat().st_mtime,
            pinned=path.name in pins or meta.get("pinned", "").lower() == "true" or PIN_MARK in text))
    for thread, raw, when in codex_memory_rows(env):
        memories.append(Memory(f"codex:{thread}", f"codex:{thread[:8]}", env.home / ".codex" / "memories_1.sqlite",
                               raw.strip(), "codex", float(when or 0), pinned=f"codex:{thread}" in pins,
                               editable=False))
    return memories


def _path_refs(line):
    for token in re.findall(r"`([^`\n]+)`|\]\(([^)\s]+)\)", line):
        ref = (token[0] or token[1]).strip().rstrip(".,:;")
        ref = re.sub(r"(:\d+)+$", "", ref)
        if not ref or re.search(r"[\s<>*{}$|=()]|://|^-|^@|\.\.\.", ref):
            continue
        if re.search(rf"\.{EXTENSIONS}$", ref) or ("/" in ref and re.match(r"^(\.{0,2}/|~/)?[\w.\-]+(/[\w.\-]+)*/?$", ref)):
            yield ref


def _check_refs(mem, env, profile):
    missing, foreign = [], []
    for line in mem.body.splitlines():
        for ref in _path_refs(line):
            if ref.startswith(("/", "~/")):
                path = env.home / ref[2:] if ref.startswith("~/") else Path(ref)
                if path.is_relative_to(env.repo):
                    if path.exists():
                        mem.refs.append(str(path.relative_to(env.repo)))
                    else:
                        missing.append(ref)
                        mem.stale.append(re.escape(ref))
                elif path != env.home and path.is_relative_to(env.home) \
                        and not path.relative_to(env.home).parts[0].startswith("."):
                    root = next((d for d in [path, *path.parents] if d != env.home and (d / ".git").exists()), None)
                    if root:
                        foreign.append(str(root))
                continue
            clean = ref.removeprefix("./").rstrip("/")
            if clean in profile.files or (env.repo / clean).exists():
                mem.refs.append(clean)
            elif any(f.endswith("/" + clean) for f in profile.files):
                mem.refs.append(next(f for f in sorted(profile.files) if f.endswith("/" + clean)))
            elif not profile.truncated and not clean.startswith("../") and (
                    re.search(rf"\.{EXTENSIONS}$", clean) or clean.split("/")[0] in profile.files):
                missing.append(ref)
                mem.stale.append(re.escape(ref))
        for script in re.findall(r"`(?:npm|pnpm|yarn|bun) run ([\w:.\-]+)", line):
            if "package.json" in profile.manifests and script not in profile.scripts:
                missing.append(f"script {script}")
                mem.stale.append(rf"run {re.escape(script)}(?![\w:.\-])")
        for target in re.findall(r"`make ([\w.\-]+)", line):
            if target not in profile.make_targets:
                missing.append(f"make {target}")
                mem.stale.append(rf"make {re.escape(target)}(?![\w.\-])")
    if missing:
        names = list(dict.fromkeys(missing))
        mem.penalize(min(65, 35 + 15 * (len(names) - 1)), "mentions things that no longer exist: " + ", ".join(names[:4]))
    if foreign:
        mem.penalize(45, "points into another repo: " + foreign[0])


def _uses(profile, lib):
    base = lib.split("/")[-1].lstrip("@")
    return any(lib == d or base == d or d.startswith(base + "-") or d.endswith("/" + base) for d in profile.deps)


def _check_libraries(mem, profile):
    if not profile.manifests:  # nothing to compare against
        return
    unused = [lib for lib, pattern in LIBRARIES.items() if re.search(pattern, mem.body) and not _uses(profile, lib)]
    if unused:
        mem.penalize(min(50, 35 + 10 * (len(unused) - 1)), "refers to libraries the project does not use: " + ", ".join(unused))
        mem.stale += [LIBRARIES[lib] for lib in unused]


def _claims(text):
    """{subject: True if wanted, False if rejected}."""
    claims = {}
    text = text.replace("`", "")
    word = r"([A-Za-z][\w.\-/]*[\w])"
    for verb, subject in re.findall(rf"\b(don'?t use|do not use|never use|stop using|avoid|always use|use|prefer)\s+{word}", text, re.I):
        claims[subject.lower()] = not re.match(r"(don|do not|never|stop|avoid)", verb, re.I)
    for wanted, rejected in re.findall(rf"\b{word}(?:,?\s+(?:instead of|rather than)|,\s*not)\s+{word}", text, re.I):
        claims[rejected.lower()] = False
        if len(wanted) > 1 and wanted.lower() not in STOPWORDS:
            claims.setdefault(wanted.lower(), True)
    for noise in STOPWORDS | {"the", "a", "an", "it", "to", "for", "of", "in", "on"}:
        claims.pop(noise, None)
    return claims


def _check_contradictions(memories, env):
    claims = {m.key: _claims(m.body) for m in memories}
    locked = {tool for name, tool in LOCKFILES.items() if (env.repo / name).is_file()}
    for mem in memories:
        for family in FAMILIES:
            have = locked & family
            wanted = {s for s, yes in claims[mem.key].items() if yes and s in family}
            if have and wanted and not wanted & have:
                mem.penalize(65, f"contradicts the code: says {', '.join(sorted(wanted))}, lockfile is {', '.join(sorted(have))}")
        newer = sorted((o for o in memories if o.mtime > mem.mtime), key=lambda o: -o.mtime)
        for other in newer:
            clash = [s for s, yes in claims[mem.key].items() if claims[other.key].get(s) is (not yes)]
            if clash:
                mem.penalize(65, f"contradicts newer memory '{other.title}' about {clash[0]}")
                break


def _shingles(text):
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {tuple(words[i:i + 3]) for i in range(len(words) - 2)}


def _check_duplicates(memories, instruction_texts):
    rules = set()
    for text in instruction_texts:
        rules |= _shingles(text)
    seen = []  # newest first, so the newest copy survives
    for mem in sorted(memories, key=lambda m: (not m.pinned, -m.mtime)):
        mine = _shingles(mem.body)
        if len(mine) >= 5:
            if len(mine & rules) / len(mine) >= 0.75:
                mem.penalize(65, "repeats what CLAUDE.md or AGENTS.md already says")
            else:
                for other, theirs in seen:
                    if len(mine & theirs) / len(mine) >= 0.75:
                        mem.penalize(65, f"repeats memory '{other.title}'")
                        break
        seen.append((mem, mine))


def _check_recency(mem, profile):
    if profile.sessions < 3 or mem.kind in ("user", "feedback"):  # preferences need not be mentioned
        return
    terms = {t.lower() for t in re.findall(r"`([^`\n]{3,60})`", mem.body)}
    terms |= {w for w in re.findall(r"[a-z][a-z_\-]{4,}", (mem.title + " " + mem.body).lower()) if w not in STOPWORDS}
    if not terms:
        return
    hits = sum(t in profile.session_text for t in terms)
    if hits / len(terms) < 0.15:
        mem.penalize(20, f"has not come up in the last {profile.sessions} sessions")


def without_stale(mem):
    """The body minus the sentences that cite things that are gone."""
    lines = []
    for line in mem.body.splitlines():
        if any(re.search(p, line) for p in mem.stale):
            sentences = re.split(r"(?<=[.!?])\s+", line)
            line = " ".join(s for s in sentences if not any(re.search(p, s) for p in mem.stale))
            if not line.strip(" -*"):
                continue
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def score(memories, env, profile, instruction_texts):
    for mem in memories:
        _check_refs(mem, env, profile)
        _check_libraries(mem, profile)
        if ONE_TIME.search(mem.body):
            mem.penalize(65, "one-time instruction: " + ONE_TIME.search(mem.body).group(0))
        _check_recency(mem, profile)
    _check_contradictions(memories, env)
    _check_duplicates(memories, instruction_texts)
    return memories
