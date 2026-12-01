#!/usr/bin/env python3
"""Apply DFlash2 speculative-decoding settings to an oMLX model.

Usage:
    export OMLX_API_KEY=...
    python3 apply_dflash.py --model Qwen3.8-27B-4bit \\
        --draft ~/.omlx/models/incoai/Qwen3.8-27B-DFlash2
"""

import argparse
import http.cookiejar
import json
import os
import urllib.error
import urllib.request


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--draft", required=True, help="path to the DFlash2 draft model")
    ap.add_argument("--url", default="http://127.0.0.1:8086")
    ap.add_argument("--key", default=os.environ.get("OMLX_API_KEY", ""))
    args = ap.parse_args()

    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path, method, payload):
        req = urllib.request.Request(
            args.url + path,
            data=json.dumps(payload).encode(),
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with opener.open(req, timeout=120) as response:
                return response.status, response.read().decode()[:500]
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()[:800]

    print("login:", call("/admin/api/login", "POST",
                         {"api_key": args.key, "remember": True}))

    settings = {
        "dflash_enabled": True,
        "dflash_draft_model": os.path.expanduser(args.draft),
        "dflash_draft_quant_enabled": True,
        "dflash_draft_quant_weight_bits": 4,
        "dflash_draft_quant_activation_bits": 16,
        "dflash_draft_quant_group_size": 64,
        "dflash_in_memory_cache": True,
        "dflash_in_memory_cache_max_entries": 4,
        "dflash_ssd_cache": True,
        "dflash_block_size": 8,
        "dflash_verify_mode": "adaptive",
        "turboquant_kv_enabled": True,
        "turboquant_kv_bits": 4,
        "turboquant_skip_last": True,
        "is_pinned": True,
    }
    print("settings:", call(f"/admin/api/models/{args.model}/settings", "PUT", settings))


if __name__ == "__main__":
    main()
