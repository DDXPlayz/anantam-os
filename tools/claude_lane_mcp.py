"""Claude lane connector: an MCP server for the founder's own Claude Code. Standard library only.

It gives Claude Code two tools: `anantam_next_job` (fetch the next queued job) and
`anantam_submit_result` (send the finished work back). Your Claude login never leaves your PC;
the server only ever sees the results.

Set up once, in a terminal on your PC:
    claude mcp add anantam-lane -e AOS_URL=https://<server> -e LANE_TOKEN=<token> -- python <path>/claude_lane_mcp.py
Then, whenever you like (for example before bed):
    claude -p "Process all Anantam lane jobs: fetch each with anantam_next_job, do it, submit the result."
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

PROTOCOL = "2025-06-18"
TOOLS = [
    {"name": "anantam_next_job",
     "description": "Fetch the next Anantam job (instructions plus context). "
                    "Returns 'no jobs' when the queue is empty.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "anantam_submit_result",
     "description": "Send the finished result for an Anantam job back to the server.",
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}, "result": {"type": "string"}},
                     "required": ["job_id", "result"], "additionalProperties": False}},
]


def call_server(path: str, body: dict | None = None, *, base: str | None = None, token: str | None = None,
                opener=urllib.request.urlopen) -> dict:
    base = (base or os.environ.get("AOS_URL", "")).rstrip("/")
    token = token or os.environ.get("LANE_TOKEN", "")
    if not base.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise RuntimeError("AOS_URL must be https (or a local address for testing)")
    req = urllib.request.Request(  # noqa: S310 (scheme checked above)
        base + path, data=json.dumps(body or {}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with opener(req, timeout=30) as resp:          # noqa: S310 (scheme checked above)
        return json.loads(resp.read().decode())


def run_tool(name: str, args: dict, **kw) -> str:
    if name == "anantam_next_job":
        job = call_server("/lane/next", **kw).get("job")
        if not job:
            return "no jobs"
        return (f"JOB {job['id']} ({job['kind']})\n\nINSTRUCTIONS:\n{job['instructions']}\n\n"
                f"CONTEXT:\n{job['context']}\n\nWhen done, call anantam_submit_result with job_id={job['id']}.")
    if name == "anantam_submit_result":
        call_server(f"/lane/{args['job_id']}/result", {"result": args["result"]}, **kw)
        return "submitted"
    raise ValueError(f"unknown tool {name}")


def handle(msg: dict, **kw) -> dict | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None                                   # notifications need no reply
    if method == "initialize":
        result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "anantam-lane", "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        p = msg.get("params", {})
        try:
            text, err = run_tool(p.get("name", ""), p.get("arguments", {}) or {}, **kw), False
        except (urllib.error.URLError, RuntimeError, ValueError, KeyError) as exc:
            text, err = f"error: {exc}", True
        result = {"content": [{"type": "text", "text": text}], "isError": err}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line))
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
