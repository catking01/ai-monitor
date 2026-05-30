"""Token Accounting Validator — sanity checks on token counts and source tagging.

Validates:
  - All token counts >= 0
  - cached_tokens <= input_tokens
  - total_tokens == input_tokens + output_tokens
  - Essential + waste == total
  - Source tagging: provider_reported vs estimated vs aggregated
"""

from __future__ import annotations

from typing import Optional


# Source strategy classification
PROVIDER_REPORTED_SOURCES = {
    "deepseek_billing_csv",
    "bridge_manual",
    "log_event_dedup",
    "codex_rollout_dedup",
}

ESTIMATED_SOURCES = {
    "monitor_estimate",
    "chatgpt_bridge_estimate",
}


def classify_source(source_strategy: str) -> str:
    """Classify a source_strategy as provider_reported or estimated."""
    if source_strategy in PROVIDER_REPORTED_SOURCES:
        return "provider_reported"
    if source_strategy in ESTIMATED_SOURCES:
        return "estimated"
    return "unknown"


def validate_token_record(record: dict) -> dict:
    """Validate a single token usage record.

    Returns {"status":"pass|fail", "checks":{...}, "violations":[...]}
    """
    checks = {}
    violations = []

    input_tokens = int(record.get("input_tokens") or 0)
    output_tokens = int(record.get("output_tokens") or 0)
    total_tokens = int(record.get("total_tokens") or 0)
    cached_tokens = int(record.get("cached_tokens") or 0)

    # 1. Non-negative
    for field in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
        val = record.get(field, 0)
        checks[f"{field}_nonnegative"] = isinstance(val, (int, float)) and val >= 0
        if not checks[f"{field}_nonnegative"]:
            violations.append(f"{field}={val} is negative")

    # 2. cached <= input
    checks["cached_lte_input"] = cached_tokens <= input_tokens
    if cached_tokens > input_tokens:
        violations.append(f"cached_tokens={cached_tokens} > input_tokens={input_tokens}")

    # 3. total == input + output (allow 1-token rounding)
    expected_total = input_tokens + output_tokens
    checks["total_consistency"] = abs(total_tokens - expected_total) <= 1
    if abs(total_tokens - expected_total) > 1:
        violations.append(f"total_tokens={total_tokens} != input({input_tokens}) + output({output_tokens})")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_aggregate_profile(profile: dict) -> dict:
    """Validate an aggregate WasteProfile for internal consistency.

    Returns {"status":"pass|fail", "checks":{...}, "violations":[...]}
    """
    checks = {}
    violations = []

    total = profile.get("total", 0)
    waste_total = profile.get("waste_total", 0)
    waste_pct = profile.get("waste_pct", 0)

    # Non-negative totals
    checks["total_nonnegative"] = total >= 0
    if total < 0:
        violations.append("total is negative")

    # Waste <= Total
    checks["waste_lte_total"] = waste_total <= total
    if waste_total > total:
        violations.append(f"waste_total={waste_total} > total={total}")

    # Waste percentage in [0, 100]
    checks["waste_pct_valid"] = 0 <= waste_pct <= 100
    if not (0 <= waste_pct <= 100):
        violations.append(f"waste_pct={waste_pct} out of [0, 100]")

    # Essential + waste components = total (with rounding tolerance)
    waste_components = sum(profile.get(k, 0) for k in (
        "thinking", "markdown", "prose", "tool_verbose", "redundant", "reflection"
    ))
    essential = profile.get("essential", 0)
    computed_total = essential + waste_components
    checks["components_sum_to_total"] = abs(computed_total - total) <= 2
    if abs(computed_total - total) > 2:
        violations.append(f"essential({essential}) + waste_sum({waste_components}) = {computed_total} != total({total})")

    # Waste total consistency
    checks["waste_total_consistency"] = abs(waste_total - waste_components) <= 2
    if abs(waste_total - waste_components) > 2:
        violations.append(f"waste_total({waste_total}) != waste_sum({waste_components})")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_usage_import(records: list[dict]) -> dict:
    """Validate a batch of imported usage records.

    Returns summary with source breakdown and cost assessment.
    """
    if not records:
        return {"status": "fail", "cause": "No records to validate", "records": 0}

    results = []
    provider_total = {"input": 0, "output": 0, "total": 0, "cached": 0}
    estimated_total = {"input": 0, "output": 0, "total": 0, "cached": 0}
    unknown_total = {"input": 0, "output": 0, "total": 0, "cached": 0}

    for rec in records:
        r = validate_token_record(rec)
        source = rec.get("source_strategy", rec.get("source", "unknown"))
        tag = classify_source(source)
        target = (provider_total if tag == "provider_reported"
                  else estimated_total if tag == "estimated"
                  else unknown_total)
        target["input"] += int(rec.get("input_tokens") or 0)
        target["output"] += int(rec.get("output_tokens") or 0)
        target["total"] += int(rec.get("total_tokens") or 0)
        target["cached"] += int(rec.get("cached_tokens") or 0)
        results.append({"source": source, "tag": tag, "validation": r})

    total_reported = sum(provider_total.values())
    total_estimated = sum(estimated_total.values())
    has_real_data = total_reported > 0
    failure_count = sum(1 for r in results if r["validation"]["status"] == "fail")

    if has_real_data and failure_count == 0:
        cost_assessment = "Can make real-cost claims based on provider-reported tokens."
    elif has_real_data and failure_count > 0:
        cost_assessment = (
            f"Provider-reported data available but {failure_count} record validation "
            "failures exist — review before making real-cost claims."
        )
    else:
        cost_assessment = "Cannot make real-cost claims — only tiktoken estimates available."

    return {
        "status": "pass",
        "records_validated": len(records),
        "failures": failure_count,
        "source_breakdown": {
            "provider_reported": provider_total,
            "estimated": estimated_total,
            "unknown": unknown_total,
        },
        "has_provider_reported_data": has_real_data,
        "evidence_level": "provider_reported" if has_real_data else "estimated_only",
        "cost_assessment": cost_assessment,
    }
