#!/usr/bin/env python3
"""Benchmark a Ternary Bonsai 2.5 27B MLX pack (schema v2, vision-capable).

The pack is not loadable by stock mlx-lm: weights live in a Hadamard-rotated
basis and need the loader shipped inside the pack (`runtime/vision_artifact.py`).
Download it first:

    hf download prism-ml/Ternary-Bonsai-2.5-27B-mlx-2bit --local-dir ./pack
    python -m pip install -r ./pack/runtime/requirements.txt   # Python 3.12

Usage:
    python3 bonsai_bench.py --pack ./pack "Write quicksort" 300
    python3 bonsai_bench.py --pack ./pack @prompt.txt 800
"""

import argparse
import sys
import time
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True, help="path to the downloaded pack directory")
    ap.add_argument("prompt", help="prompt text, or @path/to/file")
    ap.add_argument("max_tokens", nargs="?", type=int, default=256)
    args = ap.parse_args()

    pack = Path(args.pack).expanduser().resolve()
    if not (pack / "config.json").is_file():
        sys.exit(f"not a pack directory: {pack}")

    sys.path.insert(0, str(pack / "runtime"))
    from mlx_vlm import generate
    from mlx_vlm.prompt_utils import apply_chat_template
    from vision_artifact import chat_config, load_vl_model

    prompt_text = args.prompt
    if prompt_text.startswith("@"):
        prompt_text = Path(prompt_text[1:]).read_text()

    t0 = time.time()
    model, processor, config = load_vl_model(pack)
    print(f"load={time.time() - t0:.1f}s")

    prompt = apply_chat_template(
        processor, chat_config(config), prompt_text,
        num_images=0, enable_thinking=False,
    )
    t1 = time.time()
    result = generate(
        model, processor, prompt, image=None,
        max_tokens=args.max_tokens, temperature=0, verbose=True,
    )
    print(f"wall={time.time() - t1:.1f}s")
    print("---")
    print(result if isinstance(result, str) else result.text)


if __name__ == "__main__":
    main()
