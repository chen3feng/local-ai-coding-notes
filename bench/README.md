# 基准测试：题目与判分

两轮共 13 道题，全部是「实现 `solution.py`」式的规格驱动任务。判分不看代码风格，只跑单元测试。

## 判分机制

- `round1.py` 里的 `HARNESS` 把模型产出的代码写成 `solution.py`，再追加该题的 `tests`，用 `unittest` 在独立子进程里执行，最后输出一行 `RESULT {json}`。
- 模型回复里可能有多个代码块，最多取前 4 个候选，按 `run - failures - errors` 选最好的一个；全部通过即判定成功。
- 每次尝试使用独立目录，超时 30–60 秒，避免互相污染。
- `pass_rate` = 通过的用例数 / 实际运行的用例数。

## 第一轮（8 题）

| key | 考察点 |
| --- | --- |
| `lru` | 带容量淘汰的 LRU 缓存（`get` 缺失返回 -1） |
| `csv` | CSV 解析：引号、转义引号、字段内换行 |
| `bucket` | 令牌桶限流器，含时间推进 |
| `topo` | 拓扑排序，含环检测 |
| `merge` | 区间合并 |
| `retry` | 带指数退避的重试装饰器 |
| `expr` | 递归下降表达式求值：优先级、一元正负、括号、错误输入（hard） |
| `glob` | `*` / `?` 通配符匹配（hard） |

## 第二轮（5 题，全部 hard）

| key | 考察点 |
| --- | --- |
| `jsonparse` | 手写 JSON 解析器（无 `json` 模块） |
| `blockingq` | 有界阻塞队列，多线程语义 |
| `bugfix` | 给定有 bug 的 TTL 缓存，修复 `purge` |
| `refactor` | 把 `top_k_frequent` 重构成更优实现 |
| `longctx` | 长上下文库存系统：异常层次、并发、边界 |

## 运行

```bash
export OMLX_API_KEY=...          # ~/.omlx/settings.json -> auth.api_key

python3 bench/round1.py          # 速度基准 + 第一轮 8 题
python3 bench/round2_run.py      # 第二轮 5 题（四个模型）
```

两个脚本都会**逐个切换模型**（48 GB 内存只装得下一个 27B 级模型），跑完把 `Qwen3.8-27B-4bit` 恢复为 pinned + default。结果写到 `bench/out/`（可用 `BENCH_OUT` 改路径）。

## 说明

- `round1.py` 同时包含速度基准：约 16K / 64K / 128K 的冷 prefill 与 decode，thinking 关闭，用随机填充绕过前缀缓存。
- 题目与判分脚本是原始运行版本的还原；模型名、路径和 API key 已参数化。
- 各模型的成绩见 [../docs/local-coding-engine.md](../docs/local-coding-engine.md#8-性能基线选型依据)。
