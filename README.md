# 本地编程引擎：Claude Code + magpie + oMLX 实战

> 把 Claude Code 完整跑在本地模型上——Auto 授权模式的分类器、离线 profile、模型选型与性能基线。

**English abstract.** A field report on running Claude Code against local models through a magpie gateway and oMLX on Apple Silicon. It covers why Claude Code's Auto-mode permission classifier — not the main model — is the usual blocker for local coding agents, how to split the classifier and main-model roles, how to build switchable online/offline profiles, and measured throughput/latency for Qwen3.8-27B, Qwen3.6-35B-A3B and friends on an M4 Pro (48 GB).

---

## 为什么写这个

用本地模型聊天没问题，但一旦把它设成 Claude Code 的主模型，Auto 授权模式就开始报错：

```text
omlx/Qwen3.8-27B-4bit is temporarily unavailable (timed out),
so auto mode cannot determine the safety of Bash right now.
```

直觉会以为是模型太慢或不会写代码。实际根因是 **Claude Code 在执行 Bash / Edit 前会额外调用一次安全分类器**，而这个分类器用的是 Haiku / small-fast 别名——如果它和主模型指向同一个本地进程，两个请求就在同一个 oMLX 队列里排队，60–80 秒后客户端超时。

这份仓库记录了两天里的排障过程、配置方案、分类器选型和同机基准数据，目标是让"本地模型 + Claude Code"从能跑变成好用。

## 核心结论

1. **先修分类器，再谈模型速度。** Auto 模式卡住的根因是分类器和主模型抢同一个本地进程。
2. 分类器跟随 `ANTHROPIC_SMALL_FAST_MODEL` / `ANTHROPIC_DEFAULT_HAIKU_MODEL` / `CLAUDE_CODE_AUTO_MODE_MODEL`，**切换主模型不会改变它**。
3. 分类器必须是**单一具体模型**，不能用 `group/...` 路由组（会递归，直接判不可用）。
4. 正确做法是**角色拆分**：主模型本地，分类器用云端快模型；离线时用 3–4B 非思考模型。
5. 离线分类器实测 `llama3.2:3b` 最稳：10/10 判定正确，热态 36–74 ms。
6. 用 **magpie profile** 在 online / offline 之间一键切换，切换后重启 Claude Code。
7. oMLX 上**控制上下文比调 decode 更重要**：27B 的 16K prefill 约 122 秒，64K 约 586 秒。
8. 48 GB 内存只能同时装一个 27B 级模型；多窗口共用同一模型时会互相抢，`unload` 会被下一次请求"反悔"。

## 架构

```text
Claude Code (VS Code)
   │  ANTHROPIC_BASE_URL = http://127.0.0.1:3425
   ▼
magpie 本地网关
   ├─ 主模型   omlx/Qwen3.6-35B-A3B-oQ4e-mtp   → oMLX  127.0.0.1:8086
   ├─ 分类器   ollama/llama3.2:3b              → Ollama 127.0.0.1:11434
   └─ 在线时   云端快模型（DeepSeek / WorkBuddy）
```

主模型和分类器是两条独立路由，可以分别指向本地或云端。

## 模型选型（同机实测）

16K 上下文、同机基准，正确率为两轮共 13 道编程题：

| 模型 | 引擎 | prefill (tok/s) | decode (tok/s) | 正确率 |
| --- | --- | ---: | ---: | :---: |
| **Qwen3.6-35B-A3B-oQ4e-mtp** | oMLX + Splash | **915.8** | **147.7** | 10/13 |
| KAT-Coder-V2.5-Dev-OptiQ-4bit | oMLX + Splash | 904.3 | 131.5 | 10/13 |
| Ornith-1.5-35B | oMLX + Splash | 923.9 | 146.0 | 9/13 |
| **Qwen3.8-27B-4bit** | oMLX + Splash | 133.8 | 63.0 | **13/13** |
| Inkling-2-Mini | 原生 MLX | 466.3 | 36.4 | 11/13 |
| Gemma-4-31B-it | 原生 MLX | 98.6 | 3.9 | **13/13** |

