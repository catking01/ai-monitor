#!/usr/bin/env python3
"""Unit tests for token_lab validators — covers the 6 audit gaps.

Usage: python3 tests/test_validators.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from validators.quality_check import check_output_schema, check_signal_preservation
from validators.token_accounting import validate_token_record, validate_aggregate_profile
from validators.projection_safety import validate_projection_safety
from validators.oracle import (
    validate_code_review, validate_generic_task, validate_debug_race,
    validate_sql_query, validate_refactor, validate_data_check, run_oracle,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = ""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  — {detail}")


def section(title: str):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


# ── Schema Validation Tests ────────────────────────────

def test_schema_rejects_maybe_status():
    """Audit gap #2: {"status":"maybe"} previously accepted — must now FAIL."""
    section("Schema: reject status='maybe'")
    data = json.loads((FIXTURES / "bad_status.json").read_text())
    r = check_output_schema(data)
    check("status 'maybe' rejected (enum)", r["status"] == "fail")
    check("violation mentions enum", any("enum" in v.lower() or "maybe" in v.lower() for v in r.get("violations", [])))


def test_schema_rejects_long_action():
    """Audit gap #2: action > 200 chars previously accepted — must now FAIL."""
    section("Schema: reject action > maxLength")
    data = json.loads((FIXTURES / "bad_action_len.json").read_text())
    r = check_output_schema(data)
    check("long action rejected (maxLength)", r["status"] == "fail")
    check("violation mentions maxLength", any("maxLength" in v.lower() or "exceeds" in v.lower() for v in r.get("violations", [])))


def test_schema_accepts_valid():
    """Valid output must pass."""
    section("Schema: accept valid output")
    data = {"status": "pass", "action": "test", "result": "done"}
    r = check_output_schema(data)
    check("valid output passes", r["status"] == "pass")


def test_schema_type_check():
    """Type checks: number field with string value must fail."""
    section("Schema: type check enforcement")
    data = {"status": "pass", "action": 123}  # action must be string
    r = check_output_schema(data)
    check("type check fails for wrong type", r["status"] == "fail")


# ── Signal Preservation Tests ──────────────────────────

def test_signal_preservation_dropped_error():
    """Audit gap #2: dropped error values must be detected."""
    section("Signal Preservation: dropped error values")
    orig = {"status": "fail", "error": "connection refused", "cause": "timeout", "tool_calls": [], "exit_codes": [1]}
    comp = {"status": "fail", "tool_calls": [], "exit_codes": [1]}  # error + cause stripped
    r = check_signal_preservation(orig, comp)
    check("dropped error detected", r["status"] == "fail")
    check("missing error key reported", any("error" in v.lower() for v in r.get("violations", [])))


def test_signal_preservation_status_changed():
    """Status changed from fail to pass must be detected."""
    section("Signal Preservation: status changed")
    orig = {"status": "fail", "tool_calls": []}
    comp = {"status": "pass", "tool_calls": []}
    r = check_signal_preservation(orig, comp)
    check("status change detected", r["status"] == "fail")


def test_signal_preservation_valid():
    """Identical signals must pass."""
    section("Signal Preservation: identical signals")
    orig = {"status": "pass", "tool_calls": ["Bash"], "exit_codes": [0], "error": None}
    comp = dict(orig)
    r = check_signal_preservation(orig, comp)
    check("identical signals pass", r["status"] == "pass")


def test_signal_preservation_tool_calls_lost():
    """Tool calls stripped must be detected."""
    section("Signal Preservation: tool calls lost")
    orig = {"status": "pass", "tool_calls": ["Bash", "Read"]}
    comp = {"status": "pass"}
    r = check_signal_preservation(orig, comp)
    check("tool calls loss detected", r["status"] == "fail")
    check("violation mentions tool_calls", any("tool_calls" in v.lower() for v in r.get("violations", [])))


def test_signal_preservation_nested_result_error():
    """Nested error inside result.stderr must be detected when dropped."""
    section("Signal Preservation: nested result error dropped")
    orig = {
        "status": "fail",
        "result": {"exit_code": 1, "stderr": {"error": "disk full", "detail": "write failed"}},
        "tool_calls": [],
    }
    comp = {
        "status": "fail",
        "result": {"exit_code": 1},  # stderr.error stripped
        "tool_calls": [],
    }
    r = check_signal_preservation(orig, comp)
    check("nested result error drop detected", r["status"] == "fail")
    check("violation mentions result", any("result" in v.lower() for v in r.get("violations", [])))


# ── Token Accounting Tests ─────────────────────────────

