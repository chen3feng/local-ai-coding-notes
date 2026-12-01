#!/usr/bin/env python3
"""Round-2 hard coding tasks on the four oMLX models.

Usage:
    export OMLX_API_KEY=...
    python3 round2_run.py
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location("mc", HERE / "round1.py")
mc = importlib.util.module_from_spec(spec); spec.loader.exec_module(mc)
spec2 = importlib.util.spec_from_file_location("r2", HERE / "round2_tasks.py")
r2 = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(r2)

OUT_DIR = Path(mc.OUT_DIR)
LOG = OUT_DIR / "round2.log"
OUT = OUT_DIR / "round2_results.json"
QWEN38 = mc.QWEN38
QWEN36 = mc.QWEN36
INKLING = mc.INKLING
KAT = mc.KAT
MAX_TOKENS = 12288
BUDGET = 4096


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def run_tasks(mid, tag):
    log(f"=== round 2 {mid} ===")
    results = []
    raw_dir = mc.WORK / "raw_round2" / mid
    raw_dir.mkdir(parents=True, exist_ok=True)
    for task in r2.TASKS2:
        key = task["key"]
        try:
            r = mc.chat(mid, task["prompt"], MAX_TOKENS,
                        reasoning_effort="medium", thinking_budget=BUDGET)
        except Exception as e:
            log(f"{key}: request failed: {e}")
            results.append({"task": key, "error": str(e)[:400]})
            continue
        text = r["content"]
        source = text if "```" in text else text + "\n" + r["reasoning"]
        (raw_dir / f"{key}.txt").write_text(
            f"--- content ---\n{text}\n\n--- reasoning ---\n{r['reasoning']}")
        blocks, mode = mc.extract_blocks(source)
        best = None
        attempts = []
        for i, block in enumerate(blocks[:4]):
            if len(block.strip()) < 20:
                continue
            res = mc.run_tests(block, task["tests"],
                               mc.WORK / "run_round2" / mid / key / f"try{i}",
                               timeout=60)
            attempts.append(res)
            score = (res.get("run", 0) - res.get("failures", 0)
                     - res.get("errors", 0))
            if best is None or score > best[0]:
                best = (score, i, res)
            if res.get("run") and not res.get("failures") and not res.get("errors"):
                break
        if best is None:
            entry = {"task": key, "success": False, "pass_rate": 0.0,
                     "attempts": attempts, "mode": mode}
        else:
            score, idx, res = best
            ran = max(1, res.get("run", 0))
            entry = {
                "task": key,
                "success": bool(res.get("run") and not res.get("failures")
                                and not res.get("errors")),
                "pass_rate": round(max(0, score) / ran, 3),
                "block_index": idx,
                "attempts": attempts,
                "mode": mode,
                "finish_reason": r["finish_reason"],
                "completion_tokens": (r["usage"] or {}).get("completion_tokens"),
                "elapsed_s": r["elapsed_s"],
                "detail": (res.get("detail") or "")[:400],
            }
        results.append(entry)
        log(f"{key}: success={entry['success']} pass={entry.get('pass_rate')} "
            f"out={entry.get('completion_tokens')} elapsed={entry.get('elapsed_s')}s "
            f"finish={entry.get('finish_reason')}")
    return results


def main():
    LOG.write_text("")
    log("=== round 2 start ===")
    if not mc.wait_idle(10.0):
        log("engine never idle")
        return 2
    tok = None
    payload = {"tasks": [t["key"] for t in r2.TASKS2], "models": {}}

    def ensure_loaded(mid):
        m = mc.model_info(mid) or {}
        if m.get("loaded"):
            return True, None
        return mc.load_with_retry(mid)

    # Qwen3.8 first (currently loaded and pinned)
    ok, err = ensure_loaded(QWEN38)
    if ok:
        payload["models"][QWEN38] = {"mode": "splash+dflash",
                                     "results": run_tasks(QWEN38, "qwen38")}
        mc.put_settings(QWEN38, {"is_pinned": False})
        mc.unload(QWEN38)
    else:
        payload["models"][QWEN38] = {"load_error": err}

    for mid, mode in ((QWEN36, "splash+dflash"), (INKLING, "native+mtp"),
                      (KAT, "splash+dflash")):
        ok, err = ensure_loaded(mid)
        if ok:
            payload["models"][mid] = {"mode": mode,
                                      "results": run_tasks(mid, mid.split("-")[0].lower())}
            mc.unload(mid)
        else:
            log(f"{mid} load failed: {err}")
            payload["models"][mid] = {"load_error": err}
        time.sleep(3)

    log("restoring Qwen3.8")
    mc.put_settings(QWEN38, {"is_pinned": True, "is_default": True})
    ok, err = mc.load_with_retry(QWEN38)
    log(f"Qwen3.8 restored loaded={ok}")
    m = mc.model_info(QWEN38) or {}
    payload["final_state"] = {"loaded": m.get("loaded"),
                              "pinned": m.get("pinned"),
                              "default": m.get("is_default")}
    OUT.write_text(json.dumps(payload, indent=2))
    log(f"results written to {OUT}")
    log("=== done ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
