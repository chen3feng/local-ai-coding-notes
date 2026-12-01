"""Round-2 hard tasks for the local model comparison.

Each entry: key, difficulty, prompt, tests (appended to the shared harness).
"""

BUGFIX_CODE = '''import time

class TTLCache:
    """A cache whose entries expire after a per-key TTL."""

    def __init__(self, clock=time.monotonic):
        self._data = {}
        self._clock = clock

    def set(self, key, value, ttl):
        self._data[key] = (value, self._clock() + ttl)

    def get(self, key, default=None):
        item = self._data.get(key)
        if item is None:
            return default
        value, expires_at = item
        if self._clock() > expires_at:
            return default
        return value

    def purge(self):
        now = self._clock()
        for key in list(self._data):
            if self._data[key][1] > now:
                del self._data[key]

    def __len__(self):
        return len(self._data)
'''

LONGCTX_CODE = '''import threading
from dataclasses import dataclass


@dataclass
class Item:
    sku: str
    name: str
    price_cents: int
    on_hand: int
    reserved: int = 0

    @property
    def available(self):
        return self.on_hand - self.reserved


class InventoryError(Exception):
    pass


class InsufficientStock(InventoryError):
    pass


class Inventory:
    """Thread-safe in-memory inventory with reservations."""

    def __init__(self):
        self._items = {}
        self._lock = threading.RLock()

    def add_item(self, sku, name, price_cents, on_hand):
        if price_cents < 0 or on_hand < 0:
            raise ValueError("negative price or stock")
        with self._lock:
            self._items[sku] = Item(sku, name, price_cents, on_hand)

    def restock(self, sku, quantity):
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._lock:
            item = self._items.get(sku)
            if item is None:
                raise KeyError(sku)
            item.on_hand += quantity

    def reserve(self, sku, quantity):
        """Reserve stock. Raises InsufficientStock when not enough is free."""
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._lock:
            item = self._items.get(sku)
            if item is None:
                raise KeyError(sku)
            item.reserved += quantity
            return item.reserved

    def release(self, sku, quantity):
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._lock:
            item = self._items.get(sku)
            if item is None:
                raise KeyError(sku)
            if quantity > item.reserved:
                raise InventoryError("cannot release more than reserved")
            item.reserved -= quantity

    def ship(self, sku, quantity):
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        with self._lock:
            item = self._items.get(sku)
            if item is None:
                raise KeyError(sku)
            if quantity > item.reserved:
                raise InventoryError("cannot ship more than reserved")
            item.reserved -= quantity
            item.on_hand -= quantity

    def snapshot(self):
        with self._lock:
            return {
                sku: {
                    "name": it.name,
                    "price_cents": it.price_cents,
                    "on_hand": it.on_hand,
                    "reserved": it.reserved,
                    "available": it.available,
                }
                for sku, it in sorted(self._items.items())
            }

    def total_value_cents(self):
        with self._lock:
            return sum(it.price_cents * it.on_hand for it in self._items.values())
'''

