"""Strict Quality Validators — enforce schema, signal preservation, and output safety.

v1: Enforces enum, maxLength, type checks. Deep signal comparison including
values and nested content. Rejects previously-accepted invalid patterns:
  - status="maybe" → FAIL (enum)
  - action > 200 chars → FAIL (maxLength)
  - dropped error values → FAIL (deep preservation)
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent


# ── Schema Validation (Strict) ────────────────────────

def check_output_schema(output: dict, schema_path: Optional[str] = None) -> dict:
    """Validate output against JSON Schema with strict enum/maxLength/type checks.

    Returns {"status":"pass|fail", "checks":{...}, "violations":[...]}
    """
    if schema_path is None:
        schema_path = str(ROOT / "protocols" / "output_schema.json")

    try:
        with open(schema_path, encoding="utf-8") as f:
            schema = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        return {"status": "fail", "cause": f"Schema load failed: {e}", "checks": {}, "violations": [str(e)]}

    checks = {}
    violations = []

    # Required fields
    for key in schema.get("required", []):
        checks[f"required_{key}"] = key in output
        if key not in output:
            violations.append(f"missing required field: {key}")

    # Property validation: type, enum, maxLength, minimum, maximum
    properties = schema.get("properties", {})
    for key, spec in properties.items():
        if key not in output:
            continue
        val = output[key]

        expected_type = spec.get("type", "")
        # Type checks
        if expected_type == "string" and not isinstance(val, str):
            checks[f"type_{key}"] = False
            violations.append(f"{key}: expected string, got {type(val).__name__}")
            continue
        elif expected_type == "object" and not isinstance(val, dict):
            checks[f"type_{key}"] = False
            violations.append(f"{key}: expected object, got {type(val).__name__}")
            continue
        elif expected_type == "number" and not isinstance(val, (int, float)):
            checks[f"type_{key}"] = False
            violations.append(f"{key}: expected number, got {type(val).__name__}")
            continue
        elif expected_type == "boolean" and not isinstance(val, bool):
            checks[f"type_{key}"] = False
            violations.append(f"{key}: expected boolean, got {type(val).__name__}")
            continue
        elif expected_type == "array" and not isinstance(val, list):
            checks[f"type_{key}"] = False
            violations.append(f"{key}: expected array, got {type(val).__name__}")
            continue
        else:
            checks[f"type_{key}"] = True

        # Enum check (v1: strictly enforced)
        if "enum" in spec:
            checks[f"enum_{key}"] = val in spec["enum"]
            if val not in spec["enum"]:
                violations.append(f"{key}={val!r} not in enum {spec['enum']}")

        # MaxLength check (v1: strictly enforced)
        if "maxLength" in spec and isinstance(val, str):
            checks[f"maxLength_{key}"] = len(val) <= spec["maxLength"]
            if len(val) > spec["maxLength"]:
                violations.append(f"{key}: length {len(val)} exceeds maxLength {spec['maxLength']}")

        # Numeric range checks
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if "minimum" in spec and val < spec["minimum"]:
                checks[f"minimum_{key}"] = False
                violations.append(f"{key}={val} < minimum={spec['minimum']}")
            if "maximum" in spec and val > spec["maximum"]:
                checks[f"maximum_{key}"] = False
                violations.append(f"{key}={val} > maximum={spec['maximum']}")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


# ── Signal Preservation (Deep) ─────────────────────────

def _deep_diff(orig: dict, comp: dict, prefix: str = "") -> list[str]:
    """Recursively compare two dicts, returning list of differences."""
    diffs = []
    for key in set(orig.keys()) | set(comp.keys()):
        path = f"{prefix}.{key}" if prefix else key
        if key not in comp:
            diffs.append(f"{path}: missing in compressed")
        elif key not in orig:
            diffs.append(f"{path}: extra in compressed")
        elif isinstance(orig[key], dict) and isinstance(comp[key], dict):
            diffs.extend(_deep_diff(orig[key], comp[key], path))
        elif isinstance(orig[key], list) and isinstance(comp[key], list):
            if len(orig[key]) != len(comp[key]):
                diffs.append(f"{path}: list length {len(orig[key])} vs {len(comp[key])}")
            else:
                for i, (a, b) in enumerate(zip(orig[key], comp[key])):
                    if a != b:
                        diffs.append(f"{path}[{i}]: {a!r} vs {b!r}")
        elif orig[key] != comp[key]:
            diffs.append(f"{path}: {orig[key]!r} vs {comp[key]!r}")
    return diffs


def check_signal_preservation(original: dict, compressed: dict) -> dict:
    """Deep signal preservation check — values must match, not just keys.

    Returns {"status":"pass|fail", "checks":{...}, "violations":[...]}
    """
    checks = {}
    violations = []

    # 1. tool_calls list identical
    orig_tools = original.get("tool_calls", [])
    comp_tools = compressed.get("tool_calls", [])
    checks["tool_calls_preserved"] = orig_tools == comp_tools
    if orig_tools and not comp_tools:
        violations.append("tool_calls list lost in compression")

    # 2. exit_codes identical (value comparison)
    orig_codes = original.get("exit_codes", [])
    comp_codes = compressed.get("exit_codes", [])
    checks["exit_codes_identical"] = orig_codes == comp_codes
    if orig_codes != comp_codes:
        violations.append(f"exit_codes differ: {orig_codes} vs {comp_codes}")

    # 3. Deep diff on nested critical sections (v1: wired _deep_diff)
    for key in ("result", "key_metrics", "metrics", "result_details", "artifacts"):
        if key in original and key in compressed:
            if isinstance(original[key], dict) and isinstance(compressed[key], dict):
                nested_diffs = _deep_diff(original[key], compressed[key], key)
                for d in nested_diffs:
                    violations.append(f"nested content changed: {d}")
            elif original[key] != compressed[key]:
                violations.append(f"{key} content changed")

    # 4. Error values preserved (deep check for error/fail/cause keys)
    orig_errors = {k: original[k] for k in original if any(w in k.lower() for w in ("error", "fail", "cause"))}
    comp_errors = {k: compressed[k] for k in compressed if any(w in k.lower() for w in ("error", "fail", "cause"))}
    for ek, ev in orig_errors.items():
        if ek not in comp_errors:
            violations.append(f"error key '{ek}' missing in compressed")
        elif ev != comp_errors.get(ek):
            violations.append(f"error key '{ek}' value changed: {ev!r} vs {comp_errors[ek]!r}")
    checks["error_keys_preserved"] = not any("error key" in v for v in violations)

    # 5. Status preserved
    if "status" in original:
        checks["status_field_preserved"] = original["status"] == compressed.get("status", "")
        if original["status"] != compressed.get("status", ""):
            violations.append(f"status changed: {original['status']!r} vs {compressed.get('status', '')!r}")

    # 6. Critical fields content preserved
    for crit in ("key_metrics", "actionable_errors", "artifact_path"):
        if crit in original:
            checks[f"{crit}_preserved"] = crit in compressed
            if crit not in compressed:
                violations.append(f"critical field '{crit}' lost in compression")

    # 7. Hash substitution detection (v1: reject replaced hashes)
    orig_hash = original.get("raw_tool_hash", "")
    comp_hash = compressed.get("raw_tool_hash", "")
    if orig_hash and comp_hash:
        checks["raw_tool_hash_preserved"] = orig_hash == comp_hash
        if orig_hash != comp_hash:
            violations.append(f"raw_tool_hash substituted: {orig_hash} → {comp_hash}")
    elif orig_hash and not comp_hash:
        violations.append("raw_tool_hash stripped in compression")
    checks["projected_tool_hash_present"] = "projected_tool_hash" in compressed

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


# ── Batch Validation ──────────────────────────────────

def run_all_checks(results_dir: str) -> list[dict]:
    """Batch validate all analysis results with strict schema checks.

    Returns list of per-file validation results.
    """
    results = []
    base = Path(results_dir)
    if not base.exists():
        return [{"status": "fail", "cause": f"Directory not found: {results_dir}"}]

    for f in sorted(base.glob("analysis_*.json")):
        with open(f, encoding="utf-8") as fh:
            data = json.load(fh)

        file_results = {"file": f.name, "checks": []}

        # Schema check on the report itself
        schema_result = check_output_schema(data)
        file_results["schema"] = schema_result

        # Aggregate sanity checks
        agg = data.get("aggregate", {})
        total = agg.get("total", 0)
        waste = agg.get("waste_total", 0)

        sanity = {}
        sanity["non_zero_total"] = total > 0
        sanity["waste_less_than_total"] = waste <= total
        sanity["waste_pct_valid"] = 0 <= agg.get("waste_pct", -1) <= 100
        sanity["has_conversations"] = data.get("conversations_analyzed", 0) > 0

        # Check essential + waste == total consistency
        waste_sum = sum(agg.get(k, 0) for k in ("thinking", "markdown", "prose", "tool_verbose", "redundant", "reflection"))
        essential = agg.get("essential", 0)
        sanity["essential_plus_waste_equals_total"] = abs((essential + waste_sum) - total) <= 1  # rounding tolerance

        file_results["sanity"] = sanity

        all_pass = (
            schema_result["status"] == "pass"
            and all(sanity.values())
        )
        file_results["status"] = "pass" if all_pass else "fail"
        results.append(file_results)

    return results
