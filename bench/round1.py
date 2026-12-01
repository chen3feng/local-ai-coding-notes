#!/usr/bin/env python3
"""Round-1 benchmark: speed plus eight spec-driven coding tasks.

Phase 1  speed: cold prefill + decode at ~16K / 64K / 128K prompt tokens,
         thinking disabled, unique filler to defeat prefix caching.
Phase 2  coding: eight tasks (lru, csv, bucket, topo, merge, retry, expr,
         glob), each shipped with a unittest suite; solutions are extracted
         from fenced blocks and graded in isolated subprocesses.

The script swaps models one at a time (48 GB only fits one 27B-class model),
then restores Qwen3.8 as the loaded, pinned default.

Usage:
    export OMLX_API_KEY=...            # ~/.omlx/settings.json -> auth.api_key
    python3 round1.py
"""
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

API = os.environ.get("OMLX_API", "http://127.0.0.1:8086")
KEY = os.environ.get("OMLX_API_KEY", "")
QWEN38 = "Qwen3.8-27B-4bit"
QWEN36 = "Qwen3.6-35B-A3B-oQ4e-mtp"
INKLING = "Inkling-2-Mini-oQ4e-mtp"
KAT = "KAT-Coder-V2.5-Dev-OptiQ-4bit"
QWEN38_PATH = Path.home() / ".omlx/models/mlx-community/Qwen3.8-27B-4bit"
QWEN36_PATH = Path.home() / ".omlx/models/Jundot/Qwen3.6-35B-A3B-oQ4e-mtp"
INKLING_PATH = Path.home() / ".omlx/models/mlx-community/Inkling-2-Mini-oQ4e-mtp"
KAT_PATH = Path.home() / ".omlx/models/mlx-community/KAT-Coder-V2.5-Dev-OptiQ-4bit"
KAT_TASK = "cdff5e84-32ad-4823-ab04-750d9dc08806"
DRAFT_PATH = "/Users/phongchen/.omlx/models/incoai/Qwen3.6-35B-A3B-DFlash2"
CTX_TARGETS = [16384, 65536]   # 128K dropped: Qwen3.8 prefill ~16 min
SPEED_OUT = 512
WARMUP_TOKENS = 2048
QUALITY_MAX_TOKENS = 12288
QUALITY_THINKING_BUDGET = 4096
OUT_DIR = Path(os.environ.get("BENCH_OUT", Path(__file__).resolve().parent / "out"))
LOG = OUT_DIR / "model_compare.log"
RESULTS = OUT_DIR / "model_compare_results.json"
RUN_ID = time.strftime("%Y%m%d-%H%M%S")
WORK = OUT_DIR / "coding_eval" / RUN_ID
OUT_DIR.mkdir(parents=True, exist_ok=True)


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def api(path, method="GET", payload=None, timeout=120):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": f"Bearer {KEY}"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code} {path}: {text[:1500]}") from None


def models():
    return api("/admin/api/models").get("models", [])


def model_info(mid):
    return next((m for m in models() if m.get("id") == mid), None)


def wait_download_task(task_id, timeout=7200):
    log(f"waiting for download task {task_id[:8]}")
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        tasks = api("/admin/api/hf/tasks").get("tasks", [])
        t = next((x for x in tasks if x.get("task_id") == task_id), None)
        if t is None:
            time.sleep(15)
            continue
        line = f"{t.get('status')} {t.get('progress', 0):.1f}%"
        if line != last:
            log(f"download {task_id[:8]}: {line}")
            last = line
        if t.get("status") == "completed":
            return True
        if t.get("status") in ("failed", "cancelled"):
            log(f"download {task_id[:8]} {t['status']}: {t.get('error')}")
            return False
        time.sleep(20)
    log(f"download {task_id[:8]} timed out")
    return False


def wait_model_id(mid, timeout=600):
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = model_info(mid)
        if m is not None:
            return m
        time.sleep(5)
    return None


def activity():
    try:
        return api("/admin/api/activity")
    except Exception as e:
        log(f"activity poll failed: {e}")
        return None


def wait_idle(idle_needed=10.0, timeout=1800):
    log(f"waiting for engine idle ({idle_needed:.0f}s)")
    deadline = time.time() + timeout
    idle_since = None
    while time.time() < deadline:
        a = activity()
        if a is not None:
            am = a.get("active_models", {})
            active = int(am.get("total_active_requests", 0))
            waiting = int(am.get("total_waiting_requests", 0))
            loading = any(m.get("is_loading") for m in am.get("models", []))
            if active == 0 and waiting == 0 and not loading:
                if idle_since is None:
                    idle_since = time.time()
                elif time.time() - idle_since >= idle_needed:
                    return True
            else:
                if idle_since is not None:
                    log(f"activity resumed (active={active}, waiting={waiting})")
                idle_since = None
        time.sleep(3)
    log("timed out waiting for idle")
    return False


def put_settings(mid, payload):
    r = api(f"/admin/api/models/{mid}/settings", "PUT", payload)
    log(f"settings {mid} <- {json.dumps(payload, ensure_ascii=False)} "
        f"(requires_reload={r.get('requires_reload')}, "
        f"auto_unloaded={r.get('auto_unloaded')})")
    return r


def unload(mid, timeout=600):
    log(f"unloading {mid}")
    try:
        api(f"/admin/api/models/{mid}/unload", "POST", {}, timeout=120)
    except RuntimeError as e:
        log(f"unload call: {e}")
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = model_info(mid)
        if m is None or not m.get("loaded"):
            log(f"{mid} unloaded")
            return True
        time.sleep(3)
    log(f"{mid} did not unload in time")
    return False


