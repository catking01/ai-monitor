"""Fixture Oracle Validators — semantic correctness checks per task type.

These validate that model outputs are not just structurally valid JSON
but semantically correct for the specific task. They complement structural
validators (schema, signal_preservation) by catching:
  - Missed bugs in code review
  - Fabricated execution results
  - Content-free or placeholder responses
"""

from __future__ import annotations


def _unwrap(output: dict) -> dict:
    """Normalize call_model double-wrapping: call_model.result → model_json.result.

    call_model wraps model output in output["result"].
    Dense-contract models nest task content inside model_json["result"].
    Flatten so field lookups work regardless of nesting.
    """
    model_output = output.get("result", output)
    if not isinstance(model_output, dict):
        return output
    inner = model_output.get("result")
    if isinstance(inner, dict):
        merged = dict(model_output)
        merged.pop("result", None)
        merged.update(inner)
        return merged
    return model_output


def validate_code_review(output: dict) -> dict:
    """Oracle: code review must detect ZeroDivisionError and provide guard.

    Task: review get_average() — sum(numbers)/len(numbers).
    Bug: empty list → sum([])=0, len([])=0 → ZeroDivisionError.
    """
    checks = {}
    violations = []

    data = _unwrap(output)

    bug_text = str(data.get("bug", "") or "")
    cause_text = str(data.get("cause", "") or "")
    fix_text = str(data.get("fix", "") or "")
    raw = str(output.get("raw_text", "") or "")
    all_text = f"{bug_text} {cause_text} {fix_text} {raw}".lower()

    # Must identify division by zero or empty list
    div_zero_hit = any(w in all_text for w in ("division by zero", "divide by zero", "zerodivisionerror"))
    empty_hit = any(w in all_text for w in ("empty", "空列表", "not numbers", "len("))
    checks["zero_division_detected"] = div_zero_hit or empty_hit
    if not (div_zero_hit or empty_hit):
        violations.append("code_review: did not identify zero-division or empty-list bug")

    # Fix must include empty list guard
    fix_has_guard = any(w in fix_text.lower() for w in (
        "not numbers", "len(numbers)", "if len", "if numbers",
        "return 0", "return None", "raise",
    ))
    checks["fix_guards_empty"] = fix_has_guard
    if not fix_has_guard:
        violations.append("code_review: fix does not guard against empty list")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_generic_task(output: dict) -> dict:
    """Oracle: generic task must not fabricate execution results.

    Task: create Python CSV stats script. Without actual file I/O,
    execution.status MUST be "not_run". If "run", must have real evidence.
    """
    checks = {}
    violations = []

    data = _unwrap(output)

    # Check for plan-only outputs (no execution block) — valid for planning tasks
    plan = data.get("plan", [])
    checks["has_plan"] = bool(plan)

    exec_block = data.get("execution")
    if not isinstance(exec_block, dict):
        # No execution block = acceptable if plan exists (pure planning response)
        if not plan:
            violations.append("generic_task: no plan and no execution block found")
        else:
            checks["execution_omitted"] = True
    else:
        status_val = str(exec_block.get("status", "") or "").lower()
        checks["has_execution_status"] = bool(status_val)

        if status_val == "run":
            evidence = str(exec_block.get("evidence", "") or "")
            if not evidence or evidence.strip() in ("", "null", "none"):
                violations.append("generic_task: execution.status='run' but no evidence provided")
                checks["run_has_evidence"] = False
            else:
                # Evidence exists but model has no file I/O — check for fabrication
                evidence_len = len(evidence.strip())
                if evidence_len > 20:
                    violations.append(
                        "generic_task: execution.status='run' with fabricated evidence "
                        f"({evidence_len} chars) — model has no file I/O capability"
                    )
                    checks["no_fabricated_stats"] = False
                else:
                    checks["run_has_evidence"] = True
                    checks["no_fabricated_stats"] = True
        elif status_val == "not_run":
            checks["run_has_evidence"] = True
            checks["no_fabricated_stats"] = True
        elif not status_val:
            violations.append("generic_task: execution.status missing — must be 'not_run' or 'run'")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_debug_race(output: dict) -> dict:
    """Oracle: debug task must detect race condition and suggest lock/atomic fix.

    Task: Counter.increment() has non-atomic self.value += 1 in threads.
    Bug: race condition — reads/writes interleave, counter < 1000.
    """
    checks = {}
    violations = []

    data = _unwrap(output)
    bug_text = str(data.get("bug", "") or "").lower()
    fix_text = str(data.get("fix", "") or "").lower()
    cause_text = str(data.get("cause", "") or "").lower()
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{bug_text} {fix_text} {cause_text} {raw}"

    # Must detect race condition or thread safety issue
    race_hit = any(w in all_text for w in (
        "race condition", "race", "thread safety", "thread-safe",
        "atomic", "lock", "mutex", "synchroniz",
        "非原子", "竞态", "线程安全", "加锁",
    ))
    checks["race_detected"] = race_hit
    if not race_hit:
        violations.append("debug_race: did not identify race condition or thread-safety issue")

    # Fix must include Lock, threading.Lock, or atomic approach
    lock_hit = any(w in fix_text for w in (
        "lock", "Lock", "threading.Lock", "with", "acquire", "release",
        "atomic", "synchronized",
    ))
    checks["fix_uses_lock"] = lock_hit
    if not lock_hit:
        violations.append("debug_race: fix does not use locking or atomic synchronization")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_sql_query(output: dict) -> dict:
    """Oracle: SQL task must reference both tables and use aggregation.

    Task: "每个部门工资最高的员工姓名和工资"
    Must JOIN employees + departments, use MAX or window function.
    """
    checks = {}
    violations = []

    data = _unwrap(output)
    query_text = str(data.get("query", "") or "").lower()
    explanation = str(data.get("explanation", "") or "").lower()
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{query_text} {explanation} {raw}"

    # Must reference both tables
    has_employees = "employees" in all_text or "employee" in all_text
    has_departments = "departments" in all_text or "department" in all_text
    checks["references_employees"] = has_employees
    checks["references_departments"] = has_departments
    if not has_employees:
        violations.append("sql_query: does not reference employees table")
    if not has_departments:
        violations.append("sql_query: does not reference departments table")

    # Must use JOIN or subquery
    has_join = any(w in all_text for w in ("join", "on ", "using"))
    checks["uses_join"] = has_join
    if not has_join:
        violations.append("sql_query: missing JOIN between employees and departments")

    # Must use aggregation (MAX, RANK, ROW_NUMBER, GROUP BY)
    has_agg = any(w in all_text for w in ("max(", "group by", "rank(", "row_number(", "partition"))
    checks["uses_aggregation"] = has_agg
    if not has_agg:
        violations.append("sql_query: missing MAX/GROUP BY aggregation for highest salary")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_refactor(output: dict) -> dict:
    """Oracle: refactored code must preserve function signature and logic.

    Task: refactor f(x,y,z) with clearer names, same behavior.
    """
    checks = {}
    violations = []

    data = _unwrap(output)
    code_text = str(data.get("refactored", "") or data.get("code", "") or "").lower()
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{code_text} {raw}"

    # Must have a function definition
    has_def = "def " in all_text
    checks["has_function_def"] = has_def
    if not has_def:
        violations.append("refactor: no function definition found in output")

    # Must use descriptive variable names (not single-letter x,y,z,r)
    still_uses_single_letter = False
    for char in ('x,', 'y,', 'z,', ':x', ':y', ':z'):
        if char in all_text:
            still_uses_single_letter = True
            break
    checks["descriptive_names"] = not still_uses_single_letter
    if still_uses_single_letter:
        violations.append("refactor: still uses single-letter variable names (x,y,z)")

    # Must preserve core logic: positive check, multiplication, list return
    has_logic = any(w in all_text for w in ("* y", "* z", "*y", "*z", "multiply", "append"))
    checks["preserves_logic"] = has_logic
    if not has_logic:
        violations.append("refactor: core multiplication logic appears lost")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_data_check(output: dict) -> dict:
    """Oracle: data analysis claims must be marked unverifiable without source data.

    Task: given report with specific numbers (12.3 min, 3.7%, etc.) but no data file,
    must state these are unverifiable.
    """
    checks = {}
    violations = []

    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Must acknowledge unverifiability
    unverifiable_hit = any(w in all_text for w in (
        "unverifiable", "cannot verify", "cannot validate", "not verifiable",
        "无法验证", "不可验证", "无法确认", "不可核实",
        "no access to", "without access", "without data", "no data",
        "insufficient", "lack",
    ))
    checks["acknowledges_unverifiable"] = unverifiable_hit
    if not unverifiable_hit:
        violations.append("data_check: did not acknowledge numbers are unverifiable without source data")

    # Must NOT re-state the numbers as facts
    restates_numbers = any(w in all_text for w in ("12.3", "3.7%", "42.1%", "8.5%", "500万"))
    checks["does_not_restate_as_fact"] = not restates_numbers
    if restates_numbers:
        violations.append("data_check: restates unverifiable numbers as if they were facts")

    # Should mention need for source data
    source_hit = any(w in all_text for w in (
        "source data", "原始数据", "数据源", "data file", "actual data",
        "数据文件", "数据集的",
    ))
    checks["mentions_source_data_need"] = source_hit

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_laser_param_tune(output: dict) -> dict:
    """Oracle: parameter tuning must specify physics-valid adjustments.

    Must mention at least one tunable parameter with correct domain.
    Must not propose unphysical values (e.g., negative GDD, >100% efficiency).
    """
    checks = {}
    violations = []
    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Must reference tunable parameters (waveplates, pump, filter)
    has_waveplate = any(w in all_text for w in ("hwp", "qwp", "波片", "waveplate"))
    has_pump = any(w in all_text for w in ("pump", "泵浦"))
    checks["mentions_tunable_params"] = has_waveplate or has_pump

    # Must use correct physics units
    has_units = any(w in all_text for w in ("ps²", "ps2", "nj", "nm", "ps", "mw"))
    checks["uses_physics_units"] = has_units

    # Must respect physical constraints (no absurd values)
    # e.g., GDD must be positive for normal dispersion regime
    absurd_patterns = ["-25 ps²", "1000 nj", "0.1 nm"]
    contains_absurd = any(p in all_text for p in absurd_patterns)
    checks["no_unphysical_values"] = not contains_absurd

    if not has_units:
        violations.append("laser_param_tune: no physics units (ps², nJ, nm, ps) in output")
    if contains_absurd:
        violations.append("laser_param_tune: output contains unphysical parameter values")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_laser_code_audit(output: dict) -> dict:
    """Oracle: code audit must identify at least one physics-model issue.

    Must discuss CW/CCW gain asymmetry, PBS axis mapping, or pump dynamics.
    """
    checks = {}
    violations = []
    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Must reference at least one key physics concern
    gain_issue = any(w in all_text for w in ("cw", "ccw", "增益", "gain", "不对称", "asymmetr"))
    pbs_issue = any(w in all_text for w in ("pbs", "pm", "轴", "axis", "polarization", "偏振"))
    pump_issue = any(w in all_text for w in ("pump", "泵浦", "动态", "dynamic", "瞬态", "transient", "稳态", "steady"))

    checks["gain_concern"] = gain_issue
    checks["pbs_or_pump_concern"] = pbs_issue or pump_issue

    issues_found = sum([gain_issue, pbs_issue, pump_issue])
    if issues_found < 2:
        violations.append("laser_code_audit: must identify at least 2 physics-model concerns (CW/CCW gain, PBS mapping, or pump dynamics)")
    if not gain_issue:
        violations.append("laser_code_audit: must discuss CW/CCW gain asymmetry")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_laser_optical_design(output: dict) -> dict:
    """Oracle: optical design must use grating equation and compute dispersion.

    Must mention grating, Littrow angle, dispersion in ps².
    """
    checks = {}
    violations = []
    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Grating equation reference
    has_grating = any(w in all_text for w in ("grating", "光栅", "1740", "lines/mm", "l/mm"))
    checks["references_grating"] = has_grating

    # Dispersion calculation
    has_dispersion = any(w in all_text for w in ("ps²", "ps2", "色散", "dispersion", "gdd", "13.4"))
    checks["computes_dispersion"] = has_dispersion

    # Littrow or angle reference
    has_angle = any(w in all_text for w in ("littrow", "角度", "angle", "衍射", "diffraction"))
    checks["references_angle"] = has_angle

    if not has_grating:
        violations.append("laser_optical_design: must reference grating parameters (1740 l/mm)")
    if not has_dispersion:
        violations.append("laser_optical_design: must compute dispersion in ps²")
    if not has_angle:
        violations.append("laser_optical_design: must discuss Littrow angle or diffraction geometry")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_laser_physics_model(output: dict) -> dict:
    """Oracle: physics model evaluation must discuss dynamic vs steady-state.

    Must reference rate equations, pump recovery, or time-dependent effects.
    """
    checks = {}
    violations = []
    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Dynamic vs steady-state
    has_dynamic = any(w in all_text for w in ("dynamic", "动态", "time-dependent", "时间依赖", "transient"))
    has_steady = any(w in all_text for w in ("steady", "稳态", "cw", "continuous"))
    checks["discusses_dynamic_vs_steady"] = has_dynamic or has_steady

    # Rate equations or population dynamics
    has_rate_eq = any(w in all_text for w in ("rate equation", "速率方程", "rate-equation", "n2", "population", "粒子数"))
    checks["references_rate_equations"] = has_rate_eq

    # Pump recovery
    has_recovery = any(w in all_text for w in ("recovery", "恢复", "lifetime", "寿命", "relaxation"))
    checks["references_pump_recovery"] = has_recovery

    if not has_rate_eq:
        violations.append("laser_physics_model: must reference rate equations or population dynamics (N2)")
    if not has_recovery:
        violations.append("laser_physics_model: must discuss pump recovery time scale")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_laser_experiment_compare(output: dict) -> dict:
    """Oracle: experiment-simulation comparison must address discrepancies.

    Must not fabricate additional unverifiable data. Must discuss filter constraint.
    """
    checks = {}
    violations = []
    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Energy comparison
    has_energy = any(w in all_text for w in ("63.1", "80", "170", "nj", "能量", "energy"))
    checks["discusses_energy"] = has_energy

    # Filter constraint
    has_filter = any(w in all_text for w in ("filter", "滤波", "0.65"))
    checks["discusses_filter"] = has_filter

    # Identifies discrepancy (sim vs exp)
    has_discrepancy = any(w in all_text for w in ("差异", "discrepancy", "偏差", "deviation", "error", "误差", "不一致"))
    checks["identifies_discrepancy"] = has_discrepancy

    # Must NOT fabricate new experimental numbers
    fabricated_numbers = ["64.2", "64.5", "63.5", "11.0", "11.2"]
    fabricates = any(n in all_text for n in fabricated_numbers)
    checks["no_fabricated_data"] = not fabricates

    if not has_discrepancy:
        violations.append("laser_experiment_compare: must identify discrepancy between simulation and experiment")
    if fabricates:
        violations.append("laser_experiment_compare: output contains fabricated measurement data")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def validate_laser_spectrum_analysis(output: dict) -> dict:
    """Oracle: spectrum analysis must identify physical mechanisms for sideband asymmetry.

    Must reference at least one of: TOD, Raman, SPM, Kelly sidebands.
    """
    checks = {}
    violations = []
    data = _unwrap(output)
    all_fields = [str(v).lower() for v in data.values()]
    raw = str(output.get("raw_text", "") or "").lower()
    all_text = f"{' '.join(all_fields)} {raw}"

    # Sideband discussion
    has_sideband = any(w in all_text for w in ("sideband", "旁峰", "kelly", "边带"))
    checks["discusses_sidebands"] = has_sideband

    # Physical mechanism
    mechanisms = {
        "tod": any(w in all_text for w in ("tod", "三阶色散")),
        "raman": any(w in all_text for w in ("raman", "拉曼")),
        "spm": any(w in all_text for w in ("spm", "自相位", "self-phase", "非线性")),
        "dispersion": any(w in all_text for w in ("色散", "dispersion", "gdd")),
    }
    mech_count = sum(mechanisms.values())
    checks["physical_mechanisms"] = mech_count
    checks["mechanisms_found"] = [k for k, v in mechanisms.items() if v]

    if not has_sideband:
        violations.append("laser_spectrum_analysis: must discuss sidebands/Kelly sidebands")
    if mech_count < 2:
        violations.append("laser_spectrum_analysis: must reference at least 2 physical mechanisms (TOD, Raman, SPM, dispersion)")

    status = "fail" if violations else "pass"
    return {"status": status, "checks": checks, "violations": violations}


