"""TailScan MCP server (stdio, stdlib only).

Exposes the screener to AI agents as two MCP tools over the same engine
the web dashboard uses:

- screen_pools(view, min_score): scored pool reports for a discovery view
- token_report(pool, token): one pool's full evidence report

Run: python3 mcp_server.py   (speaks JSON-RPC on stdin/stdout)
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app as webapp

TOOLS = [
    {
        "name": "screen_pools",
        "description": "Screen Solana long-tail pools from a discovery view "
                       "(trending, new, gainers, graduating). Returns scored "
                       "reports with the raw evidence behind every score.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {"type": "string",
                         "enum": ["trending", "new", "gainers", "graduating"]},
                "min_score": {"type": "number"},
            },
            "required": ["view"],
        },
    },
    {
        "name": "token_report",
        "description": "Full risk evidence report for one pool: score, band, "
                       "and every signal's raw value and reasoning.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pool": {"type": "string"},
                "token": {"type": "string"},
            },
            "required": ["pool"],
        },
    },
]


def call_tool(name, args):
    if name == "screen_pools":
        rows, skipped = webapp.fetch_view(args.get("view", "trending"))
        min_score = args.get("min_score")
        if min_score is not None:
            rows = [r for r in rows if r["score"] >= float(min_score)]
        return {"pools": rows, "skipped": skipped,
                "source": webapp.CLIENT.source}
    if name == "token_report":
        return webapp.mcp_token_report(args["pool"], args.get("token"))
    raise ValueError(f"unknown tool {name!r}")


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "tailscan", "version": "1.0.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            result = call_tool(params.get("name"),
                               params.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text",
                             "text": json.dumps(result)}]}}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"error: {exc}"}],
                "isError": True}}
    if method and method.startswith("notifications/"):
        return None
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": f"unknown method {method}"}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        out = handle(msg)
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
