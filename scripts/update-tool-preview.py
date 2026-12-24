#!/usr/bin/env python3
"""Fetches a live MCP server's tools and writes them into a catalog entry's toolPreview.

The server is reached either directly (--url, --header) or through obot the way an agent
reaches it (--agent, --server): the agent container's openclaw.json holds the obot
/mcp-connect URL and the token obot already authorized, so no OAuth flow is needed here.

    scripts/update-tool-preview.py zapier.yml --agent oc-<id>-openclaw-gateway-1 --server zapier
    scripts/update-tool-preview.py bigquery.yml --url https://bigquery.googleapis.com/mcp --dry-run
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from mcp_preview import Session, print_preview, to_preview, write_entry


def from_agent(container: str, server: str) -> tuple[str, dict[str, str]]:
    config = json.loads(subprocess.check_output(
        ["docker", "exec", container, "cat", "/home/node/.openclaw/openclaw.json"]))
    servers = (config.get("mcp") or {}).get("servers") or {}
    matches = [name for name in servers if server in name]
    if len(matches) != 1:
        sys.exit(f"--server {server!r} matches {matches or 'nothing'} in {container}; servers: {list(servers)}")
    entry = servers[matches[0]]

    def resolve(value: str) -> str:
        def env(match: re.Match) -> str:
            return subprocess.check_output(["docker", "exec", container, "printenv", match.group(1)], text=True).strip()
        return re.sub(r"\$\{(\w+)\}", env, value)

    url = entry["url"].replace("host.docker.internal", "localhost")
    return url, {key: resolve(value) for key, value in (entry.get("headers") or {}).items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("entry", type=Path, help="catalog entry to update, e.g. zapier.yml")
    parser.add_argument("--url", help="MCP endpoint to call directly")
    parser.add_argument("--header", action="append", default=[], metavar="'Name: value'")
    parser.add_argument("--agent", help="agent gateway container whose openclaw.json reaches the server through obot")
    parser.add_argument("--server", help="substring of the server name in that openclaw.json, e.g. zapier")
    parser.add_argument("--dry-run", action="store_true", help="print the tools instead of writing the entry")
    args = parser.parse_args()

    if args.agent:
        if not args.server:
            parser.error("--agent needs --server")
        url, headers = from_agent(args.agent, args.server)
    elif args.url:
        url, headers = args.url, dict(h.split(":", 1) for h in args.header)
        headers = {k.strip(): v.strip() for k, v in headers.items()}
    else:
        parser.error("give --url or --agent")

    preview = to_preview(Session(url, headers).list_tools())
    if args.dry_run:
        print_preview(preview)
    else:
        write_entry(args.entry, preview)


if __name__ == "__main__":
    main()
