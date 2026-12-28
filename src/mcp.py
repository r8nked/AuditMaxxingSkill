"""Read MCP configs, start servers, and count the tokens in each tool definition."""
import json
import os
import queue
import re
import signal
import subprocess
import threading
import tomllib
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .scan import estimate_tokens, read, read_json

TIMEOUT = 20
INIT = {"protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "auditmaxxing", "version": __version__}}


@dataclass
class Server:
    agent: str
    name: str
    config: dict
    path: Path
    scope: str               # project | global
    trusted: bool            # may be started without asking
    tools: list = field(default_factory=list)   # [{name, full, upfront}]
    status: str = "not started"
    disabled: bool = False

    def rule(self, tool):
        """The permissions.deny name Claude Code uses for a tool."""
        return "mcp__%s__%s" % tuple(re.sub(r"[^A-Za-z0-9_-]", "_", x) for x in (self.name, tool))

    def tokens(self, upfront):
        if self.disabled:
            return 0
        return sum(t["full"] if upfront else t["deferred"] for t in self.tools)


def discover(env):
    servers = []

    def add(agent, name, config, path, scope, trusted, disabled=False):
        if isinstance(config, dict):
            servers.append(Server(agent, name, config, path, scope, trusted, disabled=disabled))

    claude_json = env.home / ".claude.json"
    data = read_json(claude_json)
    project = data.get("projects", {}).get(str(env.repo), {})
    local = read_json(env.repo / ".claude" / "settings.local.json")
    off = set(local.get("disabledMcpjsonServers", [])) | set(project.get("disabledMcpjsonServers", []))
    approved = set(project.get("enabledMcpjsonServers", []))
    for name, cfg in data.get("mcpServers", {}).items():
        add("claude", name, cfg, claude_json, "global", True, name in project.get("disabledMcpServers", []))
    for name, cfg in project.get("mcpServers", {}).items():
        add("claude", name, cfg, claude_json, "global", True, name in project.get("disabledMcpServers", []))
    mcp_json = env.repo / ".mcp.json"
    for name, cfg in read_json(mcp_json).get("mcpServers", {}).items():
        add("claude", name, cfg, mcp_json, "project", name in approved, name in off)
    for path, scope in ((env.home / ".cursor" / "mcp.json", "global"), (env.repo / ".cursor" / "mcp.json", "project")):
        for name, cfg in read_json(path).get("mcpServers", {}).items():
            add("cursor", name, cfg, path, scope, scope == "global")
    for path, scope in ((env.home / ".codex" / "config.toml", "global"), (env.repo / ".codex" / "config.toml", "project")):
        try:
            tables = tomllib.loads(read(path)).get("mcp_servers", {})
        except tomllib.TOMLDecodeError:
            tables = {}
        for name, cfg in tables.items():
            add("codex", name, cfg, path, scope, scope == "global",
                isinstance(cfg, dict) and cfg.get("enabled") is False)
    return servers


def _expand(value):
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", lambda m: os.environ.get(m.group(1), m.group(2) or ""), str(value))


def _stdio(config, repo):
    env = dict(os.environ, **{k: _expand(v) for k, v in config.get("env", {}).items()})
    argv = [_expand(config["command"])] + [_expand(a) for a in config.get("args", [])]
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=env, cwd=config.get("cwd") or repo, text=True, start_new_session=True)
    lines = queue.Queue()

    def pump():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()

    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def receive(msg_id):
        while True:
            line = lines.get(timeout=TIMEOUT)
            if line is None:
                raise OSError("server exited")
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == msg_id and "method" not in message:
                return message

    def close():
        try:
            proc.stdin.close()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:   # also stop anything the server started (npx, uvx wrappers)
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            proc.kill()

    return send, receive, close


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http(config):
    url = _expand(config["url"])
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("unsupported URL")
    opener = urllib.request.build_opener(_NoRedirect)   # never resend auth headers elsewhere
    headers = {k: _expand(v) for k, v in (config.get("headers") or config.get("http_headers") or {}).items()}
    headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                    "User-Agent": "auditmaxxing"})
    replies = {}

    def send(message):
        request = urllib.request.Request(url, json.dumps(message).encode(), headers)
        with opener.open(request, timeout=TIMEOUT) as response:
            if response.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
            if "id" not in message:
                return
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                for raw in response:
                    if raw.startswith(b"data:"):
                        reply = json.loads(raw[5:])
                        if reply.get("id") == message["id"]:
                            replies[message["id"]] = reply
                            return
            else:
                replies[message["id"]] = json.loads(response.read())

    return send, lambda msg_id: replies.pop(msg_id), lambda: None


def list_tools(server, repo):
    send, receive, close = _stdio(server.config, repo) if "command" in server.config else _http(server.config)
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT})
        receive(1)
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools, cursor = [], None
        for page in range(2, 52):
            send({"jsonrpc": "2.0", "id": page, "method": "tools/list", "params": {"cursor": cursor} if cursor else {}})
            result = receive(page)["result"]
            tools += result.get("tools", [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools
    finally:
        close()


def count_tool(server_name, tool):
    full_name = f"mcp__{server_name}__{tool['name']}"
    definition = {"name": full_name, "description": tool.get("description", ""), "input_schema": tool.get("inputSchema", {})}
    return {"name": tool["name"], "full": estimate_tokens(json.dumps(definition)), "deferred": estimate_tokens(full_name + "\n")}


def denied_tools(env):
    """Tools Claude Code already removes from context through permissions.deny."""
    out = set()
    for path in (env.home / ".claude" / "settings.json", env.repo / ".claude" / "settings.json",
                 env.repo / ".claude" / "settings.local.json"):
        out.update(read_json(path).get("permissions", {}).get("deny", []))
    return out


def probe(servers, env, start=True, start_project=False):
    cache = {}
    denied = denied_tools(env)
    for server in servers:
        if server.disabled:
            server.status = "disabled"
        elif not start:
            server.status = "not started"
        elif not (server.trusted or start_project):
            server.status = "skipped: unapproved project server (use --start-project-servers)"
        elif "command" not in server.config and "url" not in server.config:
            server.status = "unsupported config"
        else:
            key = json.dumps([server.name, server.config], sort_keys=True, default=str)
            if key not in cache:
                try:
                    cache[key] = ("ok", list_tools(server, env.repo))
                except queue.Empty:
                    cache[key] = ("failed: timed out", [])
                except Exception as error:  # a broken server must not stop the audit
                    cache[key] = (f"failed: {type(error).__name__}", [])
            server.status, tools = cache[key]
            server.tools = [count_tool(server.name, t) for t in tools if "name" in t
                            and not (server.agent == "claude" and server.rule(t["name"]) in denied)]
    return servers


def calls_for(server, profile):
    """{tool name: calls} seen in session logs for this server."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", server.name)
    out = {}
    for name, count in profile.tool_calls.items():
        for prefix in (f"mcp__{safe}__", f"mcp_{safe}_", f"{safe}__"):
            if name.startswith(prefix):
                out[name[len(prefix):]] = out.get(name[len(prefix):], 0) + count
                break
    return out