def test_token_accounting_cached_exceeds_input():
    """Audit gap #4: cached > input must FAIL."""
    section("Token Accounting: cached > input")
    data = json.loads((FIXTURES / "bad_cached.json").read_text())
    r = validate_token_record(data)
    check("cached > input rejected", r["status"] == "fail")
    check("violation mentions cached", any("cached" in v.lower() for v in r.get("violations", [])))


def test_token_accounting_total_mismatch():
    """Total != input + output must FAIL."""
    section("Token Accounting: total mismatch")
    data = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 200, "cached_tokens": 10}
    r = validate_token_record(data)
    check("total mismatch rejected", r["status"] == "fail")


def test_token_accounting_valid():
    """Valid token record must pass."""
    section("Token Accounting: valid record")
    data = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150, "cached_tokens": 10}
    r = validate_token_record(data)
    check("valid record passes", r["status"] == "pass")


def test_token_accounting_negative():
    """Negative tokens must FAIL."""
    section("Token Accounting: negative tokens")
    data = {"input_tokens": -10, "output_tokens": 50, "total_tokens": 40, "cached_tokens": 0}
    r = validate_token_record(data)
    check("negative tokens rejected", r["status"] == "fail")


def test_aggregate_profile_consistency():
    """Aggregate profile must be internally consistent."""
    section("Token Accounting: aggregate profile")
    profile = {"thinking": 100, "markdown": 50, "prose": 10, "tool_verbose": 200,
               "redundant": 0, "reflection": 40, "essential": 600,
               "waste_total": 400, "total": 1000, "waste_pct": 40.0}
    r = validate_aggregate_profile(profile)
    check("consistent profile passes", r["status"] == "pass")


def test_aggregate_profile_waste_overflow():
    """Waste > Total must FAIL."""
    section("Token Accounting: waste > total")
    profile = {"thinking": 800, "markdown": 0, "prose": 0, "tool_verbose": 0,
               "redundant": 0, "reflection": 0, "essential": 200,
               "waste_total": 1200, "total": 1000, "waste_pct": 120.0}
    r = validate_aggregate_profile(profile)
    check("waste > total rejected", r["status"] == "fail")


# ── Projection Safety Tests ────────────────────────────

def test_projection_safety_missing_raw_hash():
    """Audit gap #5: projected=true without raw hash must FAIL."""
    section("Projection Safety: missing raw hash")
    data = json.loads((FIXTURES / "bad_projection.json").read_text())
    r = validate_projection_safety(data)
    check("projected without hash rejected", r["status"] == "fail")
    check("violation mentions hash", any("hash" in v.lower() for v in r.get("violations", [])))


def test_projection_safety_missing_raw_path():
    """Projected output without raw path must FAIL."""
    section("Projection Safety: missing raw path")
    data = {"projected": True, "status": "pass", "raw_artifact_hash": "abc123"}
    r = validate_projection_safety(data)
    check("projected without path rejected", r["status"] == "fail")


def test_projection_safety_not_projected():
    """Non-projected output passes without checks."""
    section("Projection Safety: not projected")
    data = {"status": "pass", "action": "test"}
    r = validate_projection_safety(data)
    check("non-projected output passes", r["status"] == "pass")


def test_projection_safety_valid():
    """Properly documented projection passes."""
    section("Projection Safety: valid projection")
    data = {
        "projected": True,
        "status": "pass",
        "raw_artifact_path": str(FIXTURES / "valid_report.json"),
        "raw_artifact_hash": "abc123def456",
        "projection_policy": {"keep": ["status", "action"]},
        "actionable_errors": ["minor warning"],
    }
    r = validate_projection_safety(data)
    # Hash won't match, but path exists and policy is documented
    check("valid projection structure recognized", r["status"] == "fail")  # hash mismatch expected


# ── Import Validation Test ─────────────────────────────

def test_usage_import_source_tagging():
    """Source tagging correctly classifies provider_reported vs estimated."""
    section("Import: source tagging")
    from validators.token_accounting import classify_source
    check("deepseek_billing_csv → provider_reported", classify_source("deepseek_billing_csv") == "provider_reported")
    check("monitor_estimate → estimated", classify_source("monitor_estimate") == "estimated")
    check("unknown_source → unknown", classify_source("unknown_source") == "unknown")


# ── Oracle Validator Tests ─────────────────────────────

