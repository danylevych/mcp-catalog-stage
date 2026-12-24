#!/usr/bin/env python3
"""Signs in to Zapier MCP, lists its tools, and writes them into zapier.yml's toolPreview.

Zapier registers OAuth clients dynamically and accepts a localhost redirect, so the script
runs the whole flow itself: it opens Zapier's sign-in page in the browser and receives the
code on a local port. A connection token from mcp.zapier.com skips the browser (--token or
ZAPIER_MCP_TOKEN).

    scripts/zapier-tool-preview.py --dry-run
    scripts/zapier-tool-preview.py
"""
import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import sys
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from mcp_preview import Session, print_preview, to_preview, write_entry

MCP_URL = "https://mcp.zapier.com/api/v1/connect"
ISSUER = "https://mcp.zapier.com"
ENTRY = Path(__file__).resolve().parent.parent / "zapier.yml"


def post_json(url: str, body: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def post_form(url: str, body: dict) -> dict:
    request = urllib.request.Request(url, data=urllib.parse.urlencode(body).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def sign_in() -> str:
    with urllib.request.urlopen(f"{ISSUER}/.well-known/oauth-authorization-server", timeout=30) as response:
        metadata = json.load(response)

    received: dict[str, str] = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            received.update(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query)))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Signed in to Zapier. You can close this tab.".encode())

        def log_message(self, *_):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Callback)
    redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"

    client = post_json(metadata["registration_endpoint"], {
        "client_name": "mcp-catalog-stage tool preview",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    })

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    authorize_url = metadata["authorization_endpoint"] + "?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "scope": "openid profile email",
        "resource": MCP_URL,
    })
    print(f"Sign in to Zapier in the browser. If it did not open:\n{authorize_url}", file=sys.stderr)
    webbrowser.open(authorize_url)

    while "code" not in received and "error" not in received:
        server.handle_request()
    server.server_close()
    if "error" in received:
        sys.exit(f"Zapier refused the sign-in: {received}")
    if received.get("state") != state:
        sys.exit("OAuth state mismatch; not using this code")

    token = post_form(metadata["token_endpoint"], {
        "grant_type": "authorization_code",
        "code": received["code"],
        "redirect_uri": redirect_uri,
        "client_id": client["client_id"],
        "code_verifier": verifier,
        "resource": MCP_URL,
    })
    return token["access_token"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--token", default=os.environ.get("ZAPIER_MCP_TOKEN"),
                        help="connection token from mcp.zapier.com instead of signing in (env ZAPIER_MCP_TOKEN)")
    parser.add_argument("--entry", type=Path, default=ENTRY, help=f"catalog entry to update (default {ENTRY.name})")
    parser.add_argument("--dry-run", action="store_true", help="print the tools instead of writing the entry")
    args = parser.parse_args()

    token = args.token or sign_in()
    preview = to_preview(Session(MCP_URL, {"Authorization": f"Bearer {token}"}).list_tools())
    if not preview:
        sys.exit("Zapier returned no tools; toolPreview left unchanged")
    if args.dry_run:
        print_preview(preview)
    else:
        write_entry(args.entry, preview)


if __name__ == "__main__":
    main()