def load(mid, timeout=1800):
    log(f"loading {mid}")
    t0 = time.time()
    err = None
    try:
        api(f"/admin/api/models/{mid}/load", "POST", {}, timeout=timeout)
    except RuntimeError as e:
        err = str(e)
        log(f"load call error: {err[:1200]}")
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = model_info(mid)
        if m is not None and m.get("loaded") and not m.get("is_loading"):
            log(f"{mid} loaded in {time.time()-t0:.1f}s "
                f"(engine={m.get('engine_type')}, "
                f"ctx={m.get('model_context_length')}, "
                f"size={m.get('actual_size_formatted')})")
            return True, err
        if m is not None and m.get("is_loading"):
            time.sleep(5)
            continue
        if err and m is not None and not m.get("loaded"):
            # load endpoint failed and nothing is in flight
            time.sleep(3)
            if model_info(mid) and not model_info(mid).get("loaded"):
                time.sleep(3)
                return False, err
        time.sleep(3)
    log(f"{mid} load timed out")
    return False, err or "timeout"


# --------------------------------------------------------------------------
# Tokenizer / prompts
# --------------------------------------------------------------------------
def load_tokenizer(path):
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(str(path))
    log(f"tokenizer {path.name}: {type(tok).__name__}")
    return tok


def build_prompt(tok, target_tokens, run_idx):
    """Prompt whose token count lands near target; random prefix kills cache."""
    rnd = random.Random(0xC0FFEE ^ run_idx * 7919 ^ int(time.time()))
    nbytes = max(64_000, int(target_tokens * 3.2))
    filler = __import__("base64").b64encode(rnd.randbytes(nbytes)).decode()
    ids = tok.encode(filler, add_special_tokens=False)
    keep = max(1, target_tokens - 64)
    body = tok.decode(ids[:keep])
    prompt = (f"{body}\n\nRandom block {run_idx}-{keep}. "
              f"Write a Python implementation of a thread-safe LRU cache "
              f"with type hints and docstrings. Reply with code only, no "
              f"explanation.")
    try:
        n = len(tok.apply_chat_template(
            [{"role": "user", "content": prompt}],
            tokenize=True, add_generation_prompt=True))
    except Exception:
        n = keep
    if n < keep // 2:
        n = keep
    return prompt, n


# --------------------------------------------------------------------------
# Speed benchmark (streaming)
# --------------------------------------------------------------------------
def speed_run(mid, prompt, target, extra=None):
    payload = {
        "model": mid,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": SPEED_OUT,
        "temperature": 0.0,
        "top_p": 1.0,
        "stream": True,
        "stream_options": {"include_usage": True},
        "enable_thinking": False,
    }
    if extra:
        payload.update(extra)
    req = urllib.request.Request(
        API + "/v1/chat/completions", data=json.dumps(payload).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {KEY}",
                 "Content-Type": "application/json"},
    )
    usage = None
    first = last = None
    start = time.monotonic()
    interference = {"hit": False, "max": 0}
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            a = activity()
            if a is not None:
                n = int(a.get("active_models", {}).get(
                    "total_active_requests", 0))
                interference["max"] = max(interference["max"], n)
                if n > 1:
                    interference["hit"] = True
            stop.wait(5)

    th = threading.Thread(target=watch, daemon=True)
    th.start()
    try:
        with urllib.request.urlopen(req, timeout=3600) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    obj = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if obj.get("error"):
                    log(f"speed SSE error at ~{target}: "
                        f"{json.dumps(obj['error'])[:400]}")
                    continue
                if obj.get("usage"):
                    usage = obj["usage"]
                ch = obj.get("choices") or []
                if not ch:
                    continue
                d = ch[0].get("delta") or {}
                if (d.get("content") or d.get("reasoning_content")
                        or d.get("reasoning")):
                    now = time.monotonic()
                    if first is None:
                        first = now
                    last = now
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        log(f"speed HTTP {e.code} at ~{target}: {body[:500]}")
        return {"target_tokens": target, "error": f"HTTP {e.code}: {body[:300]}"}
    except Exception as e:
        log(f"speed stream error at ~{target}: {type(e).__name__}: {e}")
        return {"target_tokens": target,
                "error": f"{type(e).__name__}: {e}"}
    finally:
        stop.set()
        th.join(timeout=1.0)

    total = time.monotonic() - start
    ct = (usage or {}).get("completion_tokens")
    pt = (usage or {}).get("prompt_tokens") or target
    cached = ((usage or {}).get("prompt_tokens_details") or {}).get(
        "cached_tokens")
    ttft = (first - start) if first else None
    dec_s = (last - first) if (first and last) else None
    out = {
        "target_tokens": target,
        "prompt_tokens": pt,
        "cached_tokens": cached,
        "completion_tokens": ct,
        "ttft_s": round(ttft, 3) if ttft else None,
        "prefill_tps": round(pt / ttft, 1) if ttft else None,
        "decode_tps": (round((ct - 1) / dec_s, 1)
                       if dec_s and ct and ct > 1 else None),
        "total_s": round(total, 1),
        "interference": interference["hit"],
        "max_active": interference["max"],
    }
    log(f"speed ~{target}: prompt={pt} cached={cached} "
        f"ttft={out['ttft_s']}s prefill={out['prefill_tps']} tok/s "
        f"decode={out['decode_tps']} tok/s out={ct} total={out['total_s']}s")
    return out


