#!/usr/bin/env python3
"""FreeLLMAPI Fallback Monitor — 监控多模型路由健康状态。

通过定期调用 FreeLLMAPI 的模型路由，追踪：
  - Fallback 频率（主模型限流/宕机时自动切换）
  - 路由目标分布（哪些模型实际承载了请求）
  - 限流状态（429 响应频率）

被动模式：FreeLLMAPI 未运行时静默跳过，不产生告警。
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class FallbackMonitor:
    """Monitors FreeLLMAPI routing health via periodic probe requests."""

    def __init__(self, base_url: str = "http://localhost:3001/v1", api_key: str = "freellmapi-default"):
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._available = False       # FreeLLMAPI is reachable
        self._last_probe_ts: float = 0
        self._consecutive_failures: int = 0
        self._consecutive_high_fallback: int = 0

        # Rolling stats
        self._recent_routes: list[str] = []    # Last 20 routed_via values
        self._recent_fallbacks: list[int] = []  # Last 20 fallback_attempts
        self._rate_limited_count: int = 0

        self._last_alert_ts: dict[str, float] = {}
        self._alert_cooldown = 600  # 10 min

    def _probe(self) -> Optional[dict]:
        """Send a minimal probe request through FreeLLMAPI.

        Returns:
            {"routed_via": str, "fallback_attempts": int, "latency_ms": float, "error": str} or None
        """
        import urllib.request
        import json

        url = f"{self._base_url}/chat/completions"
        payload = json.dumps({
            "model": "auto",
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 5,
        }).encode("utf-8")

        req = urllib.request.Request(url, data=payload, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        })

        try:
            t0 = time.monotonic()
            with urllib.request.urlopen(req, timeout=10) as resp:
                latency = (time.monotonic() - t0) * 1000
                routed = resp.headers.get("x-routed-via", "")
                fallback = int(resp.headers.get("x-fallback-attempts", 0))
                return {
                    "routed_via": routed,
                    "fallback_attempts": fallback,
                    "latency_ms": round(latency, 1),
                    "error": "",
                }
        except urllib.error.HTTPError as e:
            if e.code == 429:
                return {
                    "routed_via": "",
                    "fallback_attempts": -1,
                    "latency_ms": 0,
                    "error": "rate_limited",
                }
            return None
        except Exception:
            return None

    def poll(self) -> Optional[dict]:
        """Probe FreeLLMAPI. Returns a risk event if issues detected, or None.

        Should be called every 5 minutes by the daemon.
        """
        result = self._probe()

        if result is None:
            self._consecutive_failures += 1
            if self._consecutive_failures == 1:
                self._available = False
            return None

        # Service is reachable
        self._consecutive_failures = 0
        prev_available = self._available
        self._available = True

        # Track stats
        routed = result["routed_via"]
        fallback = result["fallback_attempts"]
        error = result["error"]

        if routed:
            self._recent_routes.append(routed)
            if len(self._recent_routes) > 20:
                self._recent_routes.pop(0)

        if fallback >= 0:
            self._recent_fallbacks.append(fallback)
            if len(self._recent_fallbacks) > 20:
                self._recent_fallbacks.pop(0)

        # Detection 1: FreeLLMAPI just came online
        if not prev_available and self._available:
            return {
                "type": "info",
                "code": "FREELM_AVAILABLE",
                "level": "low",
                "score": 0,
                "flags": {"freellm_available": True},
                "recommendation": f"FreeLLMAPI 已连接，路由至 {routed}，延迟 {result['latency_ms']:.0f}ms",
                "details": {"routed_via": routed, "latency_ms": result["latency_ms"]},
            }

        # Detection 2: Rate limited
        if error == "rate_limited":
            self._rate_limited_count += 1
            if self._can_alert("rate_limit"):
                return {
                    "type": "risk",
                    "code": "FREELM_RATE_LIMITED",
                    "level": "medium",
                    "score": 0.45,
                    "flags": {"freellm_rate_limited": True},
                    "recommendation": "FreeLLMAPI 上游模型全部限流 (429)。请检查各平台 API Key 配额，或降低调用频率。",
                    "details": {"consecutive_failures": self._consecutive_failures},
                }

        # Detection 3: High fallback frequency
        if self._recent_fallbacks:
            avg_fallback = sum(self._recent_fallbacks) / len(self._recent_fallbacks)
            high_count = sum(1 for f in self._recent_fallbacks if f >= 3)
            high_ratio = high_count / len(self._recent_fallbacks)

            if high_ratio >= 0.3 and len(self._recent_fallbacks) >= 4:
                self._consecutive_high_fallback += 1
                if self._consecutive_high_fallback >= 2 and self._can_alert("high_fallback"):
                    # Find most-used fallback models
                    from collections import Counter
                    route_counts = Counter(self._recent_routes[-10:])
                    top_routes = route_counts.most_common(3)

                    return {
                        "type": "risk",
                        "code": "FREELM_HIGH_FALLBACK",
                        "level": "medium",
                        "score": 0.55,
                        "flags": {"freellm_high_fallback": True},
                        "recommendation": (
                            f"FreeLLMAPI 高回退率：最近 {len(self._recent_fallbacks)} 次请求中 "
                            f"{(high_ratio*100):.0f}% 需要 ≥3 次 fallback。\n"
                            f"主要路由目标：{', '.join(f'{m}×{c}' for m, c in top_routes)}\n"
                            f"平均回退次数：{avg_fallback:.1f}\n"
                            f"建议：检查主模型 API Key 是否有效，或调整 Fallback Chain 优先级。"
                        ),
                        "details": {
                            "avg_fallback": round(avg_fallback, 1),
                            "high_ratio": round(high_ratio, 2),
                            "sample_count": len(self._recent_fallbacks),
                            "top_routes": top_routes,
                        },
                    }
            else:
                self._consecutive_high_fallback = 0

        # Detection 4: Model routing changed significantly
        if len(self._recent_routes) >= 10:
            from collections import Counter
            route_counts = Counter(self._recent_routes[-10:])
            # If a single model handles >80% of traffic, log it
            dominant = route_counts.most_common(1)[0]
            if dominant[1] >= 8:
                # Only alert if it's a fallback model (not the intended primary)
                pass  # Info only, don't alert on normal routing

        return None

    def _can_alert(self, key: str) -> bool:
        last = self._last_alert_ts.get(key, 0)
        if time.time() - last < self._alert_cooldown:
            return False
        self._last_alert_ts[key] = time.time()
        return True

    def get_stats(self) -> dict:
        return {
            "available": self._available,
            "consecutive_failures": self._consecutive_failures,
            "recent_fallbacks": self._recent_fallbacks[-5:] if self._recent_fallbacks else [],
            "recent_routes": list(set(self._recent_routes[-10:])) if self._recent_routes else [],
            "rate_limited_count": self._rate_limited_count,
        }
