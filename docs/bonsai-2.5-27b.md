# Ternary Bonsai 2.5 27B：能不能接进 oMLX？

> 评估日期：2026-11-30 · 机器：M4 Pro 20 核 GPU / 48 GB

## 结论

**不能。** 模型质量不错、内存只要 35B 的一半，但官方 MLX 包需要自带的运行时，oMLX / mlx-lm 无法直接加载；而且在这台机器上慢 5–7 倍。

## 它是什么

PrismML 于 2026-11-24 发布，基于 `Qwen/Qwen3.8-27B` 的三值量化版本，Apache 2.0，主打 agentic coding 与端侧私有知识工作。

官方 benchmark（页面数据）：

| Benchmark | Qwen3.8 27B（满精度） | Bonsai 2 27B | Bonsai 2.5 27B |
| --- | ---: | ---: | ---: |
| SWE-bench Verified | 80.6 | 60.8 | 75.6 |
| DeepSWE v1.1 | 30.1 | 0 | 27 |
| Terminal-Bench 2.1 | 70.8 | 52.8 | 60.1 |
| AppWorld | 93.2 | 51.2 | 90.5 |
| τ³-Bench | 72.8 | 69.1 | 73.9 |
| BigCodeBench | 61.5 | 57.2 | 60.3 |
| LiveCodeBench v6 | 87.6 | 83.8 | 83.0 |

页面宣称 5.9 GB 足迹——那是 GGUF 的 PTQ1_0（5.99 GB），MLX 包实际 8.6 GB。

## 为什么不能接入

Hugging Face 上两个仓库：

| 仓库 | 体积 | 说明 |
| --- | ---: | --- |
| `prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit` | 8.6 GB | Apple 专用，需自带 `runtime/` |
| `prism-ml/Ternary-Bonsai-2.5-27B-GGUF` | 5.99–7.9 GB | llama.cpp，官方只声明 NVIDIA/Intel |

MLX 包的 `config.json`：

```json
{"model_type": "prism_hadamard_qwen35", "schema_version": 2, "base_model_type": "qwen3_5"}
```

权重存在 Hadamard 旋转基里，加载时必须用仓库里的 `Packed` 模块还原。用标准 mlx-lm 加载直接报：

```text
ValueError: Unsupported packed model schema
```

oMLX / Splash 走的是标准 mlx-lm 模型加载路径，没有这个 model_type。GGUF 那条路官方只写了 NVIDIA / Intel GPU，没有声明 Apple GPU 支持。

## 实测

用官方 MLX 包 + 自带 runtime，在 M4 Pro 上跑（`tools/bonsai_bench.py`）：

| 项目 | 结果 |
| --- | --- |
| 加载 | 0.9–2.9 s（8.6 GB 权重） |
| 峰值内存 | 9.0 GB（短 prompt）／12.3 GB（4.8K 上下文） |
| decode | 24–25 tok/s |
| prefill | 132 tok/s（4.8K prompt 用了 36 s） |
| 代码质量 | `top_k_frequent` 一次写对；routing 统计 CLI 71 行一次写对，直接跑通，133 条计数完全正确 |

对比 oMLX 上的 `Qwen3.6-35B-A3B-oQ4e-mtp`：decode 124 tok/s、prefill 915 tok/s、22.7 GB。Bonsai 内存省一半，但慢 5–7 倍，而且没有 OpenAI 兼容服务，接不进 magpie → Claude Code。

## 复现

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install mlx==0.32.0 mlx-lm==0.31.3 mlx-vlm==0.6.3 \
  transformers==5.5.0 "numpy>=2.0" "tokenizers>=0.21" "jinja2>=3.1" "pillow>=10.0"

hf download prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit --local-dir ./pack
python3 tools/bonsai_bench.py --pack ./pack "写一个快排" 300
```

需要 Python 3.12（3.14 没有对应的 wheel）。

## 什么时候值得用

内存非常紧张（例如 16 GB 机器），并且只需要独立推理、不需要接进 Claude Code 的 agent 循环时。否则继续用 oMLX 上的 35B。
