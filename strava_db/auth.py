"""Read-only OAuth with a local callback and rotating refresh token."""

import json
import os
import secrets
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

TOKEN_LOCK = Lock()
TOKEN = Path(".strava-token.json")
SCOPES = {"read", "read_all", "profile:read_all", "activity:read_all"}


def authorize(client_id):
    state = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if url.path != "/callback" or params.get("state") != [state]:
                self.send_error(400)
                return
            result.update({k: v[0] for k, v in params.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Return to your terminal to check the sync status.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        query = urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "state": state,
                "scope": ",".join(sorted(SCOPES)),
                "approval_prompt": "force",
                "redirect_uri": f"http://127.0.0.1:{server.server_port}/callback",
            }
        )
        url = f"https://www.strava.com/oauth/authorize?{query}"
        print(f"Authorize read access in your browser. If needed, open\n{url}", flush=True)
        webbrowser.open(url)
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in result or not SCOPES <= set(result.get("scope", "").split(",")):
        raise ValueError("Authorization timed out or required read permissions were declined.")
    return result["code"]


def request(req, *, allow_missing=False):
    for attempt in range(3):
        try:
            with urlopen(req, timeout=30) as response:
                return json.load(response)
        except HTTPError as err:
            if err.code == 404 and allow_missing:
                return {}
            if err.code == 429:
                raise RuntimeError("Strava rate limit reached. Retry later to resume.") from err
            if err.code in (400, 401, 403):
                raise RuntimeError(
                    f"Strava HTTP {err.code}. Check .env and permissions. "
                    "Remove .strava-token.json to authorize again."
                ) from err
            if err.code < 500 or attempt == 2:
                raise RuntimeError(f"Strava HTTP {err.code}. Retry to resume.") from err
        except (URLError, TimeoutError) as err:
            if attempt == 2:
                raise RuntimeError("Could not reach Strava. Retry to resume.") from err
        time.sleep(2**attempt)


def access_token():
    config = {}
    if Path(".env").exists():
        for line in Path(".env").read_text().splitlines():
            key, _, value = line.partition("=")
            config[key.strip()] = value.strip().strip("\"'")
    config.update(os.environ)
    client = config.get("STRAVA_CLIENT_ID")
    secret = config.get("STRAVA_CLIENT_SECRET")
    if not client or not secret:
        raise ValueError("Copy .env.example to .env and set STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET.")
    token = json.loads(TOKEN.read_text()) if TOKEN.exists() else {}
    if token.get("client_id") != client:
        token = {}
    if token.get("expires_at", 0) > time.time() + 300:
        return token["access_token"]
    form = {"client_id": client, "client_secret": secret}
    if token.get("refresh_token"):
        form.update(grant_type="refresh_token", refresh_token=token["refresh_token"])
    else:
        form.update(grant_type="authorization_code", code=authorize(client))
    data = request(Request("https://www.strava.com/oauth/token", data=urlencode(form).encode()))
    token = {key: data[key] for key in ("access_token", "refresh_token", "expires_at")}
    with tempfile.NamedTemporaryFile("w", dir=".", prefix=".strava-", delete=False) as f:
        json.dump(dict(token, client_id=client), f)
    os.replace(f.name, TOKEN)
    return token["access_token"]


def get(path, **params):
    url = f"https://www.strava.com/api/v3/{path}?{urlencode(params)}"
    with TOKEN_LOCK:
        token = access_token()
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    return request(req, allow_missing=path.endswith("/streams"))
