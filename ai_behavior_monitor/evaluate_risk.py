#!/usr/bin/env python3
import argparse
import json
import math
import os
import statistics
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Dict, List, Tuple


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def iso_to_ts(text: str):
    try:
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return None


def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def read_jsonl(path: str):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def clamp(value: float, min_v: float, max_v: float):
    return max(min_v, min(max_v, value))


def percentile(values: List[float], p: float):
    if not values:
        return None
    seq = sorted(values)
    if len(seq) == 1:
        return seq[0]
    rank = (len(seq) - 1) * (p / 100.0)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return seq[lo]
    return seq[lo] * (hi - rank) + seq[hi] * (rank - lo)


def cadence_entropy(intervals: List[float], bins: int = 10):
    if len(intervals) < 2:
        return 1.0
    lo = min(intervals)
    hi = max(intervals)
    if hi <= lo:
        return 0.0
    bucket_size = (hi - lo) / bins
    counts = [0] * bins
    for v in intervals:
        idx = int((v - lo) / bucket_size)
        if idx == bins:
            idx -= 1
        counts[idx] += 1
    total = sum(counts)
    probs = [c / total for c in counts if c > 0]
    entropy = -sum(p * math.log(p) for p in probs)
    max_entropy = math.log(bins)
    return clamp(entropy / max_entropy, 0.0, 1.0)


def prompt_similarity_score(prompts: List[str]):
    prompts = [p for p in prompts if p]
    if len(prompts) < 2:
        return 0.0
    scores = []
    prev = prompts[0]
    for p in prompts[1:]:
        ratio = SequenceMatcher(None, prev, p).ratio()
        scores.append(ratio)
        prev = p
    return float(sum(scores) / len(scores)) if scores else 0.0


