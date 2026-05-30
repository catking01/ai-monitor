"""Thin wrapper around DeepSeek API (OpenAI-compatible).

Usage:
    DEEPSEEK_API_KEY=sk-... python3 call_model.py --system rules.md --prompt task.md

Returns JSON with: status, result (parsed model output), raw_text, usage, model.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

DEEPSEEK_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


def _extract_json(text: str) -> tuple[dict | None, str]:
    """Parse JSON from model output, handling markdown code blocks."""
    # Strip ```json ... ``` wrapper
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text), text
    except json.JSONDecodeError:
        return None, text


def call_deepseek(
    system_prompt: str,
    user_prompt: str,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.0,
) -> dict:
    """Call DeepSeek API, return structured result with usage."""
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not set in environment")

    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=DEEPSEEK_BASE)

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=temperature,
    )

    raw_text = response.choices[0].message.content or ""
    parsed, clean_text = _extract_json(raw_text)

    usage = {
        "prompt_tokens": response.usage.prompt_tokens if response.usage else 0,
        "completion_tokens": response.usage.completion_tokens if response.usage else 0,
        "total_tokens": response.usage.total_tokens if response.usage else 0,
    }

    # V4 缓存统计 (prompt_cache_hit_tokens / prompt_cache_miss_tokens)
    cache_hit = getattr(response.usage, "prompt_cache_hit_tokens", 0) or 0
    cache_miss = getattr(response.usage, "prompt_cache_miss_tokens", 0) or 0
    cache_total = cache_hit + cache_miss
    cache_hit_rate = round(cache_hit / cache_total, 4) if cache_total > 0 else None

    return {
        "status": "pass",
        "action": "api_call",
        "result": parsed if parsed else {"raw_text": clean_text},
        "raw_text": raw_text,
        "model": model,
        "usage": usage,
        "finish_reason": response.choices[0].finish_reason,
        "cache": {
            "hit_tokens": cache_hit,
            "miss_tokens": cache_miss,
            "hit_rate": cache_hit_rate,
        },
    }


def main():
    import argparse

    p = argparse.ArgumentParser(description="Call DeepSeek API")
    p.add_argument("--system", required=True, help="System prompt file")
    p.add_argument("--prompt", required=True, help="User prompt file")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--temperature", type=float, default=0.0)
    args = p.parse_args()

    system = Path(args.system).read_text(encoding="utf-8")
    prompt = Path(args.prompt).read_text(encoding="utf-8")

    result = call_deepseek(system, prompt, args.model, args.temperature)

    print(json.dumps(result, ensure_ascii=False, indent=2))

    # 缓存命中率摘要
    cache = result.get("cache", {})
    if cache.get("hit_rate") is not None:
        rate = cache["hit_rate"]
        emoji = "✓" if rate >= 0.9 else ("⚠" if rate >= 0.5 else "✗")
        print(f"\n缓存命中率: {rate:.1%} {emoji}  (hit={cache['hit_tokens']}, miss={cache['miss_tokens']})")

    return 0 if result.get("status") == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
