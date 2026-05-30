import json
from pathlib import Path
from collections import Counter
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
INPUT_PATH = ROOT / "telemetry" / "log_events.jsonl"
NORMALIZED_PATH = ROOT / "telemetry" / "normalized_events.jsonl"
NOISE_PATH = ROOT / "telemetry" / "noise_events.jsonl"
SUMMARY_PATH = ROOT / "telemetry" / "event_normalization_summary.json"

TOKEN_USAGE_KEYWORDS = [
    "input_tokens", "output_tokens", "prompt_tokens",
    "completion_tokens", "total_tokens", "token_count",
    "cached_tokens", "rate_limits", "usage",
]

LLM_MODEL_KEYWORDS = [
    "gpt", "claude", "gemini", "openai",
    "anthropic", "llm", "chat.completions", "responses",
]

LLM_CALL_KEYWORDS = [
    "model", "request", "response",
]

RETRY_KEYWORDS = [
    "retry", "rate_limit", "429", "timeout",
]

NOISE_KEYWORDS = [
    "css", "calc(", "stylesheet", "renderer",
    "devtools", "vscode-file", "telemetry", "extension host",
]

def classify_event(raw_line):
    line_lower = raw_line.lower()

    is_token_usage = any(kw in line_lower for kw in TOKEN_USAGE_KEYWORDS)

    is_retry = any(kw in line_lower for kw in RETRY_KEYWORDS)

    has_llm_trigger = any(kw in line_lower for kw in LLM_CALL_KEYWORDS)
    has_model_indicator = any(kw in line_lower for kw in LLM_MODEL_KEYWORDS)
    is_llm_call = has_llm_trigger and has_model_indicator

    is_noise = any(kw in line_lower for kw in NOISE_KEYWORDS)

    if is_noise and not is_token_usage and not is_retry:
        reasons = [kw for kw in NOISE_KEYWORDS if kw in line_lower]
        return "noise", 0.0, reasons

    if is_token_usage:
        score = 0.9
        if any(kw in line_lower for kw in ["token_count", "rate_limits"]):
            score = 1.0
        elif any(kw in line_lower for kw in ["input_tokens", "output_tokens", "prompt_tokens", "completion_tokens"]):
            score = 0.95
        return "token_usage", score, None

    if is_retry:
        score = 0.85
        if any(kw in line_lower for kw in ["rate_limit", "429"]):
            score = 0.9
        return "retry_event", score, None

    if is_llm_call:
        score = 0.7
        return "llm_call", score, None

    return "unknown", 0.2, None

def normalize_events():
    if not INPUT_PATH.exists():
        print(f"Input file not found: {INPUT_PATH}")
        return

    events = []
    with open(INPUT_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    normalized_events = []
    noise_events = []

    type_counts = Counter()
    noise_reason_counts = Counter()
    agent_type_counts = Counter()
    total = len(events)

    for event in events:
        raw_line = event.get("raw_line", "")
        norm_type, score, noise_reasons = classify_event(raw_line)

        event["normalized_type"] = norm_type
        event["signal_score"] = score
        event["is_noise"] = False
        event["noise_reason"] = None

        if norm_type == "noise":
            event["is_noise"] = True
            event["noise_reason"] = noise_reasons
            noise_events.append(event)
            type_counts["noise"] += 1
            agent_type_counts[f"{event['agent']}_noise"] += 1
            for reason in noise_reasons:
                noise_reason_counts[reason] += 1
        else:
            normalized_events.append(event)
            type_counts[norm_type] += 1
            agent_type_counts[f"{event['agent']}_{norm_type}"] += 1

    NORMALIZED_PATH.parent.mkdir(parents=True, exist_ok=True)

    with open(NORMALIZED_PATH, "w", encoding="utf-8") as f:
        for event in normalized_events:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    with open(NOISE_PATH, "w", encoding="utf-8") as f:
        for event in noise_events:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_input_events": total,
        "normalized_events": len(normalized_events),
        "noise_events": len(noise_events),
        "type_distribution": dict(type_counts.most_common()),
        "noise_reason_distribution": dict(noise_reason_counts.most_common()),
        "agent_type_distribution": dict(agent_type_counts.most_common()),
        "output": {
            "normalized": str(NORMALIZED_PATH),
            "noise": str(NOISE_PATH),
        },
    }

    with open(SUMMARY_PATH, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    print(json.dumps(summary, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    normalize_events()
