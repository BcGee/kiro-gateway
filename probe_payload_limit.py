# -*- coding: utf-8 -*-
"""
Find the real upstream payload size limit and, more importantly, the FAILURE MODE.

config.py claims "Kiro API rejects > ~615KB with cryptic 400 error". The gateway
runs with AUTO_TRIM_PAYLOAD=false, so oversized payloads are sent as-is. A real
captured payload was 735,207 bytes. The question this answers:

  - where is the boundary, really?
  - does crossing it produce a 400, a 500, or a stream that dies mid-body?

The 500 case matters most: the production log shows 29 unexplained HTTP 500s.

Reads the access token straight out of kiro-cli SQLite (read-only) so it can
never trigger a refresh and rotate the running gateway's token.
"""
import asyncio, json, pathlib, sqlite3, sys, uuid

sys.path.insert(0, "/Users/joung/orca/workspaces/kiro-gateway/gpt용-개선")
import httpx
from kiro.utils import get_machine_fingerprint

DB = pathlib.Path.home() / "Library/Application Support/kiro-cli/data.sqlite3"
MODEL = "claude-opus-4.8"
URL = "https://runtime.us-east-1.kiro.dev/generateAssistantResponse"


def load_auth():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    tok = None
    for (v,) in con.execute("SELECT value FROM auth_kv WHERE key LIKE '%token%'"):
        tok = json.loads(v)
    arn = None
    for (v,) in con.execute("SELECT value FROM state WHERE key = 'api.codewhisperer.profile'"):
        arn = json.loads(v)["arn"]
    return tok["access_token"], arn


def headers(token):
    fp = get_machine_fingerprint()
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/x-amz-json-1.0",
        "x-amz-target": "AmazonCodeWhispererStreamingService.GenerateAssistantResponse",
        "User-Agent": f"aws-sdk-js/1.0.27 ua/2.1 os/win32#10.0.19044 lang/js md/nodejs#22.21.1 api/codewhispererstreaming#1.0.27 m/E KiroIDE-0.7.45-{fp}",
        "x-amz-user-agent": f"aws-sdk-js/1.0.27 KiroIDE-0.7.45-{fp}",
        "x-amzn-codewhisperer-optout": "true",
        "x-amzn-kiro-agent-mode": "vibe",
        "amz-sdk-invocation-id": str(uuid.uuid4()),
        "amz-sdk-request": "attempt=1; max=3",
    }


def build_payload(arn, target_bytes):
    """Realistic shape, padded via history until the encoded payload hits target."""
    payload = {
        "conversationState": {
            "chatTriggerType": "MANUAL",
            "conversationId": f"probe-size-{uuid.uuid4()}",
            "history": [],
            "currentMessage": {"userInputMessage": {
                "content": "Reply with the single word: ok",
                "modelId": MODEL,
                "origin": "AI_EDITOR",
            }},
        },
        "profileArn": arn,
    }
    hist = payload["conversationState"]["history"]
    # ~4KB per turn pair, then a final fine-grained pad
    block = "x" * 2000
    while True:
        size = len(json.dumps(payload, separators=(",", ":")).encode())
        if size >= target_bytes:
            break
        remaining = target_bytes - size
        if remaining < 4200:
            pad = "y" * max(0, remaining - 200)
            hist.append({"userInputMessage": {
                "content": pad, "modelId": MODEL, "origin": "AI_EDITOR"}})
            hist.append({"assistantResponseMessage": {"content": "ok"}})
            break
        hist.append({"userInputMessage": {
            "content": block, "modelId": MODEL, "origin": "AI_EDITOR"}})
        hist.append({"assistantResponseMessage": {"content": block}})
    return payload


async def probe(client, token, arn, target):
    payload = build_payload(arn, target)
    body = json.dumps(payload, separators=(",", ":")).encode()
    actual = len(body)
    try:
        r = await client.post(URL, headers=headers(token), content=body)
    except Exception as e:
        print(f"{actual:>9,} bytes  ->  EXC {type(e).__name__}: {str(e)[:120]}")
        return
    if r.status_code == 200:
        # Read a little of the stream to see whether it actually produces output
        got = 0
        try:
            async for chunk in r.aiter_bytes():
                got += len(chunk)
                if got > 400:
                    break
        except Exception as e:
            print(f"{actual:>9,} bytes  ->  200 then {type(e).__name__} after {got}B")
            return
        finally:
            await r.aclose()
        print(f"{actual:>9,} bytes  ->  200 OK (stream produced {got}+ bytes)")
        return
    try:
        msg = r.json().get("message", "")
    except Exception:
        msg = r.content[:200].decode("utf-8", "ignore")
    print(f"{actual:>9,} bytes  ->  {r.status_code}: {msg[:160]}")


async def main():
    token, arn = load_auth()
    print(f"model: {MODEL}\nprofileArn: {arn}\n")
    print("payload size          result")
    print("-" * 78)
    targets = [300_000, 500_000, 590_000, 615_000, 640_000, 700_000, 735_000, 900_000]
    async with httpx.AsyncClient(timeout=60) as client:
        for t in targets:
            await probe(client, token, arn, t)


asyncio.run(main())
