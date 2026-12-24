"""MCP tools/list client and the toolPreview writer the scripts in this directory share."""
import json
import sys
import urllib.request
from pathlib import Path

import yaml

PROTOCOL_VERSION = "2025-06-18"


class Session:
    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers}

    def post(self, body: dict) -> dict | None:
        request = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=self.headers, method="POST")
        with urllib.request.urlopen(request, timeout=60) as response:
            session_id = response.headers.get("Mcp-Session-Id")
            if session_id:
                self.headers["Mcp-Session-Id"] = session_id
            text = response.read().decode()
        if "id" not in body:
            return None
        for line in text.splitlines():
            if line.startswith("data:"):
                text = line[5:]
        message = json.loads(text)
        if "error" in message:
            sys.exit(f"{body['method']} failed: {message['error']}")
        return message["result"]

    def list_tools(self) -> list[dict]:
        self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "mcp-catalog-tool-preview", "version": "1"}}})
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools, cursor = [], None
        while True:
            result = self.post({"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                                "params": {"cursor": cursor} if cursor else {}})
            tools += result.get("tools", [])
            cursor = result.get("nextCursor")
            if not cursor:
                return tools


def to_preview(tools: list[dict]) -> list[dict]:
    preview = []
    for tool in tools:
        item = {"name": tool["name"], "description": (tool.get("description") or "").strip()}
        properties = (tool.get("inputSchema") or {}).get("properties") or {}
        if properties:
            item["params"] = {name: (spec.get("description") or "").strip() for name, spec in properties.items()}
        preview.append(item)
    return preview


def replace_tool_preview(text: str, preview: list[dict]) -> str:
    lines = text.rstrip("\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith("toolPreview:")), None)
    if start is not None:
        end = start + 1
        while end < len(lines) and (not lines[end] or lines[end][0] in " -"):
            end += 1
        del lines[start:end]
        insert_at = start
    else:
        insert_at = len(lines)
    block = yaml.safe_dump({"toolPreview": preview}, sort_keys=False, allow_unicode=True, width=10_000)
    lines[insert_at:insert_at] = block.rstrip("\n").split("\n")
    return "\n".join(lines) + "\n"


def write_entry(entry: Path, preview: list[dict]) -> None:
    yaml.safe_load(entry.read_text())
    updated = replace_tool_preview(entry.read_text(), preview)
    yaml.safe_load(updated)
    entry.write_text(updated)
    print(f"{entry}: {len(preview)} tools written to toolPreview", file=sys.stderr)


def print_preview(preview: list[dict]) -> None:
    for tool in preview:
        print(f"{tool['name']}: {', '.join(tool.get('params', {})) or '-'}")
    print(f"{len(preview)} tools", file=sys.stderr)
