"""Projection Safety Validator — ensures compressed output is traceable to raw source.

Checks:
  - If output is projected/compressed, raw artifact path + hash MUST exist
  - Raw artifact must exist on disk at the claimed path
  - Raw artifact hash must match the claimed hash
  - Actionable errors must survive projection
  - Projection policy must be documented
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def validate_projection_safety(output: dict) -> dict:
    """Validate that projected/compressed output is safely traceable to raw source.

    Returns {"status":"pass|fail", "checks":{...}, "violations":[...]}
    """
    checks = {}
    violations = []

    is_projected = output.get("projected", False) or "projected" in output

    # If not projected, no special checks needed (pass)
    if not is_projected and "raw_artifact_path" not in output and "raw_artifact_hash" not in output:
        # Not a compressed output — nothing to check
        return {"status": "pass", "checks": {"not_projected": True}, "violations": []}

    # 1. raw_artifact_path required
    raw_path = output.get("raw_artifact_path", "")
    checks["has_raw_artifact_path"] = bool(raw_path)
    if not raw_path:
        violations.append("projected/compressed output must have raw_artifact_path")

    # 2. raw_artifact_hash required
    raw_hash = output.get("raw_artifact_hash", "")
    checks["has_raw_artifact_hash"] = bool(raw_hash) and len(raw_hash) >= 8
    if not raw_hash:
        violations.append("projected/compressed output must have raw_artifact_hash")

    # 3. Raw artifact must exist on disk
    if raw_path:
        checks["raw_artifact_exists"] = os.path.exists(raw_path)
        if not os.path.exists(raw_path):
            violations.append(f"raw_artifact_path={raw_path!r} does not exist on disk")

        # 4. Hash must match
        if os.path.exists(raw_path) and raw_hash:
            try:
                content = Path(raw_path).read_bytes()
                actual_hash = hashlib.sha256(content).hexdigest()[:16]
                checks["raw_artifact_hash_matches"] = actual_hash == raw_hash
                if actual_hash != raw_hash:
                    violations.append(f"raw_artifact_hash mismatch: claimed={raw_hash}, actual={actual_hash}")
            except (OSError, PermissionError) as e:
                checks["raw_artifact_hash_matches"] = False
                violations.append(f"cannot read raw artifact: {e}")

    # 5. Actionable errors must survive projection
    actionable = output.get("actionable_errors", None)
    if actionable is not None:
        checks["actionable_errors_preserved"] = True
        if isinstance(actionable, list) and len(actionable) > 0:
            # Check that error list entries are non-empty (not stripped to "")
            for i, err in enumerate(actionable):
                if isinstance(err, str) and not err.strip():
                    violations.append(f"actionable_errors[{i}] is empty string (stripped error)")
                    checks["actionable_errors_preserved"] = False
        elif isinstance(actionable, str) and not actionable.strip():
            violations.append("actionable_errors is empty string (stripped content)")
            checks["actionable_errors_preserved"] = False
    else:
        checks["actionable_errors_preserved"] = True  # not applicable

    # 6. Projection policy documented
    policy = output.get("projection_policy", {})
    checks["projection_policy_documented"] = isinstance(policy, dict) and len(policy) > 0
    if not checks["projection_policy_documented"]:
        violations.append("projection_policy not documented in output")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_log_discard_policy(policy_text: str) -> dict:
    """Validate that a log-discard policy statement is safe.

    A safe policy must mention: raw log storage, hash verification, path references.
    Unsafe: "discard full logs" without mentioning persistence.
    """
    checks = {}
    violations = []

    unsafe_patterns = ["discard", "丢弃", "drop full logs", "drop all logs"]
    safe_patterns = ["hash", "SHA", "path", "disk", "落盘", "摘要", "reference"]

    has_unsafe = any(p.lower() in policy_text.lower() for p in unsafe_patterns)
    has_safe = any(p.lower() in policy_text.lower() for p in safe_patterns)

    checks["mentions_discard"] = has_unsafe
    checks["mentions_persistence"] = has_safe

    if has_unsafe and not has_safe:
        violations.append("Policy says 'discard logs' without mentioning disk storage + hash references")
        return {"status": "fail", "checks": checks, "violations": violations}

    return {"status": "pass", "checks": checks, "violations": []}
