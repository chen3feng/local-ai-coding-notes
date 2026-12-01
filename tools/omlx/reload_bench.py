#!/usr/bin/env python3
"""Unload an oMLX model, reload it, then benchmark — measures cold-load impact.

Usage:
    export OMLX_API_KEY=...
    python3 reload_bench.py --model Qwen3.8-27B-4bit
"""

import argparse
import http.cookiejar
import json
import os
import time
import urllib.error
import urllib.request


def make_opener():
    """Cookie-aware opener; the admin API logs in with the API key."""
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(opener, url, path, method="POST", payload=None):
    """Call an oMLX admin endpoint and return (status, short body)."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=300) as response:
            return response.status, response.read().decode()[:300]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:300]


def bench(url, key, model, text, max_tokens, label):
    """Stream one completion and print TTFT / decode throughput."""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }).encode()
    req = urllib.request.Request(
        url + "/v1/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    t0 = time.time()
    ttft = None
    usage = None
    with urllib.request.urlopen(req, timeout=3600) as response:
        for line in response:
            if not line.startswith(b"data: "):
                continue
            payload = line[6:].strip()
            if payload == b"[DONE]":
                break
            chunk = json.loads(payload)
            if chunk.get("usage"):
                usage = chunk["usage"]
            if chunk["choices"] and chunk["choices"][0].get("delta", {}).get("content") and ttft is None:
                ttft = time.time() - t0
    total = time.time() - t0
    if usage:
        tokens = usage["completion_tokens"]
        print(f"[{label}] tokens={tokens}  TTFT={ttft:.2f}s  "
              f"decode={tokens / max(total - ttft, 1e-6):.1f} tok/s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--url", default="http://127.0.0.1:8086")
    ap.add_argument("--key", default=os.environ.get("OMLX_API_KEY", ""))
    args = ap.parse_args()

    opener = make_opener()
    print("login:", call(opener, args.url, "/admin/api/login",
                         payload={"api_key": args.key, "remember": True}))
    print("unload:", call(opener, args.url, f"/admin/api/models/{args.model}/unload"))
    time.sleep(4)
    print("load:", call(opener, args.url, f"/admin/api/models/{args.model}/load"))

    filler = ("人工智能是计算机科学的一个分支,它企图了解智能的实质,"
              "并生产出一种新的能以人类智能相似的方式做出反应的智能机器。") * 60

    bench(args.url, args.key, args.model, "你好", 16, "warmup")
    bench(args.url, args.key, args.model, "写一篇关于秋天的散文。", 400, "decode-400")
    bench(args.url, args.key, args.model,
          "请总结以下材料的主题,用一句话回答:\n\n" + filler, 64, "long-prefill")


if __name__ == "__main__":
    main()
