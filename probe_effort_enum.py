# -*- coding: utf-8 -*-
"""
Narrow probe: which effort enum does gpt-5.6-sol's `reasoning` schema accept?

Deliberately does NOT go through KiroAuthManager: it reads the current access
token straight out of the kiro-cli SQLite (read-only) so it can never trigger a
token refresh and never rotate the refresh token out from under the running
gateway.
"""
import asyncio, json, pathlib, sqlite3, sys, uuid

sys.path.insert(0, "/Users/joung/orca/workspaces/kiro-gateway/gpt용-개선")
import httpx
from kiro.utils import get_machine_fingerprint

DB = pathlib.Path.home() / "Library/Application Support/kiro-cli/data.sqlite3"
MODEL = "gpt-5.6-sol"


def load_auth():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    tok = None
    for (v,) in con.execute("SELECT value FROM auth_kv WHERE key LIKE '%token%'"):
        tok = json.loads(v)
    arn = None
    for (v,) in con.execute("SELECT value FROM state WHERE key = 'api.codewhisperer.profile'"):
        arn = json.loads(v)["arn"]
    return tok["access_token"], tok["expires_at"], arn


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


async def probe(client, token, arn, amrf, label):
    payload = {
        "conversationState": {
            "chatTriggerType": "MANUAL",
            "conversationId": f"probe-effort-{uuid.uuid4()}",
            "currentMessage": {"userInputMessage": {
                "content": "hi", "modelId": MODEL, "origin": "AI_EDITOR"}},
        },
        "profileArn": arn,
    }
    if amrf is not None:
        payload["additionalModelRequestFields"] = amrf
    try:
        r = await client.post(
            f"https://runtime.us-east-1.kiro.dev/generateAssistantResponse",
            headers=headers(token), content=json.dumps(payload).encode(),
        )
    except Exception as e:
        print(f"{label:38} ERR {type(e).__name__}: {e}")
        return
    if r.status_code == 200:
        print(f"{label:38} 200 ACCEPTED")
        await r.aclose()
        return
    try:
        msg = r.json().get("message", "")
    except Exception:
        msg = r.content[:300].decode("utf-8", "ignore")
    print(f"{label:38} {r.status_code}: {msg[:400]}")


async def main():
    token, exp, arn = load_auth()
    print(f"token expires_at: {exp}")
    print(f"profileArn:       {arn}")
    print(f"model:            {MODEL}\n")
    async with httpx.AsyncClient(timeout=30) as client:
        # 1) invalid value -> the 400 should name the accepted enum
        await probe(client, token, arn, {"reasoning": {"effort": "__BAD__"}},
                    "reasoning/__BAD__ (enum reveal)")
        # 2) the value hermes actually sends
        await probe(client, token, arn, {"reasoning": {"effort": "xhigh"}},
                    "reasoning/xhigh (hermes default)")
        # 3) the other Anthropic-only value
        await probe(client, token, arn, {"reasoning": {"effort": "max"}},
                    "reasoning/max")
        # 4) a value that is certainly in the OpenAI enum, as a control
        await probe(client, token, arn, {"reasoning": {"effort": "high"}},
                    "reasoning/high (control)")


asyncio.run(main())
