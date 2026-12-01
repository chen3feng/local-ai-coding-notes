#!/usr/bin/env python3
"""Throughput benchmark for an oMLX model: TTFT, decode speed, long prefill.

Usage:
    export OMLX_API_KEY=...            # ~/.omlx/settings.json -> auth.api_key
    python3 bench_chat.py --model Qwen3.8-27B-4bit
    python3 bench_chat.py --model Qwen3.6-35B-A3B-oQ4e-mtp --url http://127.0.0.1:8086
"""

import argparse
import json
import os
import time
import urllib.request


def run(url, key, model, text, max_tokens, label):
    """Stream one completion and print TTFT / decode throughput."""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": True,
    }).encode()
    req = urllib.request.Request(
        url + "/v1/chat/completions",
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    t0 = time.time()
    ttft = None
    tokens = 0
    with urllib.request.urlopen(req, timeout=3600) as response:
        for line in response:
            if not line.startswith(b"data: "):
                continue
            payload = line[6:].strip()
            if payload == b"[DONE]":
                break
            chunk = json.loads(payload)
            delta = chunk["choices"][0].get("delta", {})
            if delta.get("content"):
                if ttft is None:
                    ttft = time.time() - t0
                tokens += 1
    total = time.time() - t0
    if tokens and ttft is not None:
        print(f"[{label}] tokens={tokens}  TTFT={ttft:.3f}s  "
              f"total={total:.2f}s  decode={tokens / max(total - ttft, 1e-6):.1f} tok/s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--url", default="http://127.0.0.1:8086")
    ap.add_argument("--key", default=os.environ.get("OMLX_API_KEY", ""))
    args = ap.parse_args()

    filler = ("人工智能是计算机科学的一个分支,它企图了解智能的实质,"
              "并生产出一种新的能以人类智能相似的方式做出反应的智能机器。") * 60

    run(args.url, args.key, args.model, "你好", 16, "warmup")
    run(args.url, args.key, args.model, "写一篇关于秋天的散文。", 400, "decode-400")
    run(args.url, args.key, args.model,
        "请总结以下材料的主题,用一句话回答:\n\n" + filler, 64, "long-prefill")


if __name__ == "__main__":
    main()