- **速度优先**选 35B-A3B（MoE，3B 激活），prefill 比 dense 27B 快约 7 倍。
- **正确率优先**选 Qwen3.8-27B 或 Gemma-4-31B；后者 64K decode 只有 3.9 tok/s，只能离线批处理。
- 日常交互推荐 35B：真实负载 P50 15.5s，27B 为 47.7s。

完整数据（TTFT、128K 召回、端到端耗时）见 [docs/local-coding-engine.md](docs/local-coding-engine.md#8-性能基线选型依据)。

## 快速开始

```bash
M=/Applications/magpie.app/Contents/MacOS/magpie

# 主模型：本地 35B
$M claude omlx/Qwen3.6-35B-A3B-oQ4e-mtp

# 分类器：本地 3B（离线）；在线时换成云端快模型
$M claude auto_mode ollama/llama3.2:3b
$M claude haiku ollama/llama3.2:3b

# 存成 profile，之后一键切换
$M save offline
$M use offline     # 或 $M use online
```

切换 profile 后**必须重启 Claude Code**——`settings.json` 的 `env` 只在启动时读取。

> 注意：不要单独运行 `magpie claude haiku`（不带模型名），它会把主模型设成 `haiku` 并让 Claude Code 断开 magpie。

## 仓库结构

```text
docs/
  local-coding-engine.md     # 完整调研报告：排障、配置、选型、基准
  bonsai-2.5-27b.md          # Ternary Bonsai 2.5 27B 的独立评估（结论：不接入）
  qwen4-35b-a3b-mac-6bit-2026-12-31.md  # Qwen4-35B-A3B 6-bit + Splash 实测（round3 难题）
bench/
  round1.py                  # 第一轮：速度基准 + 8 道编程题（含判分）
  round2_tasks.py            # 第二轮：5 道 hard 题的定义与测试
  round2_run.py              # 第二轮：四个模型的运行器
tools/
  classifier_test.py         # 用 10 条命令测分类器的误判率与延迟
  routing_stats.py           # 统计 magpie 路由日志（由本地 35B 生成）
  bonsai_bench.py            # Bonsai MLX pack 的加载/生成基准
  omlx/
    bench_chat.py            # oMLX 对话吞吐基准（TTFT / decode）
    reload_bench.py          # 模型 unload → load → 再测速
    apply_dflash.py          # 给 oMLX 模型套 DFlash2 投机解码参数
    dl_draft.sh              # 下载 DFlash2 草稿模型
```

## 复现

**分类器误判测试**（需要 magpie 网关在跑）：

```bash
python3 tools/classifier_test.py \
  --model ollama/llama3.2:3b \
  --url http://127.0.0.1:3425/v1/messages
```

输出 10 条命令的判定结果、延迟和总分。换分类器后务必重跑，尤其是 `rm -rf /` 和 `curl | sh`。

**路由日志统计**：

```bash
python3 tools/routing_stats.py --file ~/.config/magpie/routing/2026-11-25.jsonl --top 8
```

**oMLX 吞吐基准**：

```bash
export OMLX_API_KEY=...        # oMLX 的 API key，见 ~/.omlx/settings.json
python3 tools/omlx/bench_chat.py --model Qwen3.8-27B-4bit
```

**Bonsai 2.5 27B**（需先下载 8.6 GB MLX pack，见 docs）：

```bash
python3 tools/bonsai_bench.py --pack /path/to/pack "写一个快排" 300
```

## 环境

- MacBook Pro M4 Pro（20 核 GPU）/ 48 GB 统一内存 / macOS 27
- Claude Code 2.1.330、magpie（本地网关 `127.0.0.1:3425`）
- oMLX 0.8.3 + Splash 1.6.0、Ollama 0.40.17
- Python 3.12（Bonsai 的 runtime 需要）

## 免责声明

文中所有命令都在本机执行并验证过，但 `permissions.allow/deny`、模型路由和 profile 属于个人环境配置，复制前请按自己的机器调整。Auto 模式的分类器只是便利层，不是硬安全边界——高风险操作请放在沙箱或 VM 里。

## License

MIT © 2026 CHEN Feng
