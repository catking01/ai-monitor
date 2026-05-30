#!/usr/bin/env python3
"""使用预测 — 基于历史 metrics 数据预测用户的 AI 使用高峰时段。

分析过去 N 天的 metrics.jsonl，按小时聚合使用模式，
找出高峰时段并在接近下一个高峰时发出提醒。
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def iso_to_ts(iso_str: str) -> float:
    try:
        if iso_str.endswith("Z"):
            iso_str = iso_str[:-1] + "+00:00"
        return datetime.fromisoformat(iso_str).timestamp()
    except (ValueError, TypeError):
        return 0.0


class UsageForecast:
    """Analyze historical usage patterns and predict peak windows."""

    def __init__(self, metrics_jsonl: str):
        self._metrics_path = metrics_jsonl
        self._last_forecast_ts: float = 0

    def analyze(self, lookback_days: int = 7) -> Optional[dict]:
        """Analyze past N days of metrics and return forecast if relevant.

        Returns None if insufficient data or no clear pattern.
        """
        now_ts = datetime.now(timezone.utc).timestamp()
        since_ts = now_ts - lookback_days * 86400

        hourly = self._aggregate_by_hour(since_ts, now_ts)
        if len(hourly) < 12:  # Need at least 12 distinct hours of data
            return None

        peaks = self._find_peaks(hourly)
        if not peaks:
            return None

        next_peak = self._find_next_peak(peaks)
        if not next_peak:
            return None

        # Only alert if next peak is within 2 hours
        now_local = datetime.now(timezone.utc).astimezone()
        current_hour = now_local.hour
        peak_hour = next_peak["hour"]
        hours_until = (peak_hour - current_hour) % 24
        if hours_until > 6:
            return None

        return {
            "ts": now_iso(),
            "type": "info",
            "code": "USAGE_FORECAST",
            "level": "low",
            "score": 0.15,
            "flags": {"usage_forecast": True},
            "recommendation": self._build_recommendation(peaks, next_peak, hours_until),
            "details": {
                "lookback_days": lookback_days,
                "peak_hours": peaks,
                "next_peak": next_peak,
                "hours_until_peak": hours_until,
                "hourly_data_points": len(hourly),
            },
        }

    def _aggregate_by_hour(self, since_ts: float, until_ts: float) -> dict[int, list[float]]:
        """Aggregate rate_per_min by hour of day. Returns {hour: [rates]}."""
        hourly: dict[int, list[float]] = defaultdict(list)

        if not os.path.exists(self._metrics_path):
            return dict(hourly)

        with open(self._metrics_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue

                ts = iso_to_ts(row.get("ts", ""))
                if ts < since_ts or ts > until_ts:
                    continue

                rate = row.get("rate_per_min", 0)
                if rate is None or rate < 0:
                    continue

                # Convert UTC timestamp to local hour
                try:
                    dt = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
                except (ValueError, TypeError, KeyError):
                    continue
                local_hour = dt.astimezone().hour
                hourly[local_hour].append(rate)

        return dict(hourly)

    @staticmethod
    def _find_peaks(hourly: dict[int, list[float]]) -> list[dict]:
        """Find peak usage hours with meaningful activity."""
        if not hourly:
            return []

        peaks = []
        for hour in sorted(hourly.keys()):
            rates = hourly[hour]
            avg = sum(rates) / len(rates)
            peak = max(rates)
            # Only include hours with meaningful activity
            if avg >= 0.2 or peak >= 1.0:
                peaks.append({
                    "hour": hour,
                    "avg_rate": round(avg, 1),
                    "peak_rate": round(peak, 1),
                    "sample_count": len(rates),
                })

        peaks.sort(key=lambda p: p["avg_rate"], reverse=True)
        return peaks[:6]

    @staticmethod
    def _find_next_peak(peaks: list[dict]) -> Optional[dict]:
        """Find the next upcoming peak hour from now."""
        now_local = datetime.now(timezone.utc).astimezone()
        current_hour = now_local.hour

        for peak in sorted(peaks, key=lambda p: (p["hour"] - current_hour) % 24):
            return peak
        return None

    @staticmethod
    def _build_recommendation(peaks: list[dict], next_peak: dict, hours_until: int) -> str:
        """Build human-readable forecast message."""
        lines = [f"基于过去 7 天数据，你的 AI 使用高峰时段："]

        for p in peaks[:4]:
            bar = "█" * min(int(p["avg_rate"]), 30)
            lines.append(f"  {p['hour']:02d}:00 — 平均 {p['avg_rate']:.1f} req/min (峰值 {p['peak_rate']:.1f}) {bar}")

        if hours_until == 0:
            timing = "当前正是高峰时段"
        elif hours_until == 1:
            timing = f"下一个高峰预计在 {hours_until} 小时后 ({next_peak['hour']:02d}:00) 开始"
        else:
            timing = f"下一个高峰预计在 {hours_until} 小时后 ({next_peak['hour']:02d}:00) 开始"

        lines.append(f"\n{timing}")
        lines.append("建议：确认 API Key 余额充足，备用模型可用")

        return "\n".join(lines)