def speed_bench(mid, tok, extra=None):
    log(f"=== speed bench {mid} ===")
    try:
        wp, wn = build_prompt(tok, WARMUP_TOKENS, 0)
        log(f"warm-up prompt {wn} tokens")
        speed_run(mid, wp, WARMUP_TOKENS, extra)
    except Exception as e:
        log(f"warm-up failed: {e}")
    results = []
    for i, target in enumerate(CTX_TARGETS, start=1):
        prompt, n = build_prompt(tok, target, i)
        log(f"built ~{target} prompt ({n} tokens, {len(prompt)} chars)")
        r = speed_run(mid, prompt, target, extra)
        msg = str(r.get("error") or "")
        if r.get("error") and extra and (
                "reasoning_effort" in msg or "chat_template" in msg):
            log(f"~{target}: speed kwargs rejected, retrying without them")
            r = speed_run(mid, prompt, target, None)
        results.append(r)
        time.sleep(2)
    return results


# --------------------------------------------------------------------------
# Coding evaluation
# --------------------------------------------------------------------------
HARNESS = '''\
import importlib.util, json, os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
SOL = os.path.join(HERE, "solution.py")
mod = None
_load_error = None
try:
    spec = importlib.util.spec_from_file_location("solution", SOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["solution"] = mod
    spec.loader.exec_module(mod)
except BaseException as e:
    mod = None
    _load_error = f"{type(e).__name__}: {e}"
'''

RUNNER = '''

if __name__ == "__main__":
    if mod is None:
        print("RESULT " + json.dumps(
            {"run": 1, "failures": 0, "errors": 1, "detail": _load_error}))
        sys.exit(0)
    suite = unittest.TestLoader().loadTestsFromModule(sys.modules[__name__])
    result = unittest.TestResult()
    suite.run(result)
    out = {"run": result.testsRun,
           "failures": len(result.failures),
           "errors": len(result.errors)}
    if result.failures or result.errors:
        out["detail"] = (result.failures + result.errors)[0][1][-800:]
    print("RESULT " + json.dumps(out))
'''

