#!/usr/bin/env python3
"""AI 服务状态监控 — 通过 TensorFeed API 追踪外部 AI 服务可用性。

检测服务宕机/降级/恢复，生成风险事件供 monitor.py 消费。
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Optional

import requests


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# Services the user actually depends on — these trigger alerts.
# Other TensorFeed services are tracked but only logged (no alert).
CRITICAL_SERVICES = {
    "Claude API",
    "OpenAI API",
    "Google Gemini",
    "GitHub Copilot",
    "DeepSeek",
    "Groq",
    "Hugging Face",
}

TENSORFEED_URL = "https://tensorfeed.ai/api/status"


class ServiceWatcher:
    """Polls TensorFeed and tracks AI service state transitions."""

    def __init__(self, proxy: Optional[str] = None, critical: Optional[set[str]] = None):
        self._proxy = {"http": proxy, "https": proxy} if proxy else None
        self._critical = critical or CRITICAL_SERVICES
        self._last_state: dict[str, str] = {}   # service_name → status
        self._last_poll_ts: float = 0
        self._last_alert_ts: dict[str, float] = {}  # service_name → last alert time
        self._alert_cooldown = 600  # 10 min between alerts for same service

    def _fetch(self) -> Optional[dict]:
        """Fetch current status from TensorFeed. Returns parsed JSON or None."""
        try:
            r = requests.get(TENSORFEED_URL, proxies=self._proxy, timeout=15)
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            return None

    def _parse_services(self, data: dict) -> dict[str, dict]:
        """Extract service_name → {status, components} from TensorFeed response."""
        result = {}
        for svc in data.get("services", []):
            name = svc.get("name", "")
            if not name:
                continue
            result[name] = {
                "status": svc.get("status", "unknown"),
                "provider": svc.get("provider", ""),
                "components": svc.get("components", []),
            }
        return result

    def poll(self) -> dict:
        """Poll TensorFeed once. Returns a result dict with:
        {
            "ok": bool,
            "ts": iso_timestamp,
            "services": {name: status, ...},
            "alerts": [{risk_event}, ...],   # new outages
            "recoveries": [{recovery_event}, ...],  # services that came back
        }
        """
        t0 = time.monotonic()
        raw = self._fetch()
        latency_ms = (time.monotonic() - t0) * 1000

        if raw is None:
            return {"ok": False, "ts": now_iso(), "services": {}, "alerts": [], "recoveries": [],
                    "error": "TensorFeed unreachable", "latency_ms": round(latency_ms)}

        current = self._parse_services(raw)
        alerts = []
        recoveries = []

        for name, info in current.items():
            status = info["status"]
            prev = self._last_state.get(name, "")

            if prev and prev != status:
                if status in ("degraded", "outage", "down", "major_outage"):
                    # Service went down or degraded
                    if self._can_alert(name):
                        alerts.append(self._build_alert(name, prev, status, info))
                        self._last_alert_ts[name] = time.time()

                elif prev in ("degraded", "outage", "down", "major_outage") and status == "operational":
                    # Service recovered
                    recoveries.append(self._build_recovery(name, prev, status))
                    self._last_alert_ts[name] = time.time()

            self._last_state[name] = status

        # Detect new services we haven't seen before
        for name in current:
            if name not in self._last_state:
                self._last_state[name] = current[name]["status"]

        self._last_poll_ts = time.time()

        return {
            "ok": True,
            "ts": now_iso(),
            "services": {n: i["status"] for n, i in current.items()},
            "alerts": alerts,
            "recoveries": recoveries,
            "latency_ms": round(latency_ms),
        }

    def _can_alert(self, service_name: str) -> bool:
        """Check if enough time has passed since last alert for this service."""
        last = self._last_alert_ts.get(service_name, 0)
        return (time.time() - last) >= self._alert_cooldown

    def _build_alert(self, name: str, prev: str, current: str, info: dict) -> dict:
        """Build a risk event dict for a service outage."""
        is_critical = name in self._critical
        level = "high" if is_critical else "medium"

        components_str = ""
        if info.get("components"):
            broken = [c["name"] for c in info["components"]
                      if c.get("status") not in ("operational",)]
            if broken:
                components_str = f"，受影响组件：{'、'.join(broken)}"

        return {
            "ts": now_iso(),
            "type": "risk",
            "code": "SERVICE_OUTAGE",
            "level": level,
            "score": 0.75 if is_critical else 0.50,
            "flags": {"service_outage": True},
            "recommendation": (
                f"{name} 状态变更：{prev} → {current}{components_str}\n"
                f"提供商：{info.get('provider', '未知')}\n"
                f"{'⚠️ 这是你的关键依赖服务，建议切换备用方案' if is_critical else '非关键服务，仅供参考'}"
            ),
            "details": {
                "service": name,
                "provider": info.get("provider", ""),
                "previous_status": prev,
                "current_status": current,
                "is_critical": is_critical,
            },
        }

    def _build_recovery(self, name: str, prev: str, current: str) -> dict:
        """Build an info event for a service recovery."""
        return {
            "ts": now_iso(),
            "type": "info",
            "code": "SERVICE_RECOVERY",
            "level": "low",
            "score": 0,
            "flags": {"service_recovery": True},
            "recommendation": f"{name} 已恢复：{prev} → {current}",
            "details": {
                "service": name,
                "previous_status": prev,
                "current_status": current,
            },
        }

    def get_summary(self) -> dict:
        """Return current known state of all services without polling."""
        down = {n: s for n, s in self._last_state.items()
                if s in ("degraded", "outage", "down", "major_outage")}
        critical_down = {n: s for n, s in down.items() if n in self._critical}
        return {
            "total_services": len(self._last_state),
            "down_count": len(down),
            "critical_down_count": len(critical_down),
            "down_services": down,
            "critical_down": critical_down,
        }