def burst_score(event_ts: List[float], short_bucket_sec: int = 5):
    if not event_ts:
        return 0.0
    buckets = Counter(int(t // short_bucket_sec) for t in event_ts)
    peak = max(buckets.values())
    total = len(event_ts)
    return clamp(peak / max(total, 1), 0.0, 1.0)


def compute_metrics(events: List[dict], now_ts: float, cfg: dict):
    monitor_cfg = cfg["monitor"]
    window_sec = float(monitor_cfg["window_sec"])
    recent = []
    for ev in events:
        ts = iso_to_ts(ev.get("ts", ""))
        if ts is None:
            continue
        if now_ts - ts <= window_sec:
            recent.append((ts, ev))

    recent.sort(key=lambda x: x[0])
    event_times = [x[0] for x in recent]
    intervals = [event_times[i] - event_times[i - 1] for i in range(1, len(event_times))]
    prompts = [x[1].get("prompt", "") for x in recent]
    tokens = [int(x[1].get("tokens_used", 0)) for x in recent]
    contexts = [int(x[1].get("context_length", 0)) for x in recent]

    count = len(recent)
    rate_per_min = count * (60.0 / window_sec)
    rate_ref = float(monitor_cfg["rate_limit_per_min_reference"])

    metrics = {
        "ts": now_iso(),
        "window_sec": window_sec,
        "event_count": count,
        "rate_per_min": round(rate_per_min, 4),
        "cadence_entropy": round(cadence_entropy(intervals), 6),
        "burst_score": round(burst_score(event_times), 6),
        "rate_limit_proximity": round(clamp(rate_per_min / max(rate_ref, 1e-9), 0.0, 1.5), 6),
        "prompt_similarity_score": round(prompt_similarity_score(prompts), 6),
        "tokens_total": int(sum(tokens)),
        "tokens_avg": round(statistics.mean(tokens), 4) if tokens else 0.0,
        "context_length_avg": round(statistics.mean(contexts), 4) if contexts else 0.0,
    }
    return metrics


def compute_dynamic_thresholds(metrics_history: List[dict], cfg: dict):
    base = cfg["thresholds"].copy()
    if not metrics_history:
        return base

    bursts = [float(x.get("burst_score", 0.0)) for x in metrics_history]
    entropies = [float(x.get("cadence_entropy", 1.0)) for x in metrics_history]
    rates = [float(x.get("rate_limit_proximity", 0.0)) for x in metrics_history]
    sims = [float(x.get("prompt_similarity_score", 0.0)) for x in metrics_history]

    p90_burst = percentile(bursts, 90)
    p10_entropy = percentile(entropies, 10)
    p90_rate = percentile(rates, 90)
    p90_sim = percentile(sims, 90)

    if p90_burst is not None:
        base["burst_threshold"] = clamp(max(base["burst_threshold"], p90_burst * 1.05), 0.1, 0.99)
    if p10_entropy is not None:
        base["entropy_min_threshold"] = clamp(min(base["entropy_min_threshold"], p10_entropy * 0.95), 0.01, 0.95)
    if p90_rate is not None:
        base["rate_limit_warn_threshold"] = clamp(max(base["rate_limit_warn_threshold"], p90_rate * 1.05), 0.2, 1.5)
    if p90_sim is not None:
        base["prompt_similarity_threshold"] = clamp(max(base["prompt_similarity_threshold"], p90_sim * 1.03), 0.1, 0.99)

    return base


def risk_level(score: float, cfg: dict):
    medium = float(cfg["thresholds"]["risk_level_medium"])
    high = float(cfg["thresholds"]["risk_level_high"])
    if score >= high:
        return "high"
    if score >= medium:
        return "medium"
    return "low"


def evaluate(metrics: dict, thresholds: dict, cfg: dict):
    weights = cfg["risk_weights"]
    alpha = float(weights["alpha"])
    beta = float(weights["beta"])
    gamma = float(weights["gamma"])
    delta = float(weights["delta"])

    burst_component = clamp(metrics["burst_score"], 0.0, 1.0)
    entropy_component = clamp(1.0 - metrics["cadence_entropy"], 0.0, 1.0)
    rate_component = clamp(metrics["rate_limit_proximity"], 0.0, 1.0)
    sim_component = clamp(metrics["prompt_similarity_score"], 0.0, 1.0)

    score = (
        alpha * burst_component
        + beta * entropy_component
        + gamma * rate_component
        + delta * sim_component
    )
    score = clamp(score, 0.0, 1.0)

    flags = {
        "burst_high": metrics["burst_score"] >= float(thresholds["burst_threshold"]),
        "entropy_low": metrics["cadence_entropy"] <= float(thresholds["entropy_min_threshold"]),
        "rate_close_to_limit": metrics["rate_limit_proximity"] >= float(thresholds["rate_limit_warn_threshold"]),
        "prompt_similarity_high": metrics["prompt_similarity_score"] >= float(thresholds["prompt_similarity_threshold"]),
    }

    details = {
        "score": round(score, 6),
        "level": risk_level(score, cfg),
        "components": {
            "burst_component": round(burst_component, 6),
            "entropy_component": round(entropy_component, 6),
            "rate_component": round(rate_component, 6),
            "similarity_component": round(sim_component, 6),
        },
        "flags": flags,
        "thresholds": thresholds,
    }
    return details


def pick_history_window(metrics_rows: List[dict], now_ts: float, sec: float):
    subset = []
    for row in metrics_rows:
        ts = iso_to_ts(row.get("ts", ""))
        if ts is None:
            continue
        if now_ts - ts <= sec:
            subset.append(row)
    return subset


def run_once(cfg: dict):
    now_ts = time.time()
    events = read_jsonl(cfg["paths"]["events_jsonl"])
    metrics_rows = read_jsonl(cfg["paths"]["metrics_jsonl"])

    metrics = compute_metrics(events, now_ts, cfg)
    short_rows = pick_history_window(metrics_rows, now_ts, cfg["monitor"]["dynamic_window_short_sec"])
    long_rows = pick_history_window(metrics_rows, now_ts, cfg["monitor"]["dynamic_window_long_sec"])

    # Use long window first; if sparse, fall back to short window.
    history_for_threshold = long_rows if len(long_rows) >= 20 else short_rows
    thresholds = compute_dynamic_thresholds(history_for_threshold, cfg)
    risk = evaluate(metrics, thresholds, cfg)

    return {"metrics": metrics, "risk": risk, "history_count": len(history_for_threshold)}


def main():
    parser = argparse.ArgumentParser(description="Evaluate behavior risk once")
    parser.add_argument("--config", default="./config.json")
    parser.add_argument("--print-json", action="store_true")
    args = parser.parse_args()

    cfg = load_json(args.config)
    result = run_once(cfg)
    if args.print_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        risk = result["risk"]
        level_cn = {"low": "低", "medium": "中", "high": "高"}.get(risk['level'], risk['level'])
        print(f"风险等级：{level_cn}  评分：{risk['score']}  触发标志：{risk['flags']}")


if __name__ == "__main__":
    main()
