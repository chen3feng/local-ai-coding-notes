#!/usr/bin/env python3
"""Per-model statistics for a magpie routing JSONL log.

Generated in one shot by Qwen3.6-35B-A3B-oQ4e-mtp (local, oMLX) as a real-task
test: the model was asked for a stdlib-only CLI under 80 lines. It ran correctly
on first try; only the percentile definition was relaxed from nearest-rank to
nearest-index.

Usage:
    python3 routing_stats.py --file ~/.config/magpie/routing/2026-11-25.jsonl --top 8
"""

import argparse
import json
import os
import sys


def p_rank(sorted_vals, p):
    """Nearest-index percentile of an already-sorted list."""
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, int(p * len(sorted_vals))))
    return sorted_vals[idx]


def collect(path):
    """Group log records by model and accumulate counters."""
    groups = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            model = obj.get("model")
            if not model:
                continue
            group = groups.setdefault(model, {"reqs": 0, "ok": 0, "ms": [], "out": 0})
            group["reqs"] += 1
            if obj.get("status") == 200:
                group["ok"] += 1
            ms = obj.get("ms")
            if isinstance(ms, (int, float)):
                group["ms"].append(ms)
            out = obj.get("out")
            if isinstance(out, (int, float)):
                group["out"] += out
    return groups


def summarize(groups):
    """Turn per-model counters into printable rows."""
    rows = []
    for model, group in groups.items():
        reqs = group["reqs"]
        ms_sorted = sorted(group["ms"])
        total_ms = sum(group["ms"])
        rows.append((
            model,
            reqs,
            (group["ok"] / reqs * 100) if reqs else 0.0,
            p_rank(ms_sorted, 0.5),
            p_rank(ms_sorted, 0.95),
            group["out"],
            (group["out"] / (total_ms / 1000)) if total_ms > 0 else 0.0,
        ))
    rows.sort(key=lambda row: row[1], reverse=True)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--top", type=int, default=10)
    args = ap.parse_args()

    if not os.path.isfile(args.file):
        print(f"Error: file not found: {args.file}", file=sys.stderr)
        sys.exit(1)

    groups = collect(args.file)
    rows = summarize(groups)[:args.top]

    header = (f"{'model':<20} {'reqs':>6} {'ok%':>6} {'p50ms':>8} "
              f"{'p95ms':>8} {'out':>10} {'tok/s':>8}")
    print(header)
    print("-" * len(header))
    for model, reqs, ok_rate, p50, p95, total_out, tok_s in rows:
        print(f"{model:<20} {reqs:>6} {ok_rate:>6.1f} {p50:>8.1f} {p95:>8.1f} "
              f"{total_out:>10} {tok_s:>8.1f}")

    print(f"total requests: {sum(group['reqs'] for group in groups.values())}")


if __name__ == "__main__":
    main()
