#!/usr/bin/env python3
"""Signs in to a remote OAuth MCP server, lists its tools, and writes them into the entry's toolPreview.

Works for servers that register OAuth clients dynamically (DCR) and accept a localhost
redirect, as Zapier, Amplitude, Grafana Cloud, Atlassian and BrowserStack do. The endpoint is the entry's
remoteConfig.fixedURL; the authorization server is found from the endpoint's 401 response.
The script opens the sign-in page in the browser and receives the code on a local port.
A bearer token skips the browser (--token).

    scripts/oauth-tool-preview.py amplitude.yml --dry-run
    scripts/oauth-tool-preview.py zapier.yml
"""
import argparse
import base64
import hashlib
import http.server
import json
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import yaml

from mcp_preview import Session, print_preview, to_preview, write_entry

# Calendly refuses urllib's default User-Agent with a 403.
USER_AGENT = {"User-Agent": "mcp-catalog-tool-preview/1"}
PASTE_REDIRECT = "https://localhost/callback"


def get_json(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=USER_AGENT), timeout=30) as response:
        return json.load(response)


def post(url: str, body: dict, form: bool = False) -> dict:
    data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
    content_type = "application/x-www-form-urlencoded" if form else "application/json"
    request = urllib.request.Request(url, data=data, headers={**USER_AGENT, "Content-Type": content_type}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        sys.exit(f"POST {url} failed: {error.code} {error.read().decode()[:500]}")


def discover(mcp_url: str) -> tuple[dict, dict]:
    request = urllib.request.Request(mcp_url, data=b"{}", method="POST", headers={
        **USER_AGENT, "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    try:
        urllib.request.urlopen(request, timeout=30)
        sys.exit(f"{mcp_url} answered without authentication; use --token or update-tool-preview.py --url")
    except urllib.error.HTTPError as error:
        challenge = error.headers.get("WWW-Authenticate", "")
    match = re.search(r'resource_metadata="([^"]+)"', challenge)
    if match:
        resource = get_json(match.group(1))
    else:
        origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(mcp_url))
        resource = get_json(f"{origin}/.well-known/oauth-protected-resource")
    issuer = resource["authorization_servers"][0].rstrip("/")
    parsed = urllib.parse.urlparse(issuer)
    candidates = [f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-authorization-server{parsed.path}",
                  f"{issuer}/.well-known/oauth-authorization-server",
                  f"{issuer}/.well-known/openid-configuration"]
    for url in candidates:
        try:
            return resource, get_json(url)
        except urllib.error.HTTPError:
            continue
    sys.exit(f"no authorization server metadata at {candidates}")


def register(endpoint: str, redirect_uri: str) -> dict:
    return post(endpoint, {
        "client_name": "mcp-catalog-stage tool preview",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    })


def sign_in(mcp_url: str) -> str:
    resource, metadata = discover(mcp_url)
    if "registration_endpoint" not in metadata:
        sys.exit(f"{metadata.get('issuer')} does not support dynamic client registration; use --token")

    received: dict[str, str] = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            received.update(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query)))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Signed in. You can close this tab.".encode())

        def log_message(self, *_):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Callback)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"

    paste = False
    try:
        client = register(metadata["registration_endpoint"], redirect_uri)
    except SystemExit as error:
        if "https" not in str(error).split("failed:", 1)[-1]:
            raise
        # Calendly refuses an http redirect, so nothing local can receive the code.
        redirect_uri, paste = PASTE_REDIRECT, True
        client = register(metadata["registration_endpoint"], redirect_uri)

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    params = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": resource.get("resource", mcp_url),
    }
    scopes = resource.get("scopes_supported") or metadata.get("scopes_supported")
    if scopes:
        params["scope"] = " ".join(scopes)
    authorize_url = metadata["authorization_endpoint"] + "?" + urllib.parse.urlencode(params)
    print(f"Sign in in the browser. If it did not open:\n{authorize_url}", file=sys.stderr)
    webbrowser.open(authorize_url)

    if paste:
        print("After signing in, the browser shows a page that cannot load. That is expected:\n"
              f"copy its whole address ({PASTE_REDIRECT}?code=...) and paste it here.", file=sys.stderr)
    while "code" not in received and "error" not in received:
        if paste:
            address = input("address: ").strip()
            received.update(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(address).query)))
        else:
            server.handle_request()
    server.server_close()
    if "error" in received:
        sys.exit(f"sign-in refused: {received}")
    if received.get("state") != state:
        sys.exit("OAuth state mismatch; not using this code")

    exchange = {
        "grant_type": "authorization_code",
        "code": received["code"],
        "redirect_uri": redirect_uri,
        "client_id": client["client_id"],
        "code_verifier": verifier,
        "resource": params["resource"],
    }
    # Some servers (BrowserStack) ignore the requested public client and issue a secret.
    if client.get("client_secret"):
        exchange["client_secret"] = client["client_secret"]
    token = post(metadata["token_endpoint"], exchange, form=True)
    return token["access_token"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("entry", type=Path, help="remote catalog entry, e.g. amplitude.yml")
    parser.add_argument("--url", help="MCP endpoint, when it differs from the entry's remoteConfig.fixedURL")
    parser.add_argument("--token", help="bearer token instead of signing in")
    parser.add_argument("--dry-run", action="store_true", help="print the tools instead of writing the entry")
    args = parser.parse_args()

    url = args.url or (yaml.safe_load(args.entry.read_text()).get("remoteConfig") or {}).get("fixedURL")
    if not url:
        parser.error(f"{args.entry} has no remoteConfig.fixedURL; pass --url")

    token = args.token or sign_in(url)
    preview = to_preview(Session(url, {**USER_AGENT, "Authorization": f"Bearer {token}"}).list_tools())
    if not preview:
        sys.exit("the server returned no tools; toolPreview left unchanged")
    if args.dry_run:
        print_preview(preview)
    else:
        write_entry(args.entry, preview)


if __name__ == "__main__":
    main()