TASKS2 = [
{
"key": "jsonparse",
"difficulty": "hard",
"prompt": """Implement a Python module named solution.py with:

def parse(text: str):
    \"\"\"Parse a JSON document and return the corresponding Python value.\"\"\"

Support the full JSON grammar:
- objects, arrays, strings, numbers, true, false, null
- strings: escapes \\" \\\\ \\/ \\b \\f \\n \\r \\t and \\uXXXX (BMP only)
- numbers: optional minus, integer part with no leading zeros, optional
  fraction, optional exponent (e/E with optional sign)
- arbitrary whitespace between tokens

Strictness:
- Raise ValueError on trailing data after the value.
- Raise ValueError on unescaped control characters (< 0x20) in strings.
- Raise ValueError on invalid escapes, leading zeros, "+1", ".5", "1.",
  "NaN", "Infinity", and unterminated strings/containers.
- Empty or whitespace-only input raises ValueError.
- JSON objects become dicts, arrays become lists.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
class JSONParseTests(unittest.TestCase):
    def test_scalars(self):
        self.assertEqual(mod.parse("0"), 0)
        self.assertEqual(mod.parse("-0"), 0)
        self.assertEqual(mod.parse("  true "), True)
        self.assertEqual(mod.parse("false"), False)
        self.assertIsNone(mod.parse("null"))
        self.assertEqual(mod.parse('"hi"'), "hi")

    def test_numbers(self):
        self.assertEqual(mod.parse("42"), 42)
        self.assertIsInstance(mod.parse("42"), int)
        self.assertEqual(mod.parse("-3.5"), -3.5)
        self.assertAlmostEqual(mod.parse("1e3"), 1000.0)
        self.assertAlmostEqual(mod.parse("2.5E-2"), 0.025)
        self.assertEqual(mod.parse("1234567890123456789"), 1234567890123456789)

    def test_containers(self):
        self.assertEqual(mod.parse('{"a": [1, 2], "b": {"c": null}}'),
                         {"a": [1, 2], "b": {"c": None}})
        self.assertEqual(mod.parse("[]"), [])
        self.assertEqual(mod.parse("{}"), {})
        self.assertEqual(mod.parse(' [ 1 , "x" , [ ] ] '), [1, "x", []])

    def test_string_escapes(self):
        self.assertEqual(mod.parse(r'"a\\nb"'), "a\\nb")
        self.assertEqual(mod.parse(r'"a\\"b"'), 'a"b')
        self.assertEqual(mod.parse(r'"a\\\\b"'), "a\\\\b")
        self.assertEqual(mod.parse(r'"\\u00e9"'), "\\u00e9")

    def test_strict_errors(self):
        for bad in ("", "   ", "01", "+1", ".5", "1.", "NaN", "Infinity",
                    "1 2", "{} {}", "[1,]", "{\\"a\\":}", '"abc',
                    '"a\\x"', "tru", "[1 2]"):
            with self.assertRaises(ValueError, msg=bad):
                mod.parse(bad)

    def test_control_char_rejected(self):
        with self.assertRaises(ValueError):
            mod.parse('"a\\x01b"')

    def test_nesting(self):
        self.assertEqual(mod.parse("[[[[[1]]]]]"), [[[[[1]]]]])
''',
},
{
"key": "blockingq",
"difficulty": "hard",
"prompt": """Implement a Python module named solution.py with:

class BoundedQueue:
    def __init__(self, capacity: int): ...
    def put(self, item, timeout: float | None = None) -> None: ...
    def get(self, timeout: float | None = None): ...

Semantics:
- capacity must be a positive int, else ValueError.
- FIFO order.
- put blocks while the queue is full; get blocks while it is empty.
- timeout is in seconds (None means block forever). On timeout raise
  TimeoutError. A negative timeout raises ValueError.
- Thread-safe: multiple producers and consumers may run concurrently.
- After a timeout, the queue state must be unchanged by that call.
- Do not use queue.Queue or collections.deque; implement with
  threading.Condition and a list.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
import threading, time

class BlockingQTests(unittest.TestCase):
    def test_capacity_validation(self):
        for bad in (0, -1, 1.5, "3"):
            with self.assertRaises(ValueError):
                mod.BoundedQueue(bad)

    def test_fifo_and_put_get(self):
        q = mod.BoundedQueue(3)
        q.put("a"); q.put("b"); q.put("c")
        self.assertEqual([q.get(), q.get(), q.get()], ["a", "b", "c"])

    def test_get_timeout(self):
        q = mod.BoundedQueue(1)
        with self.assertRaises(TimeoutError):
            q.get(timeout=0.1)

    def test_put_timeout(self):
        q = mod.BoundedQueue(1)
        q.put(1)
        with self.assertRaises(TimeoutError):
            q.put(2, timeout=0.1)
        self.assertEqual(q.get(), 1)

    def test_negative_timeout(self):
        q = mod.BoundedQueue(1)
        with self.assertRaises(ValueError):
            q.get(timeout=-1)

    def test_blocked_get_wakes(self):
        q = mod.BoundedQueue(1)
        got = []
        def consumer():
            got.append(q.get(timeout=2))
        t = threading.Thread(target=consumer); t.start()
        time.sleep(0.2); q.put("x"); t.join(3)
        self.assertEqual(got, ["x"])

    def test_blocked_put_wakes(self):
        q = mod.BoundedQueue(1)
        q.put(1)
        done = []
        def producer():
            q.put(2, timeout=2); done.append(True)
        t = threading.Thread(target=producer); t.start()
        time.sleep(0.2)
        self.assertEqual(q.get(), 1)
        t.join(3)
        self.assertEqual(done, [True])
        self.assertEqual(q.get(), 2)

    def test_many_producers_consumers(self):
        q = mod.BoundedQueue(7)
        n_prod, per_prod = 4, 200
        out, lock = [], threading.Lock()
        def producer(base):
            for i in range(per_prod):
                q.put(base * 1000 + i)
        def consumer():
            for _ in range(per_prod):
                v = q.get(timeout=5)
                with lock:
                    out.append(v)
        prods = [threading.Thread(target=producer, args=(b,)) for b in range(n_prod)]
        cons = [threading.Thread(target=consumer) for _ in range(n_prod)]
        for t in prods + cons: t.start()
        for t in prods + cons: t.join(10)
        self.assertEqual(len(out), n_prod * per_prod)
        self.assertEqual(sorted(out), sorted(b * 1000 + i for b in range(n_prod) for i in range(per_prod)))
''',
},
{
"key": "bugfix",
"difficulty": "hard",
"prompt": """The module below has bugs. Return a corrected complete module.

```python
""" + BUGFIX_CODE + """```

Required behaviour:
- An entry set with ttl=0 is already expired at the same instant.
- Expiry is inclusive: an entry is expired when now >= expires_at.
- get() removes an expired entry from the cache (so len() reflects it).
- purge() removes every expired entry and keeps every live entry.
- set() on an existing key replaces value and TTL.
- Do not change the public API (TTLCache(clock=...), set, get, purge, len).

Reply with exactly one ```python code block containing the corrected module.
Standard library only. No tests and no example usage.""",
"tests": '''
class Clock:
    def __init__(self): self.now = 0.0
    def __call__(self): return self.now

class TTLCacheTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.c = mod.TTLCache(clock=self.clock)

    def test_set_get(self):
        self.c.set("a", 1, 10)
        self.assertEqual(self.c.get("a"), 1)
        self.assertEqual(self.c.get("missing", "d"), "d")

    def test_zero_ttl_expired_immediately(self):
        self.c.set("a", 1, 0)
        self.assertIsNone(self.c.get("a"))
        self.assertEqual(len(self.c), 0)

    def test_boundary_is_expired(self):
        self.c.set("a", 1, 5)
        self.clock.now = 4.999
        self.assertEqual(self.c.get("a"), 1)
        self.clock.now = 5.0
        self.assertIsNone(self.c.get("a"))

    def test_get_removes_expired(self):
        self.c.set("a", 1, 1)
        self.clock.now = 2
        self.assertIsNone(self.c.get("a"))
        self.assertEqual(len(self.c), 0)

    def test_purge(self):
        self.c.set("live", 1, 10)
        self.c.set("dead", 2, 3)
        self.clock.now = 3
        self.c.purge()
        self.assertEqual(len(self.c), 1)
        self.assertEqual(self.c.get("live"), 1)
        self.assertIsNone(self.c.get("dead"))

    def test_replace(self):
        self.c.set("a", 1, 1)
        self.c.set("a", 2, 10)
        self.clock.now = 5
        self.assertEqual(self.c.get("a"), 2)
''',
},
{
"key": "refactor",
"difficulty": "hard",
"prompt": """Rewrite the module below so that top_k_frequent is O(n log k) instead
of O(n^2), keeping the public API and results identical.

```python
def top_k_frequent(items, k):
    counts = {}
    for item in items:
        counts[item] = counts.get(item, 0) + 1
    pairs = []
    for item, count in counts.items():
        pairs.append((count, item))
    pairs.sort(key=lambda p: (-p[0], str(p[1])))
    return [(item, count) for count, item in pairs[:k]]
```

Requirements:
- Same signature and same return value for every input.
- Ties are ordered by str(item) ascending, as in the original.
- k <= 0 returns [].
- Do not mutate items.
- Must handle 300,000 items within 3 seconds.
- Do not use collections.Counter or heapq; implement the selection
  structure yourself.

Reply with exactly one ```python code block containing the complete module.
Standard library only. No tests and no example usage.""",
"tests": '''
import random, time

class RefactorTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(mod.top_k_frequent(["a","b","a","c","a","b"], 2),
                         [("a", 3), ("b", 2)])

    def test_tie_by_str(self):
        self.assertEqual(mod.top_k_frequent(["b","a","c","a","b","c"], 3),
                         [("a", 2), ("b", 2), ("c", 2)])
        self.assertEqual(mod.top_k_frequent([2, 10, 2, 10], 2),
                         [(2, 2), (10, 2)])

    def test_k_zero_and_large(self):
        self.assertEqual(mod.top_k_frequent([1, 2], 0), [])
        self.assertEqual(mod.top_k_frequent([1, 2], 5), [(1, 1), (2, 1)])

    def test_no_mutation(self):
        data = ["x", "y", "x"]
        mod.top_k_frequent(data, 1)
        self.assertEqual(data, ["x", "y", "x"])

    def test_performance(self):
        rnd = random.Random(7)
        data = [rnd.randrange(20000) for _ in range(300000)]
        t0 = time.perf_counter()
        out = mod.top_k_frequent(data, 10)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 3.0, f"too slow: {elapsed:.2f}s")
        self.assertEqual(len(out), 10)
        expected = {}
        for v in data:
            expected[v] = expected.get(v, 0) + 1
        top = sorted(expected.items(), key=lambda kv: (-kv[1], str(kv[0])))[:10]
        self.assertEqual([(k, v) for k, v in out], top)
''',
},
{
"key": "longctx",
"difficulty": "hard",
"prompt": """The module below implements a thread-safe inventory. It contains a
concurrency/correctness bug in reserve(): stock can be oversold because the
availability check is missing. Fix the module.

```python
""" + LONGCTX_CODE + """```

Required behaviour after the fix:
- reserve() raises InsufficientStock when quantity > available, and leaves
  the reservation unchanged in that case.
- reserve() never lets reserved exceed on_hand, even with concurrent callers.
- release(), ship(), restock(), snapshot(), total_value_cents() keep working
  exactly as before.
- Keep the public API and class names unchanged.

Reply with exactly one ```python code block containing the corrected module.
Standard library only. No tests and no example usage.""",
"tests": '''
import threading

class InventoryTests(unittest.TestCase):
    def make(self):
        inv = mod.Inventory()
        inv.add_item("A", "Apple", 100, 5)
        return inv

    def test_basic_flow(self):
        inv = self.make()
        self.assertEqual(inv.reserve("A", 3), 3)
        inv.release("A", 1)
        inv.ship("A", 2)
        snap = inv.snapshot()["A"]
        self.assertEqual((snap["on_hand"], snap["reserved"], snap["available"]),
                         (3, 0, 3))

    def test_insufficient(self):
        inv = self.make()
        inv.reserve("A", 4)
        with self.assertRaises(mod.InsufficientStock):
            inv.reserve("A", 2)
        self.assertEqual(inv.snapshot()["A"]["reserved"], 4)

    def test_zero_stock(self):
        inv = self.make()
        inv.reserve("A", 5)
        with self.assertRaises(mod.InsufficientStock):
            inv.reserve("A", 1)

    def test_validation(self):
        inv = self.make()
        with self.assertRaises(ValueError):
            inv.reserve("A", 0)
        with self.assertRaises(KeyError):
            inv.reserve("Z", 1)

    def test_restock_and_value(self):
        inv = self.make()
        inv.restock("A", 5)
        self.assertEqual(inv.snapshot()["A"]["on_hand"], 10)
        self.assertEqual(inv.total_value_cents(), 1000)

    def test_concurrent_reserve_never_oversells(self):
        inv = mod.Inventory()
        inv.add_item("A", "Apple", 100, 50)
        ok, lock = [], threading.Lock()
        def worker():
            for _ in range(20):
                try:
                    inv.reserve("A", 1)
                    with lock: ok.append(1)
                except mod.InsufficientStock:
                    pass
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join(10)
        self.assertLessEqual(len(ok), 50)
        self.assertEqual(inv.snapshot()["A"]["reserved"], len(ok))
''',
},
]
