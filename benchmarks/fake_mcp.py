"""A minimal stdio MCP server for tests and benchmarks: `fake_mcp.py <prefix> <tool count>`."""
import json
import sys

prefix, count = sys.argv[1], int(sys.argv[2])
tools = [{"name": f"{prefix}_{i}",
          "description": f"Synthetic {prefix} operation {i}. " + "Accepts a query and returns matching records. " * 4,
          "inputSchema": {"type": "object", "properties": {
              "query": {"type": "string", "description": "Search text"},
              "limit": {"type": "integer", "description": "Most results to return"}}, "required": ["query"]}}
         for i in range(count)]
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {"tools": tools} if message["method"] == "tools/list" else {
        "protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": prefix, "version": "1"}}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
