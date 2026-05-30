#!/usr/bin/env python3
"""关联引擎 — 检测外部 AI 服务宕机与用户行为异常的因果关系。

当 TensorFeed 检测到服务宕机时，分析最近的行为 metrics：
  - retry_storm:  速率暴增 + 突发度升高 → 在反复重试宕机的服务
  - repeated_prompts: 提示词相似度升高 → 失败后重复相同请求
  - silent_failover:  速率骤降 → 已自动切换到备用方案
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def iso_to_ts(iso_str: str) -> float:
    """Parse ISO timestamp to epoch seconds."""
    try:
        if iso_str.endswith("Z"):
            iso_str = iso_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(iso_str)
        return dt.timestamp()
    except (ValueError, TypeError):
        return 0.0


class CorrelationEngine:
    """Analyzes behavioral metrics around service outage events."""

    def __init__(self, metrics_jsonl: str):
        self._metrics_path = metrics_jsonl

    def analyze(self, outage_event: dict) -> Optional[dict]:
        """Check if a service outage correlates with behavioral anomalies.

        Args:
            outage_event: From ServiceWatcher.poll()['alerts'], with keys:
                ts, service (in details), previous_status, current_status

        Returns:
            CorrelatedRisk dict or None if no significant correlation found.
        """
        service = outage_event.get("details", {}).get("service", "Unknown")
        outage_ts = iso_to_ts(outage_event.get("ts", ""))

        if not outage_ts:
            return None

        # Read metrics from 5 min before to 5 min after outage
        window_before = outage_ts - 300
        window_after = outage_ts + 300

        before_metrics, after_metrics = self._split_metrics(window_before, outage_ts, window_after)

        if not before_metrics and not after_metrics:
            return None

        patterns = self._detect_patterns(before_metrics, after_metrics)

        if not patterns:
            return None

        # Compute overall confidence
        confidence = self._compute_confidence(patterns)
        if confidence < 0.3:
            return None

        recommendation = self._build_recommendation(service, patterns)

        return {
            "ts": now_iso(),
            "type": "risk",
            "code": "CORRELATED_OUTAGE",
            "level": "high" if confidence >= 0.6 else "medium",
            "score": round(confidence, 2),
            "flags": {"correlated_outage": True},
            "recommendation": recommendation,
            "details": {
                "service": service,
                "outage_ts": outage_event.get("ts", ""),
                "patterns": patterns,
                "confidence": round(confidence, 2),
                "before_samples": len(before_metrics),
                "after_samples": len(after_metrics),
            },
        }

    def _read_recent_metrics(self, since_ts: float, until_ts: float) -> list[dict]:
        """Read metrics rows within a time window."""
        rows = []
        if not os.path.exists(self._metrics_path):
            return rows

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
                if ts == 0:
                    continue
                if since_ts <= ts <= until_ts:
                    rows.append(row)

        return rows

    def _split_metrics(self, start_ts: float, split_ts: float, end_ts: float) -> tuple[list[dict], list[dict]]:
        """Split metrics into before-outage and after-outage groups."""
        all_rows = self._read_recent_metrics(start_ts, end_ts)
        before = [r for r in all_rows if iso_to_ts(r.get("ts", "")) < split_ts]
        after = [r for r in all_rows if iso_to_ts(r.get("ts", "")) >= split_ts]
        return before, after

    @staticmethod
    def _avg(rows: list[dict], field: str) -> float:
        if not rows:
            return 0.0
        vals = [float(r.get(field, 0)) for r in rows]
        return sum(vals) / len(vals)

    @staticmethod
    def _max(rows: list[dict], field: str) -> float:
        if not rows:
            return 0.0
        return max(float(r.get(field, 0)) for r in rows)

    def _detect_patterns(self, before: list[dict], after: list[dict]) -> list[dict]:
        """Detect behavioral patterns from metrics change."""
        patterns = []

        # Pattern 1: Retry storm — rate spike + burst increase
        rate_before = self._avg(before, "rate_per_min")
        rate_after = self._avg(after, "rate_per_min")
        burst_before = self._avg(before, "burst_score")
        burst_after = self._avg(after, "burst_score")

        if rate_before > 0 and rate_after > rate_before * 1.5:
            severity = "high" if rate_after > rate_before * 3 else "medium"
            patterns.append({
                "type": "retry_storm",
                "severity": severity,
                "rate_before": round(rate_before, 1),
                "rate_after": round(rate_after, 1),
                "rate_change_pct": round((rate_after - rate_before) / rate_before * 100),
                "burst_before": round(burst_before, 2),
                "burst_after": round(burst_after, 2),
            })

        # Pattern 2: Repeated prompts — similarity score spike
        sim_before = self._avg(before, "prompt_similarity_score")
        sim_after = self._avg(after, "prompt_similarity_score")

        if sim_before > 0 and sim_after > max(sim_before * 1.3, 0.6):
            patterns.append({
                "type": "repeated_prompts",
                "severity": "medium",
                "sim_before": round(sim_before, 2),
                "sim_after": round(sim_after, 2),
                "sim_change_pct": round((sim_after - sim_before) / sim_before * 100) if sim_before else 0,
            })

        # Pattern 3: Silent failover — rate drops to near zero
        rate_max_before = self._max(before, "rate_per_min")
        rate_max_after = self._max(after, "rate_per_min")

        if rate_max_before > 1.0 and rate_max_after < 0.5 and len(after) >= 5:
            patterns.append({
                "type": "silent_failover",
                "severity": "low",
                "rate_max_before": round(rate_max_before, 1),
                "rate_max_after": round(rate_max_after, 1),
                "note": "用户可能已切换到备用方案",
            })

        return patterns

    @staticmethod
    def _compute_confidence(patterns: list[dict]) -> float:
        """Compute overall confidence from detected patterns."""
        weights = {
            "retry_storm": 0.85,
            "repeated_prompts": 0.60,
            "silent_failover": 0.40,
        }
        severity_mult = {"high": 1.0, "medium": 0.8, "low": 0.5}

        total = 0.0
        for p in patterns:
            w = weights.get(p["type"], 0.5)
            s = severity_mult.get(p["severity"], 0.5)
            total += w * s

        return min(total, 1.0)

    @staticmethod
    def _build_recommendation(service: str, patterns: list[dict]) -> str:
        """Build human-readable recommendation from detected patterns."""
        lines = [f"⚠️ {service} 服务异常，关联分析检测到以下行为模式："]

        for p in patterns:
            ptype = p["type"]
            if ptype == "retry_storm":
                lines.append(
                    f"• 重试风暴：请求速率从 {p['rate_before']}/min 升至 {p['rate_after']}/min "
                    f"(+{p['rate_change_pct']}%)，突发度 {p['burst_before']}→{p['burst_after']}"
                )
                lines.append("  → 建议立即切换到备用模型 (Groq/DeepSeek)，避免浪费重试 token")
            elif ptype == "repeated_prompts":
                lines.append(
                    f"• 提示词重复：相似度从 {p['sim_before']} 升至 {p['sim_after']}"
                )
                lines.append("  → 请求可能在反复失败，检查是否需要调整 prompt 或切换模型")
            elif ptype == "silent_failover":
                lines.append(
                    f"• 静默切换：请求速率从 {p['rate_max_before']}/min 骤降至 {p['rate_max_after']}/min"
                )
                lines.append("  → 似乎已自动切换到备用方案，确认当前使用的模型")

        return "\n".join(lines)
