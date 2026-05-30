#!/usr/bin/env python3
"""API Cost Benchmark — 对比外部 API 市场价 vs LLM 处理等量数据的成本。

Usage:
  python3 api_benchmark.py --all --proxy http://127.0.0.1:10808
  python3 api_benchmark.py --api coingecko --proxy http://127.0.0.1:10808
  python3 api_benchmark.py --api openmeteo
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

import requests

# Reuse existing token counter from harness
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import count_tokens
from ledger import Ledger, compute_hash

# ── DeepSeek Pricing (from STRATEGY.md) ──────────────────
PRICE_CACHED_INPUT = 0.000000025    # ¥/token (240x cheaper than output)
PRICE_UNCACHED_INPUT = 0.000003     # ¥/token
PRICE_OUTPUT = 0.000006             # ¥/token

# ── API Market Price Estimates ───────────────────────────
# Based on comparable paid API tiers (per-call price)
PRICE_TABLE: dict[str, float] = {
    "coingecko_simple":   0.0010,   # CoinAPI ~$0.001/call
    "coingecko_trending": 0.0015,   # Larger response, more data
    "openmeteo":          0.0005,   # OpenWeatherMap free tier equivalent
    "tensorfeed":         0.0005,   # Status page API typical pricing
}

# Exchange rate (approximate)
USD_TO_CNY = 7.25

RESULTS_DIR = Path(__file__).resolve().parent / "experiments" / "results"


# ── Data Classes ─────────────────────────────────────────

@dataclass
class ApiCall:
    """Result of a single API call."""
    name: str
    url: str
    status_code: int = 0
    response_bytes: int = 0
    response_tokens: int = 0
    latency_ms: float = 0.0
    error: str = ""
    response_hash: str = ""

    @property
    def ok(self) -> bool:
        return self.status_code == 200 and not self.error

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "url": self.url,
            "status_code": self.status_code,
            "response_bytes": self.response_bytes,
            "response_tokens": self.response_tokens,
            "latency_ms": round(self.latency_ms, 1),
            "error": self.error,
            "response_hash": self.response_hash,
        }


@dataclass
class CostComparison:
    """Cost analysis for one API call — API market price vs LLM processing costs."""
    api_name: str
    response_tokens: int = 0
    api_market_price_usd: float = 0.0
    api_market_price_cny: float = 0.0
    tool_result_cost: float = 0.0       # Cached input token cost
    prompt_injection_cost: float = 0.0  # Uncached input token cost
    llm_generation_cost: float = 0.0    # Output token cost
    efficiency_ratio: float = 0.0       # How many times LLM gen is more expensive than API

    def to_dict(self) -> dict:
        return {
            "api_name": self.api_name,
            "response_tokens": self.response_tokens,
            "api_market_price_usd": round(self.api_market_price_usd, 6),
            "api_market_price_cny": round(self.api_market_price_cny, 6),
            "tool_result_cost": round(self.tool_result_cost, 6),
            "prompt_injection_cost": round(self.prompt_injection_cost, 6),
            "llm_generation_cost": round(self.llm_generation_cost, 6),
            "efficiency_ratio": round(self.efficiency_ratio, 1),
        }


# ── API Fetch Functions ──────────────────────────────────

def _api_get(url: str, proxy: Optional[dict] = None, timeout: int = 10) -> tuple[Optional[str], float, int]:
    """Make GET request. Returns (response_text, latency_ms, status_code)."""
    t0 = time.monotonic()
    try:
        r = requests.get(url, proxies=proxy, timeout=timeout)
        elapsed = (time.monotonic() - t0) * 1000
        return r.text, elapsed, r.status_code
    except requests.RequestException as e:
        elapsed = (time.monotonic() - t0) * 1000
        return str(e), elapsed, 0


def fetch_coingecko_simple(proxy: Optional[dict] = None) -> ApiCall:
    """Fetch BTC and ETH prices from CoinGecko (free, no key)."""
    url = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum&vs_currencies=usd,cny"
    text, latency, code = _api_get(url, proxy)
    call = ApiCall(name="coingecko_simple", url=url, status_code=code, latency_ms=latency)

    if code == 200 and text:
        call.response_bytes = len(text.encode())
        call.response_tokens = count_tokens(text)
        call.response_hash = compute_hash(text)
        try:
            data = json.loads(text)
            btc = data.get("bitcoin", {})
            eth = data.get("ethereum", {})
            call.error = ""
        except json.JSONDecodeError as e:
            call.error = f"JSON parse: {e}"
    else:
        call.error = text[:200] if text else f"HTTP {code}"

    return call


def fetch_coingecko_trending(proxy: Optional[dict] = None) -> ApiCall:
    """Fetch trending coins from CoinGecko (free, no key)."""
    url = "https://api.coingecko.com/api/v3/search/trending"
    text, latency, code = _api_get(url, proxy)
    call = ApiCall(name="coingecko_trending", url=url, status_code=code, latency_ms=latency)

    if code == 200 and text:
        call.response_bytes = len(text.encode())
        call.response_tokens = count_tokens(text)
        call.response_hash = compute_hash(text)
    else:
        call.error = text[:200] if text else f"HTTP {code}"

    return call


def fetch_openmeteo(proxy: Optional[dict] = None) -> ApiCall:
    """Fetch Beijing weather from Open-Meteo (free, no key, works without proxy)."""
    url = "https://api.open-meteo.com/v1/forecast?latitude=39.9&longitude=116.4&current_weather=true"
    text, latency, code = _api_get(url, proxy)
    call = ApiCall(name="openmeteo", url=url, status_code=code, latency_ms=latency)

    if code == 200 and text:
        call.response_bytes = len(text.encode())
        call.response_tokens = count_tokens(text)
        call.response_hash = compute_hash(text)
    else:
        call.error = text[:200] if text else f"HTTP {code}"

    return call


def fetch_tensorfeed(proxy: Optional[dict] = None) -> ApiCall:
    """Fetch AI service status from TensorFeed (free, no key, needs proxy in China)."""
    url = "https://tensorfeed.ai/api/status"
    text, latency, code = _api_get(url, proxy)
    call = ApiCall(name="tensorfeed", url=url, status_code=code, latency_ms=latency)

    if code == 200 and text:
        call.response_bytes = len(text.encode())
        call.response_tokens = count_tokens(text)
        call.response_hash = compute_hash(text)
    else:
        call.error = text[:200] if text else f"HTTP {code}"

    return call


# ── Cost Computation ─────────────────────────────────────

def compute_cost_comparison(call: ApiCall, price_key: str) -> CostComparison:
    """Calculate cost comparison for one API call."""
    tokens = call.response_tokens
    market_usd = PRICE_TABLE.get(price_key, 0.001)
    market_cny = market_usd * USD_TO_CNY

    tool_result_cost = tokens * PRICE_CACHED_INPUT
    prompt_injection_cost = tokens * PRICE_UNCACHED_INPUT
    llm_generation_cost = tokens * PRICE_OUTPUT

    if market_cny > 0 and llm_generation_cost > 0:
        efficiency = llm_generation_cost / market_cny
    else:
        efficiency = 0

    return CostComparison(
        api_name=call.name,
        response_tokens=tokens,
        api_market_price_usd=market_usd,
        api_market_price_cny=market_cny,
        tool_result_cost=tool_result_cost,
        prompt_injection_cost=prompt_injection_cost,
        llm_generation_cost=llm_generation_cost,
        efficiency_ratio=efficiency,
    )


# ── Benchmark Orchestrator ───────────────────────────────

def run_benchmark(apis: list[str], proxy: Optional[dict] = None, ledger: Optional[Ledger] = None) -> dict:
    """Run full benchmark: call APIs, compute costs, record to ledger.

    Args:
        apis: List of API names ('coingecko', 'openmeteo', 'tensorfeed')
        proxy: requests-style proxy dict {'https': 'http://127.0.0.1:10808'}
        ledger: Optional Ledger for audit trail

    Returns:
        Dict with 'calls', 'comparisons', 'summary'
    """
    calls: list[ApiCall] = []
    comparisons: list[CostComparison] = []

    fetch_map = {
        "coingecko": [("coingecko_simple", fetch_coingecko_simple),
                       ("coingecko_trending", fetch_coingecko_trending)],
        "openmeteo": [("openmeteo", fetch_openmeteo)],
        "tensorfeed": [("tensorfeed", fetch_tensorfeed)],
    }

    for api_name in apis:
        if api_name not in fetch_map:
            continue
        for price_key, fetch_fn in fetch_map[api_name]:
            call = fetch_fn(proxy)
            calls.append(call)

            if call.ok:
                comp = compute_cost_comparison(call, price_key)
            else:
                comp = CostComparison(api_name=call.name)

            comparisons.append(comp)

            if ledger:
                ledger.record_event("api_call",
                    api=call.name,
                    status="ok" if call.ok else "error",
                    tokens=call.response_tokens,
                    latency_ms=round(call.latency_ms, 1),
                    error=call.error[:200] if call.error else "",
                )
                if call.ok:
                    ledger.record_event("cost_comparison", **comp.to_dict())

            # Rate limit: 2s between calls
            if len(calls) < sum(len(fetch_map.get(a, [])) for a in apis):
                time.sleep(2)

    # Summary
    total_calls = len(calls)
    ok_calls = sum(1 for c in calls if c.ok)
    total_tokens = sum(c.response_tokens for c in calls if c.ok)
    total_api_cost_usd = sum(c.api_market_price_usd for c in comparisons)
    total_api_cost_cny = sum(c.api_market_price_cny for c in comparisons)
    total_llm_cost = sum(c.llm_generation_cost for c in comparisons)

    summary = {
        "total_calls": total_calls,
        "ok_calls": ok_calls,
        "total_response_tokens": total_tokens,
        "total_api_market_price_usd": round(total_api_cost_usd, 6),
        "total_api_market_price_cny": round(total_api_cost_cny, 6),
        "total_llm_generation_cost": round(total_llm_cost, 6),
        "avg_efficiency_ratio": round(
            sum(c.efficiency_ratio for c in comparisons) / len(comparisons), 1
        ) if comparisons else 0,
    }

    if ledger:
        ledger.record_event("benchmark_summary", **summary)

    return {
        "calls": [c.to_dict() for c in calls],
        "comparisons": [c.to_dict() for c in comparisons],
        "summary": summary,
    }


# ── Output Formatting ────────────────────────────────────

def print_results(result: dict):
    """Print formatted benchmark results table."""
    comparisons = result["comparisons"]
    summary = result["summary"]

    print()
    print(f"{'API':<24} {'Tokens':>8} {'Market($)':>10} {'Market(¥)':>10} "
          f"{'ToolRst(¥)':>11} {'PromptInj(¥)':>13} {'LLMGen(¥)':>11} {'效率比':>8}")
    print("-" * 108)

    for c in comparisons:
        comp = c  # dict
        tokens = comp["response_tokens"]
        if tokens == 0:
            print(f"{comp['api_name']:<24} {'(FAIL)':>8}")
            continue
        ratio = comp['efficiency_ratio']
        if ratio >= 1.0:
            ratio_str = f"{ratio:>7.1f}x"
        elif ratio > 0:
            ratio_str = f"{'API贵':>7}"
        else:
            ratio_str = f"{'--':>7}"
        print(f"{comp['api_name']:<24} {tokens:>8,} "
              f"${comp['api_market_price_usd']:>9.6f} "
              f"¥{comp['api_market_price_cny']:>9.6f} "
              f"¥{comp['tool_result_cost']:>10.6f} "
              f"¥{comp['prompt_injection_cost']:>12.6f} "
              f"¥{comp['llm_generation_cost']:>10.6f} "
              f"{ratio_str}")

    print("-" * 108)
    print(f"{'TOTAL':<24} {summary['total_response_tokens']:>8,} "
          f"${summary['total_api_market_price_usd']:>9.6f} "
          f"¥{summary['total_api_market_price_cny']:>9.6f}")
    print()

    # Insight
    if summary["avg_efficiency_ratio"] > 0:
        if summary["avg_efficiency_ratio"] >= 1.0:
            print(f"核心结论: 外部 API 调用比 LLM 生成等量数据平均便宜 {summary['avg_efficiency_ratio']:.0f}x")
        else:
            print(f"核心结论: 小数据量 API 调用与 LLM 生成成本接近 (效率比 {summary['avg_efficiency_ratio']:.1f}x)")
        print(f"  调用总市场价 ≈ ¥{summary['total_api_market_price_cny']:.4f} "
              f"(LLM 生成同样 token 需 ¥{summary['total_llm_generation_cost']:.4f})")
        print(f"  外部 API = 权威数据源 (无幻觉风险) + token 开销极低 (工具输出多为缓存命中)")
    print()


# ── CLI (standalone mode) ────────────────────────────────

def _resolve_proxy(cli_proxy: str) -> Optional[dict]:
    """Resolve proxy config. Precedence: CLI arg > HTTPS_PROXY > HTTP_PROXY."""
    proxy_url = cli_proxy or ""
    if not proxy_url:
        for env_var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            proxy_url = os.environ.get(env_var, "")
            if proxy_url:
                break
    if proxy_url:
        return {"http": proxy_url, "https": proxy_url}
    return None


def _parse_args():
    p = argparse.ArgumentParser(description="API Cost Benchmark")
    p.add_argument("--api", type=str, default="",
                   help="Comma-separated: coingecko,openmeteo,tensorfeed")
    p.add_argument("--all", action="store_true",
                   help="Benchmark all supported APIs")
    p.add_argument("--proxy", type=str, default="",
                   help="HTTP proxy URL (e.g. http://127.0.0.1:10808)")
    p.add_argument("--output", type=str, default="",
                   help="Output JSON path")
    return p.parse_args()


def main():
    args = _parse_args()

    if args.all:
        apis = ["coingecko", "openmeteo", "tensorfeed"]
    elif args.api:
        apis = [a.strip() for a in args.api.split(",")]
    else:
        print("Usage: python3 api_benchmark.py --all [--proxy URL]")
        print("       python3 api_benchmark.py --api coingecko,openmeteo [--proxy URL]")
        sys.exit(1)

    proxy = _resolve_proxy(args.proxy)
    if proxy:
        print(f"Proxy: {proxy['http']}")
    else:
        print("No proxy — some APIs may fail in China")

    ledger = Ledger(
        output_dir=str(RESULTS_DIR),
        command=f"api-benchmark --api={','.join(apis)}",
    )

    print(f"Benchmarking: {', '.join(apis)}")
    result = run_benchmark(apis, proxy=proxy, ledger=ledger)

    print_results(result)

    # Save JSON report
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = args.output or str(RESULTS_DIR / f"api_benchmark_{ts}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    ledger.record_event("report_saved", path=out_path, hash=compute_hash(result))
    run_id = ledger.close(status="completed")
    print(f"Report: {out_path}")
    print(f"Ledger: {RESULTS_DIR}/{run_id}.jsonl")


if __name__ == "__main__":
    main()