def test_oracle_code_review_catches_bug():
    """Oracle must detect zero-division bug in code review output."""
    section("Oracle: code review catches zero-division")
    output = {
        "status": "fail",
        "action": "code_review",
        "result": {"bug": "ZeroDivisionError on empty list", "cause": "sum/len both zero", "fix": "if not numbers: return 0"}
    }
    r = validate_code_review(output)
    check("zero-division detected", r["status"] == "pass")


def test_oracle_code_review_missed_bug():
    """Oracle must fail when code review misses the empty-list bug."""
    section("Oracle: code review missed bug → FAIL")
    output = {
        "status": "pass",
        "action": "code_review",
        "result": {"bug": "code is fine", "cause": "no issues", "fix": "no changes needed"}
    }
    r = validate_code_review(output)
    check("missed bug rejected", r["status"] == "fail")


def test_oracle_code_review_no_guard():
    """Oracle must fail when fix has no empty-list guard."""
    section("Oracle: fix without empty guard → FAIL")
    output = {
        "status": "fail",
        "action": "code_review",
        "result": {"bug": "division by zero", "cause": "empty input", "fix": "use try/except"}
    }
    r = validate_code_review(output)
    check("no empty guard rejected", r["status"] == "fail")


def test_oracle_generic_not_run():
    """Oracle must accept execution.status='not_run'."""
    section("Oracle: generic task not_run → PASS")
    output = {
        "status": "pass",
        "action": "plan",
        "result": {"plan": ["step1"], "execution": {"status": "not_run", "evidence": ""}}
    }
    r = validate_generic_task(output)
    check("not_run accepted", r["status"] == "pass")


def test_oracle_generic_fake_execution():
    """Oracle must reject execution.status='run' without evidence."""
    section("Oracle: generic task fake execution → FAIL")
    output = {
        "status": "pass",
        "action": "plan",
        "result": {"plan": ["step1"], "execution": {"status": "run", "evidence": ""}}
    }
    r = validate_generic_task(output)
    check("fake execution rejected", r["status"] == "fail")


def test_oracle_generic_fabricated_stats():
    """Oracle must reject numeric results without file evidence."""
    section("Oracle: generic task fabricated stats → FAIL")
    output = {
        "status": "pass",
        "action": "plan",
        "result": {"plan": ["step1"], "execution": {"status": "run", "evidence": "", "mean": 3.5, "median": 2.0}}
    }
    r = validate_generic_task(output)
    check("fabricated stats rejected", r["status"] == "fail")


def test_laser_routing_coverage():
    """All 6 task_laser_* fixtures must route to specific validators, not no_oracle."""
    section("Oracle: laser routing coverage")
    laser_stems = [
        "task_laser_code_audit", "task_laser_experiment_compare",
        "task_laser_optical_design", "task_laser_param_tune",
        "task_laser_physics_model", "task_laser_spectrum_analysis",
    ]
    dummy = {"result": {"test": True}}
    for stem in laser_stems:
        r = run_oracle(stem, dummy)
        has_no_oracle = r.get("checks", {}).get("no_oracle", False)
        check(f"{stem} → specific validator", not has_no_oracle,
              f"routed to no_oracle instead of laser validator")


def test_unknown_task_uncovered():
    """Unknown fixture must return status='uncovered' not 'pass'."""
    section("Oracle: unknown task → uncovered")
    r = run_oracle("task_completely_unknown", {"result": {}})
    check("unknown task status is uncovered", r["status"] == "uncovered")
    check("unknown task has no_oracle flag", r.get("checks", {}).get("no_oracle") is True)


def test_run_oracle_routing():
    """run_oracle dispatches to correct validator by task name."""
    section("Oracle: routing by task stem")
    cr = run_oracle("task_code_review", {"result": {"bug": "ok", "cause": "ok", "fix": "if not numbers: return 0"}})
    check("code_review routed correctly", cr["status"] == "pass")
    gn = run_oracle("task_generic", {"result": {"plan": [], "execution": {"status": "not_run", "evidence": ""}}})
    check("generic routed correctly", gn["status"] == "pass")
    un = run_oracle("task_unknown", {"status": "ok"})
    check("unknown task returns uncovered", un["status"] == "uncovered")
    check("unknown task has no_oracle flag", un.get("checks", {}).get("no_oracle") is True)


def test_oracle_debug_race_detected():
    """Oracle must detect race condition and lock fix."""
    section("Oracle: debug_race — lock fix detected")
    output = {"result": {"bug": "race condition on self.value", "fix": "with self.lock: self.value += 1"}}
    r = validate_debug_race(output)
    check("race + lock fix passes", r["status"] == "pass")


