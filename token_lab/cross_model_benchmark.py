#!/usr/bin/env python3
"""跨模型成本基准测试 — 通过 FreeLLMAPI 对比多个免费模型的 token 效率。

用法:
  python3 cross_model_benchmark.py --base-url http://localhost:3001/v1 --api-key KEY
  python3 cross_model_benchmark.py --base-url http://localhost:3001/v1 --api-key KEY --models gemini,deepseek,groq
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ledger import Ledger

RESULTS_DIR = Path(__file__).resolve().parent / "experiments" / "results"

# Standard test prompts — varied complexity levels
TEST_PROMPTS = [
    ("simple", "用一句话解释什么是全微分。"),
    ("medium", "写一个 Python 函数计算斐波那契数列第 n 项，要求 O(log n) 时间复杂度。"),
    ("complex", "请用中文解释锁模光纤激光器中 NPE 和 NALM 两种锁模机制的区别，包括物理原理、优缺点和典型参数。"),
]

# Model pricing ($/1M tokens) — estimates for comparison
MODEL_PRICING = {
    "deepseek-chat":       {"input": 0.27,  "output": 1.10},
    "gemini-2.5-flash":    {"input": 0.0,   "output": 0.0},
    "groq-llama-4":        {"input": 0.0,   "output": 0.0},
    "cerebras-qwen3":      {"input": 0.0,   "output": 0.0},
    "mistral-large":       {"input": 0.0,   "output": 0.0},
    "github-gpt-4o":       {"input": 0.0,   "output": 0.0},
    "cloudflare-kimi":     {"input": 0.0,   "output": 0.0},
    "cohere-command-a":    {"input": 0.0,   "output": 0.0},
    "zhipu-glm-4.5":       {"input": 0.0,   "output": 0.0},
    "sambanova-deepseek":  {"input": 0.0,   "output": 0.0},
}

DEFAULT_MODELS = ["gemini-2.5-flash", "groq-llama-4", "deepseek-chat"]


@dataclass
class ModelResult:
    model: str
    prompt_type: str
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    routed_via: str = ""
    fallback_attempts: int = 0
    estimated_cost_usd: float = 0.0
    output_text: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "prompt_type": self.prompt_type,
            "latency_ms": round(self.latency_ms, 1),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "routed_via": self.routed_via,
            "fallback_attempts": self.fallback_attempts,
            "estimated_cost_usd": round(self.estimated_cost_usd, 8),
            "output_preview": self.output_text[:150] if self.output_text else "",
            "error": self.error,
        }


def benchmark_model(client, model: str, prompt: str, prompt_type: str) -> ModelResult:
    """Run a single model benchmark."""
    result = ModelResult(model=model, prompt_type=prompt_type)

    try:
        t0 = time.monotonic()
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=512,
        )
        result.latency_ms = (time.monotonic() - t0) * 1000

        result.output_text = resp.choices[0].message.content or ""
        usage = resp.usage
        if usage:
            result.prompt_tokens = usage.prompt_tokens or 0
            result.completion_tokens = usage.completion_tokens or 0
            result.total_tokens = usage.total_tokens or 0

        result.routed_via = resp.headers.get("x-routed-via", "")
        result.fallback_attempts = int(resp.headers.get("x-fallback-attempts", 0))

        # Estimate cost
        pricing = MODEL_PRICING.get(model, {"input": 0, "output": 0})
        input_cost = result.prompt_tokens / 1_000_000 * pricing["input"]
        output_cost = result.completion_tokens / 1_000_000 * pricing["output"]
        result.estimated_cost_usd = input_cost + output_cost

    except Exception as e:
        result.error = f"{type(e).__name__}: {e}"

    return result


def run_benchmark(
    base_url: str,
    api_key: str,
    models: list[str],
    prompts: list[tuple[str, str]] = None,
    ledger: Optional[Ledger] = None,
) -> list[ModelResult]:
    """Run benchmark across multiple models and prompts."""
    from openai import OpenAI

    client = OpenAI(base_url=base_url, api_key=api_key, timeout=30)

    if prompts is None:
        prompts = TEST_PROMPTS

    results: list[ModelResult] = []

    for model in models:
        for prompt_type, prompt_text in prompts:
            print(f"  {model} [{prompt_type}]...", end=" ", flush=True)
            result = benchmark_model(client, model, prompt_text, prompt_type)

            status = "OK" if not result.error else f"FAIL: {result.error[:60]}"
            cost_str = f"${result.estimated_cost_usd:.6f}"
            route_str = f"via={result.routed_via}" if result.routed_via else ""
            print(f"{result.latency_ms:.0f}ms {result.total_tokens}t {cost_str} {route_str} {status}")

            results.append(result)

            if ledger:
                ledger.record_event("model_benchmark", **result.to_dict())

            # Rate limit: small delay between calls
            time.sleep(1)

        # Extra delay between models
        time.sleep(2)

    return results


def print_summary(results: list[ModelResult]):
    """Print a formatted comparison table."""
    # Aggregate by model
    model_stats: dict[str, dict] = {}
    for r in results:
        if r.error:
            continue
        if r.model not in model_stats:
            model_stats[r.model] = {"count": 0, "total_latency": 0, "total_tokens": 0,
                                     "total_cost": 0.0, "total_input": 0, "total_output": 0,
                                     "fallbacks": 0}
        s = model_stats[r.model]
        s["count"] += 1
        s["total_latency"] += r.latency_ms
        s["total_tokens"] += r.total_tokens
        s["total_cost"] += r.estimated_cost_usd
        s["total_input"] += r.prompt_tokens
        s["total_output"] += r.completion_tokens
        s["fallbacks"] += r.fallback_attempts

    print()
    print(f"{'Model':<25} {'Avg ms':>8} {'Avg tok':>8} {'Input':>8} {'Output':>8} {'Cost$':>10} {'Fallback':>9}")
    print("-" * 85)
    for model in sorted(model_stats.keys()):
        s = model_stats[model]
        n = s["count"]
        print(f"{model:<25} {s['total_latency']/n:>8.0f} {s['total_tokens']/n:>8.0f} "
              f"{s['total_input']//n:>8} {s['total_output']//n:>8} "
              f"${s['total_cost']:>9.6f} {s['fallbacks']:>8}")

    print()
    # Find cheapest and fastest
    if len(model_stats) >= 2:
        cheapest = min(model_stats.items(), key=lambda x: x[1]["total_cost"])
        fastest = min(model_stats.items(), key=lambda x: x[1]["total_latency"] / x[1]["count"])
        print(f"最便宜: {cheapest[0]} (${cheapest[1]['total_cost']:.6f})")
        print(f"最快:   {fastest[0]} ({fastest[1]['total_latency']/fastest[1]['count']:.0f}ms)")
        print()


def main():
    parser = argparse.ArgumentParser(description="Cross-model token efficiency benchmark")
    parser.add_argument("--base-url", default="http://localhost:3001/v1",
                        help="FreeLLMAPI base URL")
    parser.add_argument("--api-key", default="freellmapi-default",
                        help="FreeLLMAPI API key")
    parser.add_argument("--models", type=str, default="",
                        help="Comma-separated model names (default: 3 popular free models)")
    parser.add_argument("--output", type=str, default="",
                        help="Output JSON path")
    args = parser.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else DEFAULT_MODELS

    print(f"Base URL: {args.base_url}")
    print(f"Models: {', '.join(models)}")
    print(f"Prompts: {len(TEST_PROMPTS)} types (simple/medium/complex)")
    print()

    ledger = Ledger(output_dir=str(RESULTS_DIR), command=f"cross-model --models={','.join(models)}")

    try:
        results = run_benchmark(args.base_url, args.api_key, models, ledger=ledger)
    except Exception as e:
        print(f"Error connecting to FreeLLMAPI: {e}")
        print("Make sure FreeLLMAPI is running: npm run dev")
        ledger.close(status="failed", error=str(e))
        sys.exit(1)

    print_summary(results)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = args.output or str(RESULTS_DIR / f"cross_model_{ts}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump([r.to_dict() for r in results], f, ensure_ascii=False, indent=2)

    ledger.close(status="completed")
    print(f"Report: {out_path}")


if __name__ == "__main__":
    main()