TASKS = [
{
"key": "lru",
"prompt": """Implement a Python module named solution.py with:

class LRUCache:
    def __init__(self, capacity: int): ...
    def get(self, key: int) -> int: ...   # -1 when missing
    def put(self, key: int, value: int) -> None: ...

Requirements:
- get and put run in O(1) average time.
- get marks the key as most recently used.
- put on an existing key updates the value and marks it most recently used.
- put on a new key when at capacity evicts the least recently used key.
- capacity is a positive integer.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class LRUTests(unittest.TestCase):
    def test_basic_eviction(self):
        c = mod.LRUCache(2)
        c.put(1, 1); c.put(2, 2)
        self.assertEqual(c.get(1), 1)
        c.put(3, 3)
        self.assertEqual(c.get(2), -1)
        self.assertEqual(c.get(3), 3)

    def test_update_existing(self):
        c = mod.LRUCache(2)
        c.put(1, 1); c.put(2, 2); c.put(1, 10); c.put(3, 3)
        self.assertEqual(c.get(1), 10)
        self.assertEqual(c.get(2), -1)

    def test_capacity_one(self):
        c = mod.LRUCache(1)
        c.put(1, 1); c.put(2, 2)
        self.assertEqual(c.get(1), -1)
        self.assertEqual(c.get(2), 2)

    def test_missing(self):
        c = mod.LRUCache(2)
        self.assertEqual(c.get(9), -1)

    def test_put_get_alternating(self):
        c = mod.LRUCache(3)
        c.put(1, 1); c.put(2, 2); c.put(3, 3)
        c.get(1); c.put(4, 4)
        self.assertEqual(c.get(2), -1)
        self.assertEqual(c.get(1), 1)
        self.assertEqual(c.get(3), 3)
        self.assertEqual(c.get(4), 4)
''',
},
{
"key": "csv",
"prompt": """Implement a Python module named solution.py with:

def parse_csv(text: str) -> list[list[str]]:

Rules (RFC 4180 subset):
- Fields are separated by commas; records end with \\n or \\r\\n.
- A field may be enclosed in double quotes. Inside quotes, commas,
  \\n and \\r\\n are literal characters.
- Inside a quoted field, a doubled quote "" means one literal quote.
- Unquoted fields are taken literally: no trimming, no unescaping.
- A single trailing line terminator at the end of the input does not create
  an extra empty record.
- Any other empty line is one record with one empty field: [''].
- Empty input returns [].

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class CSVTests(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(mod.parse_csv("a,b,c\\n1,2,3\\n"),
                         [["a","b","c"],["1","2","3"]])

    def test_quoted_comma(self):
        self.assertEqual(mod.parse_csv('"a,b",c\\n'), [["a,b","c"]])

    def test_escaped_quote(self):
        self.assertEqual(mod.parse_csv('"he said ""hi""",2\\n'),
                         [['he said "hi"',"2"]])

    def test_newline_in_quotes(self):
        self.assertEqual(mod.parse_csv('"line1\\nline2",x\\n'),
                         [["line1\\nline2","x"]])

    def test_empty_fields(self):
        self.assertEqual(mod.parse_csv("a,,c\\n"), [["a","","c"]])

    def test_crlf(self):
        self.assertEqual(mod.parse_csv("a,b\\r\\n1,2\\r\\n"),
                         [["a","b"],["1","2"]])

    def test_empty_input(self):
        self.assertEqual(mod.parse_csv(""), [])

    def test_blank_line_inside(self):
        self.assertEqual(mod.parse_csv("a\\n\\nb"), [["a"],[""],["b"]])

    def test_no_trim(self):
        self.assertEqual(mod.parse_csv(" a , b \\n"), [[" a "," b "]])
''',
},
{
"key": "bucket",
"prompt": """Implement a Python module named solution.py with:

class TokenBucket:
    def __init__(self, rate: float, capacity: float): ...
    def allow(self, tokens: float = 1, now: float | None = None) -> bool: ...

Semantics:
- The bucket starts full at `capacity`.
- `rate` tokens are added per second, up to `capacity`.
- `allow` first refills using elapsed time since the previous `allow` call
  (the first call establishes the time origin, no refill).
- If the bucket holds at least `tokens`, subtract them and return True;
  otherwise return False and change nothing.
- `tokens > capacity` is never allowed, no matter how long the wait.
- `now` is a float in seconds; when it is None use time.monotonic().
- Calls always pass non-decreasing `now` values.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class BucketTests(unittest.TestCase):
    def test_burst_then_empty(self):
        b = mod.TokenBucket(1, 2)
        self.assertTrue(b.allow(1, 0.0))
        self.assertTrue(b.allow(1, 0.0))
        self.assertFalse(b.allow(1, 0.0))

    def test_refill(self):
        b = mod.TokenBucket(1, 2)
        b.allow(2, 0.0)
        self.assertTrue(b.allow(1, 1.0))
        self.assertFalse(b.allow(1, 1.0))
        self.assertTrue(b.allow(2, 3.0))

    def test_fractional_rate(self):
        b = mod.TokenBucket(0.5, 2)
        b.allow(2, 0.0)
        self.assertFalse(b.allow(1, 1.0))
        self.assertTrue(b.allow(1, 2.0))

    def test_oversize_never(self):
        b = mod.TokenBucket(100, 2)
        self.assertFalse(b.allow(3, 0.0))
        self.assertFalse(b.allow(3, 1000.0))

    def test_default_one_token(self):
        b = mod.TokenBucket(1, 1)
        self.assertTrue(b.allow(now=0.0))
        self.assertFalse(b.allow(now=0.0))

    def test_cap_clamped(self):
        b = mod.TokenBucket(1, 2)
        b.allow(2, 0.0)
        self.assertEqual(b.allow(2, 100.0), True)
        self.assertFalse(b.allow(1, 100.0))
''',
},
{
"key": "topo",
"prompt": """The module below has bugs. Return a corrected complete module.

```python
def topo_sort(graph):
    result = []
    visited = set()
    def visit(node):
        visited.add(node)
        for nxt in graph.get(node, []):
            if nxt not in visited:
                visit(nxt)
        result.append(node)
    for node in graph:
        if node not in visited:
            visit(node)
    return result
```

Required behaviour:
- Return a list of every node that appears as a key or as a dependency.
- For every edge u -> v, u must come before v in the result.
- Raise ValueError if the graph contains a cycle (including a self-loop).
- Do not mutate `graph`.

Reply with exactly one ```python code block containing the corrected module.
Keep the public function name `topo_sort`. Standard library only.
No tests and no example usage.""",
"tests": '''
class TopoTests(unittest.TestCase):
    def _check(self, graph, order):
        pos = {n: i for i, n in enumerate(order)}
        self.assertEqual(set(pos), set(graph) | {v for vs in graph.values() for v in vs})
        self.assertEqual(len(order), len(pos))
        for u, vs in graph.items():
            for v in vs:
                self.assertLess(pos[u], pos[v], (u, v, order))

    def test_diamond(self):
        g = {"a": ["b", "c"], "b": ["d"], "c": ["d"], "d": []}
        self._check(g, mod.topo_sort(g))

    def test_dependency_only_node(self):
        g = {"a": ["b"]}
        self._check(g, mod.topo_sort(g))

    def test_cycle_raises(self):
        with self.assertRaises(ValueError):
            mod.topo_sort({"a": ["b"], "b": ["a"]})

    def test_self_loop_raises(self):
        with self.assertRaises(ValueError):
            mod.topo_sort({"a": ["a"]})

    def test_no_mutation(self):
        import copy
        g = {"a": ["b", "c"], "b": [], "c": ["d"], "d": []}
        snap = copy.deepcopy(g)
        mod.topo_sort(g)
        self.assertEqual(g, snap)

    def test_empty(self):
        self.assertEqual(mod.topo_sort({}), [])

    def test_disconnected(self):
        g = {"a": [], "b": ["c"], "c": []}
        self._check(g, mod.topo_sort(g))
''',
},
{
"key": "merge",
"prompt": """Implement a Python module named solution.py with:

def merge_intervals(intervals: list[list[int]]) -> list[list[int]]:

Requirements:
- Intervals are [start, end] with start <= end.
- Merge intervals that overlap OR touch (end + 1 == start counts as touching).
- Return merged intervals sorted by start, as new lists.
- Do not mutate the input.
- Empty input returns [].

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class MergeTests(unittest.TestCase):
    def test_classic(self):
        self.assertEqual(mod.merge_intervals([[1,3],[2,6],[8,10],[15,18]]),
                         [[1,6],[8,10],[15,18]])

    def test_touching(self):
        self.assertEqual(mod.merge_intervals([[1,4],[5,6]]), [[1,6]])

    def test_unsorted(self):
        self.assertEqual(mod.merge_intervals([[8,10],[1,3],[2,6]]),
                         [[1,6],[8,10]])

    def test_nested(self):
        self.assertEqual(mod.merge_intervals([[1,10],[2,3],[4,5]]), [[1,10]])

    def test_negative(self):
        self.assertEqual(mod.merge_intervals([[-5,-3],[-4,0],[2,4]]),
                         [[-5,0],[2,4]])

    def test_empty_and_single(self):
        self.assertEqual(mod.merge_intervals([]), [])
        self.assertEqual(mod.merge_intervals([[3,4]]), [[3,4]])

    def test_no_mutation(self):
        import copy
        data = [[2,6],[1,3]]
        snap = copy.deepcopy(data)
        mod.merge_intervals(data)
        self.assertEqual(data, snap)

    def test_adjacent_after_merge(self):
        self.assertEqual(mod.merge_intervals([[1,2],[3,4],[10,11],[12,13]]),
                         [[1,4],[10,13]])
''',
},
{
"key": "retry",
"prompt": """Implement a Python module named solution.py with:

def retry(attempts: int = 3, base_delay: float = 0.1,
          exceptions: tuple = (Exception,)):
    \"\"\"Return a decorator that retries the wrapped function.\"\"\"

Requirements:
- Call the function at most `attempts` times.
- If it raises an exception that is an instance of `exceptions`, wait and retry.
- The wait before retry number k (k starts at 1) is base_delay * 2 ** (k - 1).
- Sleep by calling time.sleep(delay) inside the module (import time).
- When all attempts fail, re-raise the last matching exception.
- Exceptions not matching `exceptions` propagate immediately, with no sleep.
- Return the first successful result.
- Preserve the wrapped function's __name__ and __doc__ with functools.wraps.
- Forward positional and keyword arguments unchanged.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
import unittest.mock as mock

class RetryTests(unittest.TestCase):
    def test_succeeds_third(self):
        calls = {"n": 0}
        @mod.retry(attempts=3, base_delay=0.1)
        def f(x, y=0):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ValueError("boom")
            return (x, y)
        with mock.patch("time.sleep") as sl:
            self.assertEqual(f(1, y=2), (1, 2))
        self.assertEqual(calls["n"], 3)
        self.assertEqual([c.args[0] for c in sl.call_args_list], [0.1, 0.2])

    def test_exhausts(self):
        @mod.retry(attempts=3, base_delay=0.1)
        def f():
            raise RuntimeError("no")
        with mock.patch("time.sleep") as sl:
            with self.assertRaises(RuntimeError):
                f()
        self.assertEqual([c.args[0] for c in sl.call_args_list], [0.1, 0.2])

    def test_non_matching_propagates(self):
        calls = {"n": 0}
        @mod.retry(attempts=3, base_delay=0.1, exceptions=(ValueError,))
        def f():
            calls["n"] += 1
            raise TypeError("bad")
        with mock.patch("time.sleep") as sl:
            with self.assertRaises(TypeError):
                f()
        self.assertEqual(calls["n"], 1)
        sl.assert_not_called()

    def test_single_attempt(self):
        @mod.retry(attempts=1, base_delay=0.5)
        def f():
            raise ValueError("x")
        with mock.patch("time.sleep") as sl:
            with self.assertRaises(ValueError):
                f()
        sl.assert_not_called()

    def test_wraps_metadata(self):
        @mod.retry()
        def my_func():
            "docs"
            return 1
        self.assertEqual(my_func.__name__, "my_func")
        self.assertEqual(my_func.__doc__, "docs")

    def test_return_value(self):
        @mod.retry()
        def f(a, b=3, *, c=4):
            return a + b + c
        self.assertEqual(f(1, 2, c=5), 8)
''',
},
{
"key": "expr",
"difficulty": "hard",
"prompt": """Implement a Python module named solution.py with:

def evaluate(expr: str) -> float:

Grammar (whitespace is allowed and ignored between tokens):
  expr   := term (("+" | "-") term)*
  term   := factor (("*" | "/") factor)*
  factor := ("+" | "-") factor | number | "(" expr ")"
  number := digits with an optional fractional part, e.g. 3 or 3.5

Requirements:
- Standard precedence and left associativity.
- Unary plus/minus, including cases like "2*-3" and "-(4+5)".
- Raise ValueError for malformed input (including empty input and junk
  characters), and ZeroDivisionError for division by zero.
- Return a float.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class ExprTests(unittest.TestCase):
    def test_precedence(self):
        self.assertEqual(mod.evaluate("1+2*3"), 7)
        self.assertEqual(mod.evaluate("(1+2)*3"), 9)

    def test_division(self):
        self.assertEqual(mod.evaluate("10/4"), 2.5)
        self.assertEqual(mod.evaluate("8/2/2"), 2.0)

    def test_unary(self):
        self.assertEqual(mod.evaluate("-3+5"), 2)
        self.assertEqual(mod.evaluate("2*-3"), -6)
        self.assertEqual(mod.evaluate("-(4+5)"), -9)
        self.assertEqual(mod.evaluate("1+-2*-3"), 7)

    def test_floats_and_space(self):
        self.assertEqual(mod.evaluate(" 3.5 * 2 "), 7.0)
        self.assertEqual(mod.evaluate("1.5+2.5"), 4.0)

    def test_zero_division(self):
        with self.assertRaises(ZeroDivisionError):
            mod.evaluate("1/0")

    def test_malformed(self):
        for bad in ("", "(1+2", "1 2", "1+", "abc", "1..2", "2**3"):
            with self.assertRaises(ValueError, msg=bad):
                mod.evaluate(bad)

    def test_deep_nesting(self):
        self.assertEqual(mod.evaluate("((((1+2))))*2"), 6)
''',
},
{
"key": "glob",
"difficulty": "hard",
"prompt": """Implement a Python module named solution.py with:

def glob_match(pattern: str, text: str) -> bool:

Match the whole text against the pattern (anchored at both ends).
Wildcards:
- "?" matches exactly one character, but never "/".
- "*" matches zero or more characters, but never "/".
- "[abc]" matches one character in the set; "[a-z]" is a range;
  "[!abc]" and "[!a-z]" negate the set. A "/" never matches a class.
- "\\\\" escapes the next character, making it literal.
- Every other character matches itself.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class GlobTests(unittest.TestCase):
    def test_star(self):
        self.assertTrue(mod.glob_match("*.py", "a.py"))
        self.assertFalse(mod.glob_match("*.py", "a/b.py"))
        self.assertTrue(mod.glob_match("a*b*c", "aXbYc"))
        self.assertTrue(mod.glob_match("*", "anything"))
        self.assertFalse(mod.glob_match("*", "a/b"))

    def test_question(self):
        self.assertTrue(mod.glob_match("a?c", "abc"))
        self.assertFalse(mod.glob_match("a?c", "a/c"))
        self.assertFalse(mod.glob_match("a?c", "ac"))

    def test_classes(self):
        self.assertTrue(mod.glob_match("[abc].txt", "b.txt"))
        self.assertFalse(mod.glob_match("[abc].txt", "d.txt"))
        self.assertTrue(mod.glob_match("[a-z]*", "hello"))
        self.assertTrue(mod.glob_match("[!abc].txt", "d.txt"))
        self.assertFalse(mod.glob_match("[!abc].txt", "a.txt"))
        self.assertTrue(mod.glob_match("[a-c][x-z]", "bz"))
        self.assertFalse(mod.glob_match("[a-c][x-z]", "b/"))
        self.assertTrue(mod.glob_match("[!a-c]x", "dx"))

    def test_escape(self):
        self.assertTrue(mod.glob_match("a\\\\*b", "a*b"))
        self.assertFalse(mod.glob_match("a\\\\*b", "axb"))
        self.assertTrue(mod.glob_match("a\\\\?b", "a?b"))
        self.assertFalse(mod.glob_match("a\\\\?b", "axb"))

    def test_empty_and_exact(self):
        self.assertTrue(mod.glob_match("", ""))
        self.assertFalse(mod.glob_match("", "a"))
        self.assertTrue(mod.glob_match("abc", "abc"))
        self.assertFalse(mod.glob_match("abc", "abcd"))

    def test_star_zero(self):
        self.assertTrue(mod.glob_match("a*b", "ab"))
        self.assertTrue(mod.glob_match("a**b", "ab"))
        self.assertTrue(mod.glob_match("a**b", "axxb"))
''',
},
]


def extract_blocks(text):
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if blocks:
        return blocks[::-1], "fenced"
    return [text], "raw"


def run_tests(sol_code, tests_code, outdir, timeout=30):
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "solution.py").write_text(sol_code)
    (outdir / "tests.py").write_text(HARNESS + tests_code + RUNNER)
    try:
        p = subprocess.run([sys.executable, "-I", str(outdir / "tests.py")],
                           cwd=str(outdir), capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"run": 0, "failures": 0, "errors": 1,
                "detail": f"timeout after {timeout}s"}
    for line in reversed(p.stdout.splitlines()):
        if line.startswith("RESULT "):
            try:
                return json.loads(line[7:])
            except json.JSONDecodeError:
                break
    return {"run": 0, "failures": 0, "errors": 1,
            "detail": (p.stdout + p.stderr)[-800:]}


def chat(mid, prompt, max_tokens, **kw):
    payload = {
        "model": mid,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "top_p": 1.0,
        "stream": False,
        "seed": 42,
    }
    payload.update(kw)
    t0 = time.monotonic()
    resp = api("/v1/chat/completions", "POST", payload, timeout=2400)
    elapsed = time.monotonic() - t0
    ch = (resp.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    return {
        "content": msg.get("content") or "",
        "reasoning": msg.get("reasoning_content") or msg.get("reasoning") or "",
        "finish_reason": ch.get("finish_reason"),
        "usage": resp.get("usage") or {},
        "elapsed_s": round(elapsed, 2),
    }


def quality_bench(mid, tok, effort="medium"):
    log(f"=== coding eval {mid} ===")
    results = []
    raw_dir = WORK / "raw" / mid
    raw_dir.mkdir(parents=True, exist_ok=True)
    for task in TASKS:
        key = task["key"]
        try:
            r = chat(mid, task["prompt"], QUALITY_MAX_TOKENS,
                     reasoning_effort=effort,
                     thinking_budget=QUALITY_THINKING_BUDGET)
        except Exception as e:
            msg = str(e)
            if "reasoning_effort" in msg or "chat_template" in msg:
                log(f"{key}: effort rejected, retrying without it")
                try:
                    r = chat(mid, task["prompt"], QUALITY_MAX_TOKENS,
                             thinking_budget=QUALITY_THINKING_BUDGET)
                except Exception as e2:
                    log(f"{key}: request failed: {e2}")
                    results.append({"task": key, "error": str(e2)[:500]})
                    continue
            else:
                log(f"{key}: request failed: {e}")
                results.append({"task": key, "error": msg[:500]})
                continue
        text = r["content"]
        # If the answer carries no code fence, fall back to reasoning text.
        source = text
        if not re.search(r"```", text):
            source = text + "\n" + r["reasoning"]
        (raw_dir / f"{key}.txt").write_text(
            f"--- content ---\n{text}\n\n--- reasoning ---\n{r['reasoning']}")
        blocks, mode = extract_blocks(source)
        best = None
        attempts = []
        for i, block in enumerate(blocks[:4]):
            if len(block.strip()) < 20:
                continue
            res = run_tests(block, task["tests"],
                            WORK / "run" / mid / key / f"try{i}")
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
                "usage": r["usage"],
                "elapsed_s": r["elapsed_s"],
                "finish_reason": r["finish_reason"],
                "prompt_tokens": (r["usage"] or {}).get("prompt_tokens"),
                "completion_tokens": (r["usage"] or {}).get("completion_tokens"),
                "detail": res.get("detail", "")[:400] if not (
                    res.get("run") and not res.get("failures")
                    and not res.get("errors")) else "",
            }
        results.append(entry)
        log(f"{key}: success={entry['success']} "
            f"pass_rate={entry.get('pass_rate')} "
            f"out={entry.get('completion_tokens')} tok "
            f"elapsed={entry.get('elapsed_s')}s "
            f"finish={entry.get('finish_reason')}")
    return results


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------
def load_with_retry(mid, tries=3, settle=25):
    """Load a model, retrying when the memory ceiling needs time to recover."""
    err = None
    for attempt in range(1, tries + 1):
        ok, err = load(mid)
        if ok:
            return True, err
        if "507" in str(err) or "memory" in str(err).lower():
            log(f"load {mid} attempt {attempt}/{tries} hit memory guard; "
                f"settling {settle}s")
            time.sleep(settle)
        else:
            break
    return False, err


def main():
    LOG.write_text("")
    WORK.mkdir(parents=True, exist_ok=True)
    log(f"=== model comparison start (run {RUN_ID}) ===")
    log(f"work dir: {WORK}")

    info38 = model_info(QWEN38)
    info36 = model_info(QWEN36)
    info_ink = model_info(INKLING)
    if not info38 or not info36 or not info_ink:
        log("ERROR: missing model entries")
        return 2
    log(f"before: Qwen3.8 loaded={info38.get('loaded')} "
        f"pinned={info38.get('pinned')} default={info38.get('is_default')}")
    log(f"before: Qwen3.6 loaded={info36.get('loaded')} "
        f"pinned={info36.get('pinned')} default={info36.get('is_default')}")
    log(f"before: Inkling loaded={info_ink.get('loaded')} "
        f"mtp_ok={info_ink.get('mtp_compatible')} ctx={info_ink.get('model_context_length')}")

    if not wait_idle(10.0):
        log("engine never idle; aborting")
        return 3

    tok38 = load_tokenizer(QWEN38_PATH)
    tok36 = load_tokenizer(QWEN36_PATH)
    tok_ink = load_tokenizer(INKLING_PATH)

    payload = {
        "run_id": RUN_ID,
        "hardware": "MacBook Pro M4 Pro 20-core / 48GB",
        "speed_targets": CTX_TARGETS,
        "speed_max_tokens": SPEED_OUT,
        "quality_max_tokens": QUALITY_MAX_TOKENS,
        "quality_thinking_budget": QUALITY_THINKING_BUDGET,
        "quality_tasks": [t["key"] for t in TASKS],
        "models": {},
    }

    def record(mid, mode, external, load_error, speed_kw, effort="medium",
               dflash=True):
        m = model_info(mid) or {}
        log(f"{mid} engine={m.get('engine_type')} "
            f"ctx={m.get('model_context_length')}")
        payload["models"][mid] = {
            "loaded_engine": m.get("engine_type"),
            "external_engine": external,
            "mode": mode,
            "load_error": load_error,
            "dflash": dflash,
            "speed": speed_bench(mid, tokmap[mid], speed_kw),
            "quality": quality_bench(mid, tokmap[mid], effort),
        }

    tokmap = {QWEN38: tok38, QWEN36: tok36, INKLING: tok_ink}

    # ---------------- 1) Qwen3.8 (already loaded) ----------------
    log("--- phase 1: Qwen3.8 ---")
    m38 = model_info(QWEN38) or {}
    ready38 = bool(m38.get("loaded"))
    if not ready38:
        ready38, err = load_with_retry(QWEN38)
        if not ready38:
            log(f"ERROR: cannot load Qwen3.8: {err}")
            payload["models"][QWEN38] = {"load_error": err}
    if ready38:
        record(QWEN38, "splash+dflash", "splash", None,
               {"enable_thinking": False})
        put_settings(QWEN38, {"is_pinned": False})
        if not unload(QWEN38):
            log("ERROR: cannot unload Qwen3.8")
            return 5
        time.sleep(3)

    # ---------------- 2) Qwen3.6 ----------------
    log("--- phase 2: Qwen3.6 ---")
    ok36, err36 = load(QWEN36)
    mode36 = "splash+dflash"
    if not ok36:
        log("Qwen3.6 splash load failed; trying native MLX + Lightning MTP")
        try:
            put_settings(QWEN36, {"external_engine": None,
                                  "mtp_enabled": True})
        except Exception as e:
            log(f"fallback settings failed: {e}")
        ok36, err36 = load(QWEN36)
        mode36 = "native+mtp"
    if not ok36:
        log("Qwen3.6 could not be loaded; skipping it")
        payload["models"][QWEN36] = {"load_error": err36, "mode": mode36}
    else:
        record(QWEN36, mode36,
               "splash" if mode36 == "splash+dflash" else None,
               err36, {"enable_thinking": False})
        unload(QWEN36)
        time.sleep(3)

    # ---------------- 3) Inkling 2 Mini (native + MTP) ----------------
    log("--- phase 3: Inkling 2 Mini ---")
    slog_off = 0
    try:
        slog_off = (Path.home() / ".omlx/logs/server.log").stat().st_size
    except OSError:
        pass
    ok_ink, err_ink = True, None
    try:
        r = put_settings(INKLING, {
            "external_engine": None,
            "mtp_enabled": True,
            "is_pinned": False,
            "is_default": False,
            "is_hidden": False,
            "max_context_window": 262144,
        })
        if r.get("settings", {}).get("mtp_enabled") is not True:
            log("WARNING: mtp_enabled did not persist as true")
    except Exception as e:
        log(f"Inkling settings failed: {e}")
        ok_ink, err_ink = False, str(e)
    if ok_ink:
        ok_ink, err_ink = load(INKLING)
    if ok_ink:
        try:
            with (Path.home() / ".omlx/logs/server.log").open("rb") as f:
                f.seek(slog_off)
                blob = f.read().decode("utf-8", "replace")
            warns = [ln for ln in blob.splitlines()
                     if "DSpark drafter load raised" in ln]
            if warns:
                log(f"WARNING: MTP attach failed: {warns[-1][:400]}")
            else:
                log("Inkling MTP: no DSpark attach warning")
        except OSError as e:
            log(f"server log check failed: {e}")
        record(INKLING, "native+mtp", None, err_ink,
               {"enable_thinking": False, "reasoning_effort": "none"},
               dflash=False)
        unload(INKLING)
        time.sleep(3)
    else:
        log(f"Inkling could not be loaded: {err_ink}")
        payload["models"][INKLING] = {"load_error": err_ink, "mode": "native+mtp"}

    # ---------------- 4) KAT-Coder-V2.5 (splash + same DFlash) ----------------
    log("--- phase 4: KAT-Coder ---")
    if not wait_download_task(KAT_TASK):
        payload["models"][KAT] = {"error": "download failed"}
    else:
        mikat = wait_model_id(KAT, 600)
        if mikat is None:
            log("KAT not discovered after download")
            payload["models"][KAT] = {"error": "not discovered"}
        else:
            try:
                tokmap[KAT] = load_tokenizer(KAT_PATH)
            except Exception as e:
                log(f"KAT tokenizer failed ({e}); reusing Qwen3.8 tokenizer")
                tokmap[KAT] = tok38
            engs = mikat.get("external_engines") or []
            log(f"KAT external_engines={json.dumps(engs, ensure_ascii=False)} "
                f"dflash_ok={mikat.get('dflash_compatible')} "
                f"ctx={mikat.get('model_context_length')}")
            ok_k, err_k = True, None
            try:
                put_settings(KAT, {
                    "dflash_enabled": True,
                    "dflash_draft_model": DRAFT_PATH,
                    "dflash_draft_quant_enabled": True,
                    "dflash_draft_quant_weight_bits": 4,
                    "dflash_block_size": 8,
                    "dflash_verify_mode": "adaptive",
                    "mtp_enabled": False,
                    "is_pinned": False,
                    "is_default": False,
                    "is_hidden": False,
                })
                put_settings(KAT, {"external_engine": "splash"})
            except Exception as e:
                log(f"KAT settings failed: {e}")
                ok_k, err_k = False, str(e)
            if ok_k:
                ok_k, err_k = load(KAT)
            if ok_k:
                record(KAT, "splash+dflash", "splash", err_k,
                       {"enable_thinking": False})
                unload(KAT)
                time.sleep(3)
            else:
                log("KAT splash load failed; trying native MLX")
                try:
                    put_settings(KAT, {"external_engine": None})
                    ok_k, err_k = load(KAT)
                except Exception as e:
                    ok_k, err_k = False, str(e)
                if ok_k:
                    record(KAT, "native", None, err_k,
                           {"enable_thinking": False})
                    unload(KAT)
                    time.sleep(3)
                else:
                    log(f"KAT could not be loaded: {err_k}")
                    payload["models"][KAT] = {
                        "load_error": err_k, "mode": "splash+dflash"}

    # ---------------- restore Qwen3.8 ----------------
    log("--- restoring Qwen3.8 ---")
    put_settings(QWEN38, {"is_pinned": True, "is_default": True})
    ok38, err38 = load(QWEN38)
    if not ok38:
        log(f"ERROR: Qwen3.8 restore load failed: {err38}")

    # final state assertion
    m = model_info(QWEN38) or {}
    payload["final_state"] = {
        "qwen38_loaded": m.get("loaded"),
        "qwen38_pinned": m.get("pinned"),
        "qwen38_default": m.get("is_default"),
        "qwen36_loaded": (model_info(QWEN36) or {}).get("loaded"),
        "inkling_loaded": (model_info(INKLING) or {}).get("loaded"),
        "kat_loaded": (model_info(KAT) or {}).get("loaded"),
        "health": api("/health").get("engine_pool", {}),
    }
    RESULTS.write_text(json.dumps(payload, indent=2))
    log(f"results written to {RESULTS}")
    log("=== done ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