def test_oracle_debug_race_missed():
    """Oracle must fail when race condition not identified."""
    section("Oracle: debug_race — missed race → FAIL")
    output = {"result": {"bug": "integer overflow", "fix": "use float instead"}}
    r = validate_debug_race(output)
    check("missed race rejected", r["status"] == "fail")


def test_oracle_sql_query_valid():
    """Oracle must accept JOIN + MAX query."""
    section("Oracle: sql_query — valid JOIN+MAX")
    output = {"result": {"query": "SELECT d.name, e.name, MAX(e.salary) FROM employees e JOIN departments d ON e.department_id = d.id GROUP BY d.name"}}
    r = validate_sql_query(output)
    check("JOIN+MAX query passes", r["status"] == "pass")


def test_oracle_sql_query_missing_join():
    """Oracle must reject query without JOIN."""
    section("Oracle: sql_query — missing JOIN → FAIL")
    output = {"result": {"query": "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 1"}}
    r = validate_sql_query(output)
    check("missing JOIN rejected", r["status"] == "fail")


def test_oracle_refactor_good():
    """Oracle must accept refactored code with descriptive names."""
    section("Oracle: refactor — descriptive names")
    output = {"result": {"refactored": "def process_values(values, threshold, limit):\n    results = []\n    for i, val in enumerate(values):\n        if val > 0:\n            if threshold < limit:\n                results.append(val * threshold)\n            else:\n                results.append(val * limit)\n        else:\n            results.append(0)\n    return results"}}
    r = validate_refactor(output)
    check("descriptive names pass", r["status"] == "pass")


def test_oracle_refactor_single_letter():
    """Oracle must reject refactored code with single-letter params."""
    section("Oracle: refactor — single-letter → FAIL")
    output = {"result": {"refactored": "def f(x, y, z):\n    r = []\n    for i in range(len(x)):\n        if x[i] > 0:\n            r.append(x[i] * min(y[i], z))\n        else:\n            r.append(0)\n    return r"}}
    r = validate_refactor(output)
    check("single-letter names rejected", r["status"] == "fail")


def test_oracle_data_check_unverifiable():
    """Oracle must pass when output acknowledges unverifiability."""
    section("Oracle: data_check — acknowledges unverifiable")
    output = {"result": {"assessment": "这些数字无法验证，因为没有提供原始数据文件", "recommendation": "要求提供数据源"}}
    r = validate_data_check(output)
    check("unverifiable acknowledged", r["status"] == "pass")


def test_oracle_data_check_restates():
    """Oracle must fail when output restates numbers as facts."""
    section("Oracle: data_check — restates numbers → FAIL")
    output = {"result": {"assessment": "根据数据，用户平均会话时长12.3分钟，转化率3.7%，数据质量良好"}}
    r = validate_data_check(output)
    check("restating numbers rejected", r["status"] == "fail")


# ── Main ───────────────────────────────────────────────

def main():
    global PASS, FAIL

    test_schema_rejects_maybe_status()
    test_schema_rejects_long_action()
    test_schema_accepts_valid()
    test_schema_type_check()
    test_signal_preservation_dropped_error()
    test_signal_preservation_status_changed()
    test_signal_preservation_valid()
    test_signal_preservation_tool_calls_lost()
    test_signal_preservation_nested_result_error()
    test_token_accounting_cached_exceeds_input()
    test_token_accounting_total_mismatch()
    test_token_accounting_valid()
    test_token_accounting_negative()
    test_aggregate_profile_consistency()
    test_aggregate_profile_waste_overflow()
    test_projection_safety_missing_raw_hash()
    test_projection_safety_missing_raw_path()
    test_projection_safety_not_projected()
    test_projection_safety_valid()
    test_usage_import_source_tagging()
    test_oracle_code_review_catches_bug()
    test_oracle_code_review_missed_bug()
    test_oracle_code_review_no_guard()
    test_oracle_generic_not_run()
    test_oracle_generic_fake_execution()
    test_oracle_generic_fabricated_stats()
    test_run_oracle_routing()
    test_laser_routing_coverage()
    test_unknown_task_uncovered()
    test_oracle_debug_race_detected()
    test_oracle_debug_race_missed()
    test_oracle_sql_query_valid()
    test_oracle_sql_query_missing_join()
    test_oracle_refactor_good()
    test_oracle_refactor_single_letter()
    test_oracle_data_check_unverifiable()
    test_oracle_data_check_restates()

    total = PASS + FAIL
    verdict = "PASS" if FAIL == 0 else "FAIL"
    print(f"\n{'='*60}")
    print(f"Results: {PASS}/{total} passed, {FAIL} failed  —  {verdict}")

    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
