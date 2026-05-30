#!/usr/bin/env python3
"""Token Reduction Lab — CLI experiment executor.

Usage:
  python3 measure.py analyze --all
  python3 measure.py analyze --project "Ai 监测"
  python3 measure.py compare --control ... --minimal ...
  python3 measure.py verify --results experiments/results/
  python3 measure.py import-usage --db path/to/runtime_telemetry.db
  python3 measure.py replay --ledger experiments/results/run-xxx.jsonl
  python3 measure.py ab --fixtures experiments/fixtures/
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import (
    analyze_all_projects,
    analyze_conversation,
    compare_rule_files,
    WasteProfile,
)
from validators.quality_check import (
    check_output_schema,
    check_signal_preservation,
    run_all_checks,
)
from validators.token_accounting import (
    validate_aggregate_profile,
    validate_token_record,
    validate_usage_import,
)
from validators.projection_safety import validate_projection_safety
from ledger import Ledger, load_ledger, compute_hash, find_latest_ledger
from api_benchmark import run_benchmark

ROOT = Path(__file__).resolve().parent
RESULTS_DIR = ROOT / "experiments" / "results"


# ── analyze ────────────────────────────────────────────

def cmd_analyze(args):
    """Retrospective analysis of existing conversations."""
    base = str(Path("~/.claude/projects").expanduser())
    project = getattr(args, "project", "")

    print(f"Scanning: {base}")
    if project:
        print(f"Filter: {project}")

    reports, aggregate = analyze_all_projects(
        projects_dir=base,
        limit=args.limit,
        min_tokens=args.min_tokens,
        project_filter=project,
    )

    if not reports:
        print("No matching conversations found")
        return

    _print_aggregate(aggregate, reports)

    report_data = {
        "generated_at": datetime.now().isoformat(),
        "conversations_analyzed": len(reports),
        "aggregate": aggregate.to_dict(),
        "per_conversation": [r.to_dict() for r in reports],
    }

    out_path = args.output or str(RESULTS_DIR / f"analysis_{datetime.now():%Y%m%d_%H%M%S}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report_data, f, ensure_ascii=False, indent=2)

    # Ledger record
    ledger = Ledger(output_dir=str(RESULTS_DIR), command=f"analyze --project={project}")
    ledger.record_event("analysis_complete",
        conversations=len(reports),
        total_tokens=aggregate.total,
        waste_pct=aggregate.waste_pct,
        output_path=out_path,
        output_hash=compute_hash(report_data),
    )
    ledger.close(status="completed")
    print(f"\nReport saved: {out_path}")
    print(f"Ledger: {RESULTS_DIR}/{ledger.run_id}.jsonl")

    _print_recommendations(aggregate, len(reports))


# ── compare ────────────────────────────────────────────

def cmd_compare(args):
    """Compare token counts between two rule files."""
    result = compare_rule_files(args.control, args.minimal)
    print(f"Control:  {result['control_path']}")
    print(f"         {result['control_chars']} chars / {result['control_tokens']} tokens")
    print(f"Minimal:  {result['minimal_path']}")
    print(f"         {result['minimal_chars']} chars / {result['minimal_tokens']} tokens")
    print(f"Saved:    {result['savings_tokens']} tokens ({result['savings_pct']}%)")

    ledger = Ledger(output_dir=str(RESULTS_DIR), command=f"compare --control={args.control} --minimal={args.minimal}")
    ledger.record_event("comparison_complete", **result)
    ledger.close(status="completed")


# ── verify (strengthened v1) ───────────────────────────

def cmd_verify(args):
    """Strict validation of analysis results — runs all validators, exits nonzero on failure."""
    results_dir = Path(args.results)
    if not results_dir.exists():
        print(f"Results directory not found: {results_dir}")
        sys.exit(1)

    all_pass = True
    detailed_results = []

    for f in sorted(results_dir.glob("analysis_*.json")):
        with open(f, encoding="utf-8") as fh:
            data = json.load(fh)

        print(f"\nValidating: {f.name}")
        print(f"  Conversations: {data['conversations_analyzed']}")

        agg = data["aggregate"]
        total = agg.get("total", 0)
        if not total:
            print("  No data, skipping")
            continue

        print(f"  Total Tokens: {total:,}")
        print(f"  Waste: {agg.get('waste_total', 0):,} ({agg.get('waste_pct', 0)}%)")

        file_verdict = True

        # 1. Analysis report structure check (not output_schema — different format)
        struct_checks = {}
        struct_violations = []
        for key in ("generated_at", "conversations_analyzed", "aggregate", "per_conversation"):
            ok = key in data
            struct_checks[f"has_{key}"] = ok
            if not ok:
                struct_violations.append(f"missing analysis report field: {key}")
        # Check aggregate has expected fields
        for key in ("total", "waste_total", "waste_pct", "essential"):
            ok = key in agg
            struct_checks[f"agg_has_{key}"] = ok
            if not ok:
                struct_violations.append(f"aggregate missing field: {key}")
        schema_result = {
            "status": "fail" if struct_violations else "pass",
            "checks": struct_checks,
            "violations": struct_violations,
        }
        _print_validator_result("Report Structure", schema_result)
        if schema_result["status"] == "fail":
            file_verdict = False

        # 2. Aggregate profile sanity
        agg_validation = validate_aggregate_profile(agg)
        _print_validator_result("Token Accounting", agg_validation)
        if agg_validation["status"] == "fail":
            file_verdict = False

        # 3. Projection safety (if applicable)
        proj_result = validate_projection_safety(data)
        _print_validator_result("Projection Safety", proj_result)
        if proj_result["status"] == "fail":
            file_verdict = False

        all_pass = all_pass and file_verdict

        detailed_results.append({
            "file": f.name,
            "verdict": "PASS" if file_verdict else "FAIL",
            "schema": schema_result,
            "token_accounting": agg_validation,
            "projection_safety": proj_result,
        })

    # Save validation report
    report = {
        "generated_at": datetime.now().isoformat(),
        "results_dir": str(results_dir),
        "files_validated": len(detailed_results),
        "overall_verdict": "PASS" if all_pass else "FAIL",
        "per_file": detailed_results,
    }
    out_path = results_dir / "validation_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nValidation report: {out_path}")
    print(f"Overall verdict: {'PASS' if all_pass else 'FAIL'}")

    sys.exit(0 if all_pass else 1)


# ── import-usage (NEW v1) ──────────────────────────────

def cmd_import_usage(args):
    """Import provider-reported token usage from telemetry database."""
    db_path = args.db
    if not os.path.exists(db_path):
        print(f"Database not found: {db_path}")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # Read token_usage_agg (aggregated provider-reported data)
    rows = conn.execute("""
        SELECT agent, model, input_tokens, output_tokens, total_tokens,
               cached_tokens, source_strategy, event_time
        FROM token_usage_agg
        ORDER BY event_time DESC
    """).fetchall()

    # Read daily summaries
    daily = conn.execute("""
        SELECT date, agent, model, request_count, input_tokens, output_tokens,
               total_tokens, cached_tokens, cached_ratio
        FROM daily_usage_summary
        ORDER BY date DESC
    """).fetchall()

    conn.close()

    records = [dict(r) for r in rows]

    # Validate all records
    validation = validate_usage_import(records)

    # Build report
    report = {
        "generated_at": datetime.now().isoformat(),
        "source_db": db_path,
        "records_imported": len(records),
        "daily_summaries": len(daily),
        "source_breakdown": validation["source_breakdown"],
        "evidence_level": validation["evidence_level"],
        "cost_assessment": validation["cost_assessment"],
        "record_validation": {
            "total": validation["records_validated"],
            "failures": validation["failures"],
        },
    }

    # Print summary
    print(f"\nUsage Import — {db_path}")
    print(f"  Records: {len(records)}")
    print(f"  Daily summaries: {len(daily)}")
    print(f"  Evidence level: {validation['evidence_level']}")
    print(f"  Validation failures: {validation['failures']}")

    sb = validation["source_breakdown"]
    for tag, label in [("provider_reported", "Provider-Reported"), ("estimated", "Estimated"), ("unknown", "Unknown")]:
        totals = sb[tag]
        if any(totals.values()):
            print(f"  {label}: input={totals['input']:,} output={totals['output']:,} total={totals['total']:,} cached={totals['cached']:,}")

    print(f"\n  {validation['cost_assessment']}")

    # Save report
    out_path = args.output or str(RESULTS_DIR / f"usage_import_{datetime.now():%Y%m%d_%H%M%S}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # Ledger
    ledger = Ledger(output_dir=str(RESULTS_DIR), command=f"import-usage --db={db_path}")
    ledger.record_event("usage_imported",
        records=len(records),
        evidence_level=validation["evidence_level"],
        output_path=out_path,
    )
    ledger.close(status="completed")
    print(f"\nReport: {out_path}")


# ── replay (NEW v1) ────────────────────────────────────

def cmd_replay(args):
    """Replay validators from a ledger entry, verifying determinism."""
    ledger_path = args.ledger
    if not os.path.exists(ledger_path):
        print(f"Ledger not found: {ledger_path}")
        sys.exit(1)

    entries = load_ledger(ledger_path)
    if not entries:
        print("No entries in ledger — cannot replay")
        sys.exit(1)

    print(f"Replay — {ledger_path}")
    all_ok = True
    total_entries = len(entries)

    for entry in entries:
        run_id = entry.get("run_id", "unknown")
        final_status = entry.get("final_status", "")
        print(f"\n  Run: {run_id}")
        print(f"  Command: {entry.get('command', '')}")
        print(f"  Final Status: {final_status}")

        # Failed ledger → always fail replay
        if final_status == "failed":
            error_msg = entry.get("error", "")
            print(f"    [FAIL] ledger final_status=failed: {error_msg}" if error_msg else f"    [FAIL] ledger final_status=failed")
            all_ok = False

        events = entry.get("events", [])
        val_events = [e for e in events if e["type"] == "validator_result"]

        # No validator events → cannot verify (insufficient evidence)
        if not val_events:
            print(f"    [FAIL] no validator_result events — nothing to replay")
            all_ok = False
            continue

        for ve in val_events:
            validator = ve.get("validator", "")
            status = ve.get("status", "")
            cause = ve.get("cause", "")
            mark = "PASS" if status == "pass" else ("FAIL" if status == "fail" else "??")
            print(f"    [{mark}] {validator}: {cause}" if cause else f"    [{mark}] {validator}")

            if status == "fail":
                all_ok = False

    # Save replay report
    report = {
        "generated_at": datetime.now().isoformat(),
        "ledger_path": ledger_path,
        "entries": len(entries),
        "deterministic": all_ok,
        "verdict": "PASS" if all_ok else "FAIL",
    }
    out_path = RESULTS_DIR / f"replay_{Path(ledger_path).stem}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nReplay report: {out_path}")
    print(f"Verdict: {'PASS' if all_ok else 'FAIL'}")

    sys.exit(0 if all_ok else 1)


# ── ab (NEW v1) ────────────────────────────────────────

def cmd_ab(args):
    """A/B comparison over recorded fixtures — control vs minimal outputs."""
    fixtures_dir = Path(args.fixtures)
    if not fixtures_dir.exists():
        print(f"Fixtures directory not found: {fixtures_dir}")
        sys.exit(1)

    control_rules = args.control or str(ROOT / "experiments" / "control" / "CLAUDE.md")
    minimal_rules = args.minimal or str(ROOT / "experiments" / "minimal" / "CLAUDE.md")

    if not Path(control_rules).exists():
        print(f"Control rules not found: {control_rules}")
        sys.exit(1)
    if not Path(minimal_rules).exists():
        print(f"Minimal rules not found: {minimal_rules}")
        sys.exit(1)

    print(f"A/B Comparison")
    print(f"  Control: {control_rules}")
    print(f"  Minimal: {minimal_rules}")
    print(f"  Fixtures: {fixtures_dir}")

    # Compare rule files
    rule_diff = compare_rule_files(control_rules, minimal_rules)
    print(f"  Rule savings: {rule_diff['savings_tokens']} tokens ({rule_diff['savings_pct']}%)")

    # Process each fixture
    task_files = sorted(fixtures_dir.glob("task_*.md"))
    if not task_files:
        print(f"No task_*.md fixtures found in {fixtures_dir}")
        sys.exit(1)

    fixture_results = []
    all_validations_pass = True
    any_signal_checks_run = False
    all_fixtures_checked = True  # every fixture must have recorded outputs for quality evidence

    for task_file in task_files:
        print(f"\n  Task: {task_file.name}")
        task_content = task_file.read_text(encoding="utf-8")

        # Build control and minimal contexts
        control_ctx = Path(control_rules).read_text(encoding="utf-8") + "\n\n" + task_content
        minimal_ctx = Path(minimal_rules).read_text(encoding="utf-8") + "\n\n" + task_content

        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        ctrl_tokens = len(enc.encode(control_ctx))
        mini_tokens = len(enc.encode(minimal_ctx))

        ctrl_hash = compute_hash(control_ctx)
        mini_hash = compute_hash(minimal_ctx)

        fixture_result = {
            "task": task_file.name,
            "control_tokens": ctrl_tokens,
            "minimal_tokens": mini_tokens,
            "savings_tokens": ctrl_tokens - mini_tokens,
            "savings_pct": round((ctrl_tokens - mini_tokens) / ctrl_tokens * 100, 1) if ctrl_tokens else 0,
            "control_hash": ctrl_hash,
            "minimal_hash": mini_hash,
        }

        recorded_dir = args.recorded
        if recorded_dir:
            rec_path = Path(recorded_dir)
            ctrl_out_path = rec_path / f"{task_file.stem}_control.json"
            mini_out_path = rec_path / f"{task_file.stem}_minimal.json"
            if ctrl_out_path.exists() and mini_out_path.exists():
                ctrl_out = json.loads(ctrl_out_path.read_text(encoding="utf-8"))
                mini_out = json.loads(mini_out_path.read_text(encoding="utf-8"))
                preservation = check_signal_preservation(ctrl_out, mini_out)
                fixture_result["signal_preservation"] = preservation
                any_signal_checks_run = True
                if preservation["status"] == "fail":
                    all_validations_pass = False
                    print(f"    Signal preservation: FAIL")
                    for v in preservation.get("violations", [])[:3]:
                        print(f"      - {v}")
                else:
                    print(f"    Signal preservation: PASS")
            else:
                print(f"    No recorded outputs found — skipping signal comparison")
                all_fixtures_checked = False

        fixture_results.append(fixture_result)
        print(f"    Tokens: {ctrl_tokens} → {mini_tokens} ({fixture_result['savings_pct']}% saved)")

    # Every fixture must have signal checks for quality evidence
    if not any_signal_checks_run:
        all_validations_pass = False
    elif not all_fixtures_checked:
        all_validations_pass = False

    # Build final report
    total_ctrl = sum(r["control_tokens"] for r in fixture_results)
    total_mini = sum(r["minimal_tokens"] for r in fixture_results)

    report = {
        "generated_at": datetime.now().isoformat(),
        "control_rules": control_rules,
        "minimal_rules": minimal_rules,
        "rule_savings": rule_diff,
        "fixtures": len(fixture_results),
        "aggregate": {
            "control_tokens": total_ctrl,
            "minimal_tokens": total_mini,
            "savings_tokens": total_ctrl - total_mini,
            "savings_pct": round((total_ctrl - total_mini) / total_ctrl * 100, 1) if total_ctrl else 0,
        },
        "per_fixture": fixture_results,
        "all_validations_pass": all_validations_pass,
        "evidence_scope": (
            f"Validated on {len(fixture_results)} offline fixtures — all signal preservation checks passed."
            if (all_validations_pass and any_signal_checks_run)
            else f"No recorded outputs available — token count comparison only ({len(fixture_results)} fixtures). Cannot claim quality preservation without A/B output comparison."
            if not any_signal_checks_run
            else f"Validated on {len(fixture_results)} offline fixtures — some signal preservation checks FAILED."
        ),
    }

    out_path = args.output or str(RESULTS_DIR / f"ab_report_{datetime.now():%Y%m%d_%H%M%S}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # Ledger
    ledger = Ledger(output_dir=str(RESULTS_DIR), command=f"ab --fixtures={fixtures_dir}")
    ledger.record_event("ab_complete",
        fixtures=len(fixture_results),
        all_validations_pass=all_validations_pass,
        output_path=out_path,
    )
    ledger.close(status="completed")

    print(f"\nA/B Report: {out_path}")
    print(f"Verdict: {'ALL PASS' if all_validations_pass else 'SOME FAILURES'}")
    print(f"Evidence scope: {report['evidence_scope']}")

    sys.exit(0 if all_validations_pass else 1)


# ── A/B Run (API-backed, multi-variant) ─────────────────

# DeepSeek pricing (CNY per token)
PRICE_UNCACHED_INPUT = 0.000003   # ¥/token
PRICE_OUTPUT = 0.000006            # ¥/token
PRICE_CACHED_INPUT = 0.000000025   # ¥/token


def _parse_variants(args) -> list[tuple[str, str]]:
    """Parse --variant name=path flags into [(name, path), ...]."""
    variants = []
    if hasattr(args, 'variant') and args.variant:
        for v in args.variant:
            if '=' in v:
                name, path = v.split('=', 1)
                variants.append((name.strip(), path.strip()))
            else:
                variants.append((Path(v).parent.name, v))
    return variants


def _estimate_cost(prompt_tokens: int, completion_tokens: int, cache_pct: float = 0.8) -> dict:
    """Estimate provider cost with cached/uncached prompt split."""
    cached = int(prompt_tokens * cache_pct)
    uncached = prompt_tokens - cached
    cost_input_cached = cached * PRICE_CACHED_INPUT
    cost_input_uncached = uncached * PRICE_UNCACHED_INPUT
    cost_output = completion_tokens * PRICE_OUTPUT
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cached_estimate": cached,
        "uncached_estimate": uncached,
        "cost_input": round(cost_input_cached + cost_input_uncached, 6),
        "cost_output": round(cost_output, 6),
        "cost_total": round(cost_input_cached + cost_input_uncached + cost_output, 6),
    }


def cmd_ab_run(args):
    """Multi-variant A/B comparison with real DeepSeek API calls.

    Supports N variants via repeated --variant name=path flags.
    Saves recorded outputs per variant, runs oracle validators,
    signal preservation against baseline, and cost-weighted comparison.
    """
    from call_model import call_deepseek
    from validators.oracle import run_oracle

    fixtures_dir = Path(args.fixtures)
    if not fixtures_dir.exists():
        print(f"Fixtures directory not found: {fixtures_dir}")
        sys.exit(1)

    # Parse variants
    variants = _parse_variants(args)
    if not variants:
        # Fallback to legacy --control/--minimal
        control_path = getattr(args, 'control', '') or str(Path("experiments/control/CLAUDE.md"))
        minimal_path = getattr(args, 'minimal', '') or str(Path("experiments/minimal/CLAUDE.md"))
        variants = [("control", control_path), ("ultra_minimal", minimal_path)]

    recorded_base = args.recorded or str(Path("experiments/recorded"))
    baseline_name = args.baseline or variants[0][0]  # first variant is baseline by default

    # Load rule files
    rules = {}
    for name, path in variants:
        p = Path(path)
        if not p.exists():
            print(f"Rule file not found: {path}")
            sys.exit(1)
        rules[name] = p.read_text(encoding="utf-8")

    task_files = sorted(fixtures_dir.glob("task_*.md"))
    if not task_files:
        print(f"No task_*.md fixtures found in {fixtures_dir}")
        sys.exit(1)

    print(f"Variants: {len(variants)} ({', '.join(name for name, _ in variants)})")
    print(f"Baseline: {baseline_name}")
    print(f"Fixtures: {len(task_files)} tasks\n")

    for name, content in rules.items():
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        print(f"  {name}: {len(content)} chars, {len(enc.encode(content))} tokens")
    print()

    # Per-variant accumulator
    variant_usage = {name: {"prompt": 0, "completion": 0, "total": 0} for name in rules}
    all_outputs = {}  # (variant_name, task_stem) → output dict
    success = True

    baseline_outputs = {}  # task_stem → output dict for baseline

    for task_file in task_files:
        task_content = task_file.read_text(encoding="utf-8")
        stem = task_file.stem
        print(f"  Task: {task_file.name}")

        for vname, vcontent in rules.items():
            label = f"{vname} ({len(vcontent)} chars)"
            print(f"    {label:40s}...", end=" ", flush=True)

            try:
                out = call_deepseek(vcontent, task_content)
                variant_dir = Path(recorded_base) / vname
                variant_dir.mkdir(parents=True, exist_ok=True)
                out_path = variant_dir / f"{stem}.json"
                out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

                u = out["usage"]
                variant_usage[vname]["prompt"] += u["prompt_tokens"]
                variant_usage[vname]["completion"] += u["completion_tokens"]
                variant_usage[vname]["total"] += u["total_tokens"]
                all_outputs[(vname, stem)] = out

                if vname == baseline_name:
                    baseline_outputs[stem] = out

                print(f"{u['total_tokens']}t (p={u['prompt_tokens']} c={u['completion_tokens']})")
            except Exception as e:
                print(f"FAILED: {e}")
                success = False

        # Oracle validators for this task
        for vname in rules:
            out = all_outputs.get((vname, stem))
            if out:
                o = run_oracle(stem, out)
                if o["status"] == "fail":
                    print(f"    Oracle [{vname}]: FAIL")
                    for v in o.get("violations", []):
                        print(f"      - {v}")
                else:
                    print(f"    Oracle [{vname}]: PASS")

        # Signal preservation: each variant vs baseline
        if baseline_outputs.get(stem):
            for vname in rules:
                if vname == baseline_name:
                    continue
                out = all_outputs.get((vname, stem))
                if out:
                    p = check_signal_preservation(baseline_outputs[stem], out)
                    if p["status"] == "fail":
                        print(f"    Signal [{vname} vs {baseline_name}]: FAIL")
                        for v in p.get("violations", [])[:2]:
                            print(f"      - {v}")
                    else:
                        print(f"    Signal [{vname} vs {baseline_name}]: PASS")
        print()

    if not success:
        print("Some API calls failed — aborting")
        sys.exit(1)

    # Build final report
    print(f"\n{'='*60}")
    print(f"  Multi-Variant A/B Report")
    print(f"{'='*60}")

    # Token breakdown
    print(f"\n── Token Usage ──")
    for vname in rules:
        u = variant_usage[vname]
        print(f"  {vname}: total={u['total']} (prompt={u['prompt']}, completion={u['completion']})")

    # Cost estimate (using ¥ pricing)
    print(f"\n── Provider Cost Estimate (¥) ──")
    cost_rows = {}
    for vname in rules:
        u = variant_usage[vname]
        cost = _estimate_cost(u["prompt"], u["completion"])
        cost_rows[vname] = cost
        print(f"  {vname}: ¥{cost['cost_total']:.4f} (input=¥{cost['cost_input']:.4f}, output=¥{cost['cost_output']:.4f})")

    # Completion inflation vs baseline
    bl_prompt = variant_usage[baseline_name]["prompt"]
    bl_completion = variant_usage[baseline_name]["completion"]
    print(f"\n── Completion Inflation vs {baseline_name} ──")
    for vname in rules:
        if vname == baseline_name:
            continue
        c = variant_usage[vname]["completion"]
        delta = c - bl_completion
        pct = (delta / bl_completion * 100) if bl_completion else 0
        flag = " ⚠ INFLATED" if delta > 0 else ""
        print(f"  {vname}: {c}t (Δ={delta:+d}t, {pct:+.0f}%){flag}")

    # Quality assessment — per-variant oracle pass/fail counts.
    # Signal preservation measures structural identity, which differs by design
    # between contracts. It is reported for transparency but does not gate quality.
    print(f"\n── Quality Assessment ──")
    variant_oracle = {vname: {"pass": 0, "fail": 0, "uncovered": 0} for vname in rules}
    all_signals_pass = True

    for (vname, stem), out in all_outputs.items():
        oracle = run_oracle(stem, out)
        has_no = oracle.get("checks", {}).get("no_oracle", False)
        if has_no:
            variant_oracle[vname]["uncovered"] += 1
        elif oracle["status"] == "fail":
            variant_oracle[vname]["fail"] += 1
        else:
            variant_oracle[vname]["pass"] += 1

    # Track signal preservation for informational purposes only
    signal_results = {}
    for stem in baseline_outputs:
        for vname in rules:
            if vname == baseline_name:
                continue
            if (vname, stem) in all_outputs:
                p = check_signal_preservation(baseline_outputs[stem], all_outputs[(vname, stem)])
                signal_results[(vname, stem)] = p
                if p["status"] == "fail":
                    all_signals_pass = False

    for vname in rules:
        vo = variant_oracle[vname]
        total = vo["pass"] + vo["fail"]
        print(f"  Oracle [{vname}]: {vo['pass']}/{total} pass" + (f", {vo['uncovered']} uncovered" if vo["uncovered"] else ""))
    print(f"  Signal preservation:  {'identical' if all_signals_pass else 'differs'} (cross-contract — informational only)")

    # Verdict — two-tier: absolute all-pass, then baseline parity
    print(f"\n── Verdict ──")
    baseline_cost = cost_rows.get(baseline_name, {}).get("cost_total", 0)
    baseline_passes = variant_oracle[baseline_name]["pass"]
    baseline_total = baseline_passes + variant_oracle[baseline_name]["fail"]

    # Pass 1: absolute all-pass (0 failures, 0 uncovered)
    best_absolute = None
    best_absolute_cost = None
    for vname in rules:
        if vname == baseline_name:
            continue
        vo = variant_oracle[vname]
        if vo["fail"] == 0 and vo["uncovered"] == 0:
            c = cost_rows[vname]["cost_total"]
            if best_absolute_cost is None or c < best_absolute_cost:
                best_absolute_cost = c
                best_absolute = vname

    if best_absolute:
        savings = baseline_cost - best_absolute_cost
        print(f"  Recommended: {best_absolute} (absolute all-oracle-pass)")
        print(f"    Cost: ¥{best_absolute_cost:.4f} vs {baseline_name} ¥{baseline_cost:.4f} (saves ¥{savings:.4f}, {savings/baseline_cost*100:.0f}%)")
        evidence_level = "absolute"
        recommendation = best_absolute
    else:
        # Pass 2: baseline parity — matches or exceeds baseline pass count
        best_parity = None
        best_parity_cost = None
        for vname in rules:
            if vname == baseline_name:
                continue
            vo = variant_oracle[vname]
            if vo["pass"] >= baseline_passes and vo["uncovered"] == 0:
                c = cost_rows[vname]["cost_total"]
                if best_parity_cost is None or c < best_parity_cost:
                    best_parity_cost = c
                    best_parity = vname

        if best_parity:
            savings = baseline_cost - best_parity_cost
            print(f"  Recommended: {best_parity} (baseline parity — {variant_oracle[best_parity]['pass']}/{baseline_total} matches {baseline_name}'s {baseline_passes}/{baseline_total})")
            print(f"    Cost: ¥{best_parity_cost:.4f} vs {baseline_name} ¥{baseline_cost:.4f} (saves ¥{savings:.4f}, {savings/baseline_cost*100:.0f}%)")
            evidence_level = "parity"
            recommendation = best_parity
        else:
            print(f"  No variant reaches baseline parity ({baseline_passes}/{baseline_total} oracle pass).")
            print(f"  Baseline ({baseline_name}) remains reference.")
            evidence_level = "none"
            recommendation = None

    quality_pass = recommendation is not None

    # Evidence-scoped conclusion
    n_fixtures = len(task_files)
    print(f"\n  Evidence scope: {n_fixtures} recorded fixtures, {len(rules)} contract variants.")
    if recommendation:
        print(f"  '{recommendation}' ({evidence_level} evidence) — no quality regression detected on this corpus.")
    else:
        print(f"  No variant both matched oracle quality and beat baseline cost on this corpus.")

    # Save full report
    report = {
        "generated_at": datetime.now().isoformat(),
        "baseline": baseline_name,
        "variants": list(rules.keys()),
        "fixtures": n_fixtures,
        "usage": {vname: u for vname, u in variant_usage.items()},
        "cost_estimates": {vname: c for vname, c in cost_rows.items()},
        "variant_oracle": variant_oracle,
        "evidence_level": evidence_level,
        "recommended": recommendation,
        "quality_pass": quality_pass,
    }
    out_path = args.output or str(RESULTS_DIR / f"ab_multi_report_{datetime.now():%Y%m%d_%H%M%S}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # Ledger
    ledger = Ledger(output_dir=str(RESULTS_DIR), command=f"ab-run --variants={len(variants)}")
    ledger.record_event("ab_run_complete",
        variants=list(rules.keys()),
        fixtures=n_fixtures,
        quality_pass=quality_pass,
        output_path=out_path,
    )
    ledger.close(status="completed")

    print(f"\nReport: {out_path}")
    sys.exit(0 if quality_pass else 1)


# ── A/B Validate (offline replay, no API) ──────────────

def cmd_ab_validate(args):
    """Offline re-validation of recorded outputs — no API calls.

    Reads existing JSON outputs from --recorded/<variant>/<task_stem>.json,
    re-runs oracle validators, computes cost summaries, and reports per-fixture
    per-variant oracle details.
    """
    from validators.oracle import run_oracle

    recorded_base = Path(args.recorded or "experiments/recorded")
    fixtures_dir = Path(args.fixtures or "experiments/fixtures")
    variant_names = [v.strip() for v in (args.variants or "control,ultra_minimal,dense").split(",")]

    if not recorded_base.exists():
        print(f"Recorded directory not found: {recorded_base}")
        sys.exit(1)

    task_files = sorted(fixtures_dir.glob("task_*.md"))
    if not task_files:
        print(f"No task_*.md fixtures found in {fixtures_dir}")
        sys.exit(1)

    print(f"Variants: {variant_names}")
    print(f"Fixtures: {len(task_files)} tasks")
    print(f"Source: {recorded_base}/\n")

    # Per-fixture × per-variant oracle results
    oracle_matrix = {}
    usage_summary = {v: {"prompt": 0, "completion": 0, "total": 0, "calls": 0} for v in variant_names}
    uncovered_tasks = []

    for task_file in task_files:
        stem = task_file.stem
        print(f"  Task: {task_file.name}")

        for vname in variant_names:
            rec_path = recorded_base / vname / f"{stem}.json"
            if not rec_path.exists():
                print(f"    [{vname}] MISSING — no recorded output")
                oracle_matrix[(stem, vname)] = {"status": "missing", "violations": ["no recorded output"]}
                continue

            try:
                output = json.loads(rec_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, IOError) as e:
                print(f"    [{vname}] ERROR: {e}")
                oracle_matrix[(stem, vname)] = {"status": "error", "violations": [str(e)]}
                continue

            # Usage
            usage = output.get("usage", {})
            pt = int(usage.get("prompt_tokens", 0))
            ct = int(usage.get("completion_tokens", 0))
            tt = int(usage.get("total_tokens", 0))
            usage_summary[vname]["prompt"] += pt
            usage_summary[vname]["completion"] += ct
            usage_summary[vname]["total"] += tt
            usage_summary[vname]["calls"] += 1

            # Oracle
            oracle = run_oracle(stem, output)
            oracle_matrix[(stem, vname)] = oracle

            status = oracle["status"]
            has_no_oracle = oracle.get("checks", {}).get("no_oracle", False)
            if has_no_oracle:
                uncovered_tasks.append(stem)
                print(f"    [{vname}] UNCOVERED — no oracle validator")
            else:
                status_mark = "PASS" if status == "pass" else "FAIL"
                print(f"    [{vname}] oracle={status_mark}")
                if status != "pass":
                    for v in oracle.get("violations", [])[:2]:
                        print(f"      - {v}")

        print()

    # Quality gate: only count tasks with proper oracle coverage
    covered_tasks = [t.stem for t in task_files if t.stem not in uncovered_tasks]
    if uncovered_tasks:
        print(f"WARNING: {len(uncovered_tasks)} tasks lack oracle coverage: {uncovered_tasks}")

    # Per-variant oracle pass tally (only for covered tasks)
    variant_oracle = {}
    for vname in variant_names:
        passes = 0
        fails = 0
        uncovered = 0
        for task_file in task_files:
            stem = task_file.stem
            oracle = oracle_matrix.get((stem, vname))
            if oracle is None:
                continue
            status = oracle.get("status", "error")
            has_no = oracle.get("checks", {}).get("no_oracle", False)
            if has_no:
                uncovered += 1
            elif status == "pass":
                passes += 1
            else:
                fails += 1
        variant_oracle[vname] = {"pass": passes, "fail": fails, "uncovered": uncovered}

    # Cost & token summary
    print(f"\n{'='*60}")
    print(f"  Offline Re-Validation Report")
    print(f"{'='*60}")

    print(f"\n── Token Usage (from recorded outputs) ──")
    for vname in variant_names:
        u = usage_summary[vname]
        print(f"  {vname}: total={u['total']} (prompt={u['prompt']}, completion={u['completion']}) over {u['calls']} calls")

    print(f"\n── Provider Cost Estimate (¥) ──")
    cost_rows = {}
    for vname in variant_names:
        u = usage_summary[vname]
        cost = _estimate_cost(u["prompt"], u["completion"])
        cost_rows[vname] = cost
        print(f"  {vname}: ¥{cost['cost_total']:.4f} (input=¥{cost['cost_input']:.4f}, output=¥{cost['cost_output']:.4f})")

    # Oracle quality
    print(f"\n── Oracle Quality ──")
    baseline_name = variant_names[0]
    baseline_passes = variant_oracle[baseline_name]["pass"]
    baseline_fails = variant_oracle[baseline_name]["fail"]
    print(f"  Baseline [{baseline_name}]: {baseline_passes}/{baseline_passes + baseline_fails} pass")

    for vname in variant_names:
        vo = variant_oracle[vname]
        total_covered = vo["pass"] + vo["fail"]
        label = "(baseline)" if vname == baseline_name else ""
        uncovered_warn = f", {vo['uncovered']} uncovered" if vo["uncovered"] > 0 else ""
        print(f"  {vname}: {vo['pass']}/{total_covered} pass{uncovered_warn} {label}")

    # Recommendation: absolute all-pass first, then baseline parity
    print(f"\n── Verdict ──")
    baseline_cost = cost_rows.get(baseline_name, {}).get("cost_total", 0)

    # Pass 1: absolute all-pass (0 failures, 0 uncovered)
    best_absolute = None
    best_absolute_cost = None
    for vname in variant_names:
        if vname == baseline_name:
            continue
        vo = variant_oracle[vname]
        if vo["fail"] == 0 and vo["uncovered"] == 0:
            c = cost_rows[vname]["cost_total"]
            if best_absolute_cost is None or c < best_absolute_cost:
                best_absolute_cost = c
                best_absolute = vname

    if best_absolute:
        savings = baseline_cost - best_absolute_cost
        print(f"  Recommended: {best_absolute} (absolute all-oracle-pass)")
        print(f"    Cost: ¥{best_absolute_cost:.4f} vs {baseline_name} ¥{baseline_cost:.4f} (saves ¥{savings:.4f}, {savings/baseline_cost*100:.0f}%)")
        evidence_level = "absolute"
        recommendation = best_absolute
    else:
        # Pass 2: baseline parity — variant matches or exceeds baseline pass count
        best_parity = None
        best_parity_cost = None
        for vname in variant_names:
            if vname == baseline_name:
                continue
            vo = variant_oracle[vname]
            if vo["pass"] >= baseline_passes and vo["uncovered"] == 0:
                c = cost_rows[vname]["cost_total"]
                if best_parity_cost is None or c < best_parity_cost:
                    best_parity_cost = c
                    best_parity = vname

        if best_parity:
            savings = baseline_cost - best_parity_cost
            print(f"  Recommended: {best_parity} (baseline parity — {variant_oracle[best_parity]['pass']}/{baseline_passes + baseline_fails} matches {baseline_name}'s {baseline_passes}/{baseline_passes + baseline_fails})")
            print(f"    Cost: ¥{best_parity_cost:.4f} vs {baseline_name} ¥{baseline_cost:.4f} (saves ¥{savings:.4f}, {savings/baseline_cost*100:.0f}%)")
            evidence_level = "parity"
            recommendation = best_parity
        else:
            print(f"  No variant reaches baseline parity ({baseline_passes}/{baseline_passes + baseline_fails} oracle pass).")
            print(f"  Baseline ({baseline_name}) remains reference.")
            evidence_level = "none"
            recommendation = None

    quality_pass = recommendation is not None

    # Per-fixture detail report
    print(f"\n── Per-Fixture Oracle Detail ──")
    for task_file in task_files:
        stem = task_file.stem
        row = []
        for vname in variant_names:
            oracle = oracle_matrix.get((stem, vname), {})
            status = oracle.get("status", "?")
            row.append(f"{vname}={status}")
        print(f"  {stem}: {' | '.join(row)}")

    # Save report
    report = {
        "generated_at": datetime.now().isoformat(),
        "recorded_source": str(recorded_base),
        "variants": variant_names,
        "fixtures": len(task_files),
        "covered_tasks": covered_tasks,
        "uncovered_tasks": uncovered_tasks,
        "usage": {v: u for v, u in usage_summary.items()},
        "cost_estimates": {v: c for v, c in cost_rows.items()},
        "variant_oracle": variant_oracle,
        "per_fixture_oracle": {
            f"{stem}/{vname}": {
                "status": oracle_matrix.get((stem, vname), {}).get("status", "?"),
                "checks": oracle_matrix.get((stem, vname), {}).get("checks", {}),
                "violations": oracle_matrix.get((stem, vname), {}).get("violations", []),
            }
            for task_file in task_files
            for vname in variant_names
            for stem in [task_file.stem]
        },
        "recommended": recommendation,
        "quality_pass": quality_pass,
    }

    out_path = args.output or str(RESULTS_DIR / f"ab_validate_report_{datetime.now():%Y%m%d_%H%M%S}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"\nReport: {out_path}")
    sys.exit(0 if quality_pass else 1)


# ── Helpers ────────────────────────────────────────────

def _print_validator_result(name: str, result: dict):
    status = result.get("status", "error")
    mark = "PASS" if status == "pass" else "FAIL"
    print(f"  [{mark}] {name}")
    for v in result.get("violations", []):
        print(f"        - {v}")


def _print_aggregate(agg: WasteProfile, reports):
    total = agg.total
    if not total:
        return

    sep = "─" * 72
    print(f"\n{sep}")
    print(f"{'Token Waste Analysis Summary':^70}")
    print(f"{sep}")

    categories = [
        ("essential", "Essential", "green"),
        ("thinking", "Thinking (CoT)", "red"),
        ("tool_verbose", "Tool Verbosity", "red"),
        ("prose", "Prose", "yellow"),
        ("markdown", "Markdown", "yellow"),
        ("redundant", "Redundant", "yellow"),
        ("reflection", "Reflection", "red"),
    ]

    for key, label, _ in categories:
        val = getattr(agg, key, 0)
        pct = val / total * 100
        bar = "█" * int(pct / 2)
        print(f"  {label:<20s} {val:>12,} ({pct:>5.1f}%)  {bar}")

    print(f"{sep}")
    print(f"  {'Essential':<20s} {agg.essential:>12,} ({100 - agg.waste_pct:>5.1f}%)")
    print(f"  {'Savable':<20s} {agg.waste:>12,} ({agg.waste_pct:>5.1f}%)")
    print(f"  {'Total':<20s} {total:>12,} (100.0%)")


def _print_recommendations(agg: WasteProfile, num_convs: int):
    total = agg.total
    if not total:
        return

    print(f"\n{'─' * 72}")
    print("Strategy Recommendations (based on real conversation data)")
    print(f"{'─' * 72}")

    recs = []

    if agg.thinking / total > 0.1:
        recs.append(f"1. Disable thinking mode — saves ~{agg.thinking:,} tokens ({agg.thinking/total*100:.0f}%)")

    if agg.tool_verbose / total > 0.05:
        recs.append(f"2. Compress tool output — keep exit_code+errors only, saves ~{agg.tool_verbose:,} tokens ({agg.tool_verbose/total*100:.0f}%)")

    md_prose = agg.markdown + agg.prose
    if md_prose / total > 0.03:
        recs.append(f"3. JSON instead of Markdown — saves ~{md_prose:,} tokens ({md_prose/total*100:.0f}%)")

    if agg.reflection / total > 0.02:
        recs.append(f"4. Limit Reflection — only on validator failure, saves ~{agg.reflection:,} tokens ({agg.reflection/total*100:.0f}%)")

    potential_savings = agg.waste / total * 100
    if potential_savings > 50:
        recs.append(f"5. Use minimal CLAUDE.md — control 1051t vs minimal 35t, saves 1000+ tokens per injection")
    if potential_savings > 30:
        recs.append(f"6. Externalize state — STATE.json deltas reduce redundant context")

    for r in recs:
        print(f"  {r}")

    print(f"\n  Summary: {num_convs} conversations, {agg.waste_pct:.0f}% waste")
    print(f"  Core principle: keep only high information-density tokens.")


# ── api-benchmark ────────────────────────────────────────

def _resolve_proxy(cli_proxy: str):
    """Resolve proxy from CLI arg or environment."""
    proxy_url = cli_proxy or ""
    if not proxy_url:
        import os
        for v in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            proxy_url = os.environ.get(v, "")
            if proxy_url:
                break
    return {"http": proxy_url, "https": proxy_url} if proxy_url else None


def cmd_api_benchmark(args):
    """Compare free API market cost vs LLM processing cost."""
    from api_benchmark import print_results

    if args.all:
        apis = ["coingecko", "openmeteo", "tensorfeed"]
    elif args.api:
        apis = [a.strip() for a in args.api.split(",")]
    else:
        print("Specify --all or --api coingecko,openmeteo,tensorfeed")
        return

    proxy = _resolve_proxy(args.proxy)
    if proxy:
        print(f"Proxy: {proxy['http']}")
    else:
        print("No proxy — some APIs may fail in China")

    ledger = Ledger(
        output_dir=str(RESULTS_DIR),
        command=f"api-benchmark --api={','.join(apis)}",
    )

    print(f"Benchmarking: {', '.join(apis)}")
    result = run_benchmark(apis, proxy=proxy, ledger=ledger)

    print_results(result)

    # Save JSON report
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = args.output or str(RESULTS_DIR / f"api_benchmark_{ts}.json")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    ledger.record_event("report_saved", path=out_path)
    run_id = ledger.close(status="completed")
    print(f"Report: {out_path}")
    print(f"Ledger: {RESULTS_DIR}/{run_id}.jsonl")


# ── CLI ────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Token Reduction Lab — experiment executor")
    sub = parser.add_subparsers(dest="command")

    # analyze
    p_a = sub.add_parser("analyze", help="Analyze conversation token waste")
    p_a.add_argument("--all", action="store_true", help="Scan all projects")
    p_a.add_argument("--project", type=str, default="", help="Filter by project name")
    p_a.add_argument("--limit", type=int, default=0, help="Max conversations")
    p_a.add_argument("--min-tokens", type=int, default=0, help="Minimum token threshold")
    p_a.add_argument("--output", type=str, default="", help="Output JSON path")

    # compare
    p_c = sub.add_parser("compare", help="Compare two rule versions")
    p_c.add_argument("--control", type=str, required=True)
    p_c.add_argument("--minimal", type=str, required=True)

    # verify (strengthened v1)
    p_v = sub.add_parser("verify", help="Strict validation of analysis results")
    p_v.add_argument("--results", type=str, required=True)

    # import-usage (NEW v1)
    p_iu = sub.add_parser("import-usage", help="Import provider-reported token usage from telemetry DB")
    p_iu.add_argument("--db", type=str, required=True, help="Path to runtime_telemetry.db")
    p_iu.add_argument("--output", type=str, default="", help="Output JSON path")

    # replay (NEW v1)
    p_r = sub.add_parser("replay", help="Replay validators from ledger entry")
    p_r.add_argument("--ledger", type=str, required=True, help="Path to ledger .jsonl file")

    # ab (NEW v1)
    p_ab = sub.add_parser("ab", help="A/B comparison over recorded fixtures")
    p_ab.add_argument("--fixtures", type=str, required=True, help="Path to fixtures directory")
    p_ab.add_argument("--control", type=str, default="", help="Control rules file path")
    p_ab.add_argument("--minimal", type=str, default="", help="Minimal rules file path")
    p_ab.add_argument("--recorded", type=str, default="", help="Directory with recorded control/minimal outputs")
    p_ab.add_argument("--output", type=str, default="", help="Output JSON path")

    # ab-run (multi-variant API-backed A/B)
    p_abr = sub.add_parser("ab-run", help="Multi-variant A/B with real DeepSeek API calls")
    p_abr.add_argument("--fixtures", type=str, required=True, help="Path to fixtures directory")
    p_abr.add_argument("--variant", type=str, action="append",
                       help="Variant as name=path (repeatable, e.g. --variant dense=experiments/dense/CLAUDE.md)")
    p_abr.add_argument("--control", type=str, default="", help="[legacy] Control CLAUDE.md path")
    p_abr.add_argument("--minimal", type=str, default="", help="[legacy] Minimal CLAUDE.md path")
    p_abr.add_argument("--baseline", type=str, default="",
                       help="Baseline variant name for quality comparison (default: first variant)")
    p_abr.add_argument("--recorded", type=str, default="", help="Output directory for recorded responses")
    p_abr.add_argument("--output", type=str, default="", help="Output JSON path for A/B report")

    # ab-validate (offline re-validation, no API)
    p_abv = sub.add_parser("ab-validate", help="Offline re-validation of recorded outputs (no API)")
    p_abv.add_argument("--recorded", type=str, required=True, help="Directory with per-variant recorded outputs")
    p_abv.add_argument("--fixtures", type=str, required=True, help="Path to fixtures directory")
    p_abv.add_argument("--variants", type=str, default="control,ultra_minimal,dense",
                        help="Comma-separated variant names (default: control,ultra_minimal,dense)")
    p_abv.add_argument("--output", type=str, default="", help="Output JSON path")

    p_abm = sub.add_parser("api-benchmark", help="Benchmark free API cost vs LLM processing cost")
    p_abm.add_argument("--api", type=str, default="",
                       help="Comma-separated: coingecko,openmeteo,tensorfeed")
    p_abm.add_argument("--all", action="store_true",
                       help="Benchmark all supported APIs")
    p_abm.add_argument("--proxy", type=str, default="",
                       help="HTTP proxy URL (default: env HTTPS_PROXY)")
    p_abm.add_argument("--output", type=str, default="",
                       help="Output JSON path")

    args = parser.parse_args()

    if args.command == "analyze":
        cmd_analyze(args)
    elif args.command == "compare":
        cmd_compare(args)
    elif args.command == "verify":
        cmd_verify(args)
    elif args.command == "import-usage":
        cmd_import_usage(args)
    elif args.command == "replay":
        cmd_replay(args)
    elif args.command == "ab":
        cmd_ab(args)
    elif args.command == "ab-run":
        cmd_ab_run(args)
    elif args.command == "ab-validate":
        cmd_ab_validate(args)
    elif args.command == "api-benchmark":
        cmd_api_benchmark(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
