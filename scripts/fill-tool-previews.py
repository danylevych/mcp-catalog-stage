#!/usr/bin/env python3
"""Reads the tools of remote catalog entries from their servers and writes them into toolPreview.

Each server is asked without credentials first. One that answers 401 needs an account: with
--login the script opens its sign-in page in the browser, one entry at a time. Entries that
cannot be read this way (containers, hosted servers, a URL built from variables, an OAuth
client only an admin has) are listed with the reason and left alone.

    scripts/fill-tool-previews.py                                     entries with no tools
    scripts/fill-tool-previews.py --login calendly.yml hugging-face.yml
    scripts/fill-tool-previews.py --all --dry-run                     compare the whole catalog
"""
import argparse
import importlib.util
import sys
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from mcp_preview import Session, to_preview, write_entry

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = {"User-Agent": "mcp-catalog-tool-preview/1"}


def load_sign_in():
    spec = importlib.util.spec_from_file_location("oauth_tool_preview", Path(__file__).with_name("oauth-tool-preview.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.sign_in


def skip_reason(entry: dict) -> str | None:
    if entry.get("runtime") != "remote":
        return f"runtime is {entry.get('runtime')}, there is no server to ask"
    if str((entry.get("metadata") or {}).get("hostedmcp", "")).lower() == "true":
        return "hosted by obot, its address is set per deployment"
    if not (entry.get("remoteConfig") or {}).get("fixedURL"):
        return "the URL is built from variables"
    return None


def fetch(url: str, token: str | None = None) -> list[dict]:
    headers = {**USER_AGENT, **({"Authorization": f"Bearer {token}"} if token else {})}
    return to_preview(Session(url, headers).list_tools())


def ask(url: str) -> tuple[list[dict] | None, str | None]:
    """Returns the tools, or (None, "login") when the server wants an account, or (None, error)."""
    try:
        return fetch(url), None
    except urllib.error.HTTPError as error:
        return None, "login" if error.code in (401, 403) else f"HTTP {error.code}"
    except (SystemExit, OSError, ValueError, KeyError) as error:
        return None, str(error) or type(error).__name__


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("entries", nargs="*", type=Path, help="entries to fill (default: those with no toolPreview)")
    parser.add_argument("--all", action="store_true", help="every entry in the catalog")
    parser.add_argument("--login", action="store_true", help="sign in through the browser where the server asks for it")
    parser.add_argument("--allow-fewer", action="store_true", help="write even when the server lists fewer tools than the entry")
    parser.add_argument("--dry-run", action="store_true", help="report the changes without writing them")
    args = parser.parse_args()
    if args.all and args.entries:
        parser.error("give entries or --all, not both")

    paths = args.entries or sorted(ROOT.glob("*.yml"))
    entries = {path: yaml.safe_load(path.read_text()) for path in paths}
    if not args.entries and not args.all:
        entries = {path: entry for path, entry in entries.items() if not entry.get("toolPreview")}
    if not entries:
        print("every entry has a toolPreview; name entries or pass --all to refresh them")
        return 0

    reasons = {path: skip_reason(entry) for path, entry in entries.items()}
    readable = [path for path, reason in reasons.items() if not reason]
    with ThreadPoolExecutor(8) as pool:
        answers = dict(zip(readable, pool.map(lambda path: ask(entries[path]["remoteConfig"]["fixedURL"]), readable)))

    failed = False
    for path, entry in entries.items():
        if reasons[path]:
            print(f"skipped  {path.name}: {reasons[path]}")
            continue
        remote = entry["remoteConfig"]
        tools, problem = answers[path]
        if problem == "login":
            if remote.get("staticOAuthRequired"):
                print(f"skipped  {path.name}: needs the OAuth client an admin configures")
                continue
            if not args.login:
                print(f"skipped  {path.name}: needs an account, run with --login")
                continue
            print(f"sign in  {path.name}", flush=True)
            try:
                tools, problem = fetch(remote["fixedURL"], load_sign_in()(remote["fixedURL"])), None
            except (SystemExit, OSError, ValueError, KeyError) as error:
                problem = str(error) or type(error).__name__
        if problem or not tools:
            print(f"failed   {path.name}: {problem or 'the server listed no tools'}")
            failed = True
            continue

        old = entry.get("toolPreview") or []
        old_names, new_names = {tool["name"] for tool in old}, {tool["name"] for tool in tools}
        change = f"{len(old)} -> {len(tools)} tools, +{len(new_names - old_names)} -{len(old_names - new_names)}"
        if tools == old:
            print(f"same     {path.name}: {len(tools)} tools")
        elif len(tools) < len(old) and not args.allow_fewer:
            print(f"kept     {path.name}: {change}; pass --allow-fewer to write it")
        elif args.dry_run:
            print(f"would    {path.name}: {change}")
        else:
            write_entry(path, tools)
            print(f"written  {path.name}: {change}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
