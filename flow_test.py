#!/usr/bin/env python3
"""End-to-end OAuth + MCP flow test for a pc-mcp server.

Usage: flow_test.py <base_url> <password_file>
Performs discovery, dynamic client registration, password login,
authorization-code + PKCE exchange, then MCP initialize / tools/list /
run_command. Prints PASS/FAIL lines only; never prints secrets.
"""
import base64
import hashlib
import json
import secrets
import sys
import urllib.parse

import httpx

base = sys.argv[1].rstrip("/")
password = open(sys.argv[2]).read().strip()
redirect_uri = "http://127.0.0.1:9999/callback"
resource = base + "/mcp"


def sse_json(resp):
    text = resp.text
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(text)


with httpx.Client(base_url=base, follow_redirects=False, timeout=30) as c:
    r = c.get("/.well-known/oauth-authorization-server")
    print("discovery:", r.status_code)
    meta = r.json()

    r = c.post(
        "/register",
        json={
            "client_name": "flow-test",
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "client_secret_basic",
        },
    )
    print("register:", r.status_code)
    reg = r.json()
    client_id = reg["client_id"]
    client_secret = reg["client_secret"]

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    auth_params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "teststate",
        "resource": resource,
    }
    authorize_url = base + "/authorize?" + urllib.parse.urlencode(auth_params)

    # Login gate: POST password, next = authorize URL (decoded form).
    r = c.post("/login", data={"password": password, "next": authorize_url})
    print("login:", r.status_code)
    assert r.status_code in (302, 303), r.text[:200]

    r = c.get(authorize_url)
    print("authorize:", r.status_code)
    assert r.status_code in (302, 303), r.text[:300]
    loc = r.headers["location"]
    q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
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
    print("token:", r.status_code)
    assert r.status_code == 200, r.text[:300]
    tok = r.json()
    print("expires_in:", tok.get("expires_in"))
    access = tok["access_token"]

    headers = {
        "Authorization": f"Bearer {access}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    r = c.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "flow-test", "version": "0.1"},
            },
        },
    )
    print("mcp initialize:", r.status_code)
    assert r.status_code == 200, r.text[:300]
    session_id = r.headers.get("mcp-session-id")
    if session_id:
        headers["mcp-session-id"] = session_id
    c.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})

    r = c.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = sse_json(r)["result"]["tools"]
    print("tools:", [t["name"] for t in tools])

    r = c.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "run_command", "arguments": {"command": "hostname && whoami"}},
        },
    )
    out = sse_json(r)["result"]["content"][0]["text"]
    print("run_command result:", out[:200])

    # Stateless check: a fresh tools/call with no session id must work.
    bare = {
        "Authorization": f"Bearer {access}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    r = c.post(
        "/mcp",
        headers=bare,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "system_info", "arguments": {}},
        },
    )
    print("stateless tools/call (no session):", r.status_code)
    assert r.status_code == 200, r.text[:300]
print("FLOW TEST PASS")
