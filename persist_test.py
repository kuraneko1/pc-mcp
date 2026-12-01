#!/usr/bin/env python3
"""Persistence test for pc-mcp: OAuth state must survive a restart.

Usage:
  persist_test.py phase1 <base_url> <password_file> <state_file>
  persist_test.py phase2 <base_url> <state_file>

Phase 1 registers a client, runs the full auth flow and saves the
client + tokens. Restart the server, then phase 2 reuses the saved
access token and refresh token: both must still work.
Prints PASS/FAIL lines only; never prints secrets.
"""
import base64
import hashlib
import json
import secrets
import sys
import urllib.parse

import httpx


def sse_json(resp):
    text = resp.text
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(text)


def call_tool(base, access, name, arguments):
    headers = {
        "Authorization": f"Bearer {access}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with httpx.Client(base_url=base, timeout=30) as c:
        r = c.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
    return r


def phase1(base, password_file, state_file):
    password = open(password_file).read().strip()
    redirect_uri = "http://127.0.0.1:9999/callback"
    resource = base + "/mcp"
    with httpx.Client(base_url=base, follow_redirects=False, timeout=30) as c:
        r = c.post(
            "/register",
            json={
                "client_name": "persist-test",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "client_secret_basic",
            },
        )
        assert r.status_code == 201, r.text[:200]
        reg = r.json()
        client_id, client_secret = reg["client_id"], reg["client_secret"]

        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        auth_params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "persist",
            "resource": resource,
        }
        authorize_url = base + "/authorize?" + urllib.parse.urlencode(auth_params)
        r = c.post("/login", data={"password": password, "next": authorize_url})
        assert r.status_code in (302, 303), r.text[:200]
        r = c.get(authorize_url)
        assert r.status_code in (302, 303), r.text[:300]
        q = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)
        code = q["code"][0]

        r = c.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "client_id": client_id,
            },
            auth=(client_id, client_secret),
        )
        assert r.status_code == 200, r.text[:300]
        tok = r.json()

    state = {
        "client_id": client_id,
        "client_secret": client_secret,
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
    }
    with open(state_file, "w") as f:
        json.dump(state, f)

    r = call_tool(base, state["access_token"], "run_command", {"command": "hostname"})
    print("phase1 tools/call:", r.status_code)
    assert r.status_code == 200, r.text[:300]
    print("PHASE1 PASS (state saved)")


def phase2(base, state_file):
    state = json.load(open(state_file))

    r = call_tool(base, state["access_token"], "run_command", {"command": "hostname"})
    print("phase2 old access token tools/call:", r.status_code)
    assert r.status_code == 200, r.text[:300]

    with httpx.Client(base_url=base, timeout=30) as c:
        r = c.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": state["refresh_token"],
                "client_id": state["client_id"],
            },
            auth=(state["client_id"], state["client_secret"]),
        )
    print("phase2 refresh exchange:", r.status_code)
    assert r.status_code == 200, r.text[:300]
    new_access = r.json()["access_token"]

    r = call_tool(base, new_access, "run_command", {"command": "hostname"})
    print("phase2 refreshed token tools/call:", r.status_code)
    assert r.status_code == 200, r.text[:300]
    print("PHASE2 PASS (state survived restart)")


if __name__ == "__main__":
    if sys.argv[1] == "phase1":
        phase1(sys.argv[2].rstrip("/"), sys.argv[3], sys.argv[4])
    else:
        phase2(sys.argv[2].rstrip("/"), sys.argv[3])
