#!/usr/bin/env python3
"""本地提示词内容扫描 — 使用 HuggingFace toxic-bert 做 6 维内容审核。

完全本地推理，prompt 不离开本机。被动触发，无轮询开销。

模型: unitary/toxic-bert (~400MB, 首次自动下载)
维度: toxic / severe_toxic / obscene / threat / insult / identity_hate
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from typing import Optional

CACHE_SIZE = 200
SCAN_CATEGORIES = ["toxic", "severe_toxic", "obscene", "threat", "insult", "identity_hate"]

# Risk thresholds — scores above these trigger flags
FLAG_THRESHOLDS = {
    "toxic": 0.7,
    "severe_toxic": 0.3,
    "obscene": 0.5,
    "threat": 0.5,
    "insult": 0.5,
    "identity_hate": 0.3,
}

# Chinese labels for each category
CATEGORY_CN = {
    "toxic": "毒性言论",
    "severe_toxic": "严重毒性",
    "obscene": "脏话/猥亵",
    "threat": "威胁语言",
    "insult": "侮辱性",
    "identity_hate": "身份攻击",
}


class ContentScanner:
    """Local prompt content analysis using toxic-bert."""

    def __init__(self):
        self._pipe = None
        self._loaded = False
        self._cache: OrderedDict[str, dict] = OrderedDict()
        self._stats = {"scanned": 0, "flagged": 0, "avg_ms": 0.0, "total_ms": 0.0}

    @property
    def loaded(self) -> bool:
        return self._loaded

    def _ensure_loaded(self):
        """Lazy load the model on first use."""
        if self._loaded:
            return

        from transformers import pipeline

        self._pipe = pipeline(
            "text-classification",
            model="unitary/toxic-bert",
            top_k=None,  # Return all labels
            truncation=True,
            max_length=512,
        )
        self._loaded = True

    def scan(self, text: str) -> dict:
        """Analyze a single text. Returns {category: score, ...}.

        Results are cached by text hash for 200 entries.
        """
        if not text or not text.strip():
            return {}

        text_hash = hashlib.md5(text.encode()).hexdigest()[:16]
        if text_hash in self._cache:
            self._cache.move_to_end(text_hash)
            return dict(self._cache[text_hash])

        self._ensure_loaded()

        t0 = time.monotonic()
        try:
            results = self._pipe(text[:512])  # Truncate long prompts
        except Exception:
            return {}

        elapsed = (time.monotonic() - t0) * 1000
        self._stats["scanned"] += 1
        self._stats["total_ms"] += elapsed
        self._stats["avg_ms"] = self._stats["total_ms"] / self._stats["scanned"]

        # Convert [{label: 'toxic', score: 0.01}, ...] → {toxic: 0.01, ...}
        scores = {}
        flagged = False
        if isinstance(results, list) and results and isinstance(results[0], list):
            # top_k=None returns list of lists
            for item in results[0]:
                label = item.get("label", "").lower()
                score = item.get("score", 0.0)
                if label in SCAN_CATEGORIES:
                    scores[label] = round(score, 4)
                    if score >= FLAG_THRESHOLDS.get(label, 0.5):
                        flagged = True
        elif isinstance(results, list):
            for item in results:
                label = item.get("label", "").lower()
                score = item.get("score", 0.0)
                if label in SCAN_CATEGORIES:
                    scores[label] = round(score, 4)

        if flagged:
            self._stats["flagged"] += 1

        # Cache
        self._cache[text_hash] = scores
        if len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)

        return scores

    def scan_batch(self, texts: list[str]) -> list[dict]:
        """Scan multiple texts. Returns list of {category: score, ...}."""
        return [self.scan(t) for t in texts]

    def get_stats(self) -> dict:
        return dict(self._stats)

    def detect_anomalies(self, recent_scores: list[dict]) -> Optional[dict]:
        """Check if recent prompts show concerning content patterns.

        Args:
            recent_scores: List of scan results from recent prompts (newest first)

        Returns:
            Risk event dict or None.
        """
        if not recent_scores:
            return None

        # Average toxicity over recent window
        avg_scores = {}
        max_scores = {}
        for cat in SCAN_CATEGORIES:
            vals = [s.get(cat, 0) for s in recent_scores if s]
            if vals:
                avg_scores[cat] = sum(vals) / len(vals)
                max_scores[cat] = max(vals)

        if not avg_scores:
            return None

        # Find triggered categories
        triggers = []
        for cat, threshold in FLAG_THRESHOLDS.items():
            avg = avg_scores.get(cat, 0)
            mx = max_scores.get(cat, 0)
            if avg >= threshold:
                triggers.append((cat, avg, mx, "avg"))
            elif mx >= threshold:
                triggers.append((cat, avg, mx, "peak"))

        if not triggers:
            return None

        # Build recommendation
        trigger_lines = []
        for cat, avg, mx, trigger_type in triggers:
            cn = CATEGORY_CN.get(cat, cat)
            if trigger_type == "avg":
                trigger_lines.append(f"• {cn}：均值 {avg:.2f}，峰值 {mx:.2f}（持续偏高）")
            else:
                trigger_lines.append(f"• {cn}：峰值 {mx:.2f}（单次触发）")

        score = min(0.30 + 0.15 * len(triggers), 0.85)
        level = "high" if len(triggers) >= 2 else "medium"

        return {
            "type": "risk",
            "code": "CONTENT_TOXICITY",
            "level": level,
            "score": round(score, 2),
            "flags": {"content_toxicity": True},
            "recommendation": (
                f"提示词内容审核触发 {len(triggers)} 项指标：\n"
                + "\n".join(trigger_lines)
                + f"\n\n分析范围：最近 {len(recent_scores)} 条 prompt"
                + "\n提示：如果是在测试越狱/攻击，建议记录并分析；如果是正常操作，可忽略"
            ),
            "details": {
                "categories_triggered": len(triggers),
                "avg_scores": {k: round(v, 4) for k, v in avg_scores.items()},
                "max_scores": {k: round(v, 4) for k, v in max_scores.items()},
                "triggers": [(t[0], t[2]) for t in triggers],
                "sample_count": len(recent_scores),
            },
        }