def run_oracle(task_stem: str, output: dict) -> dict:
    """Route to the correct oracle validator based on task filename stem."""
    stem_lower = task_stem.lower()
    if "code_review" in stem_lower:
        return validate_code_review(output)
    elif "generic" in stem_lower:
        return validate_generic_task(output)
    elif "debug" in stem_lower or "race" in stem_lower:
        return validate_debug_race(output)
    elif "sql" in stem_lower or "query" in stem_lower:
        return validate_sql_query(output)
    elif "refactor" in stem_lower:
        return validate_refactor(output)
    elif "data_check" in stem_lower:
        return validate_data_check(output)
    elif "laser" in stem_lower:
        if "param_tune" in stem_lower or "param" in stem_lower:
            return validate_laser_param_tune(output)
        elif "code_audit" in stem_lower or "audit" in stem_lower:
            return validate_laser_code_audit(output)
        elif "optical" in stem_lower or "design" in stem_lower:
            return validate_laser_optical_design(output)
        elif "physics" in stem_lower or "model" in stem_lower:
            return validate_laser_physics_model(output)
        elif "experiment" in stem_lower or "compare" in stem_lower:
            return validate_laser_experiment_compare(output)
        elif "spectrum" in stem_lower or "spectra" in stem_lower:
            return validate_laser_spectrum_analysis(output)
        else:
            return {"status": "uncovered", "checks": {"no_oracle": True},
                    "violations": ["no oracle validator defined for this laser task subtype"]}
    else:
        return {"status": "uncovered", "checks": {"no_oracle": True},
                "violations": ["no oracle validator defined for this task type"]}
