#!/usr/bin/env python3
"""Unit tests for token_lab standalone audit ledger."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ledger import Ledger, load_ledger, compute_hash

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


def test_ledger_create_and_close():
    section("Ledger: create + close + verify JSONL")
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Ledger(output_dir=tmpdir, run_id="test-run-001", command="test")
        ledger.record_event("validator_result", validator="json_schema", status="pass")
        ledger.record_event("custom", msg="test event")
        run_id = ledger.close(status="completed")

        check("run_id returned", run_id == "test-run-001")

        jsonl_path = Path(tmpdir) / "test-run-001.jsonl"
        check("jsonl file exists", jsonl_path.exists())

        entries = load_ledger(str(jsonl_path))
        check("one entry", len(entries) == 1)

        entry = entries[0]
        check("correct run_id", entry["run_id"] == "test-run-001")
        check("command recorded", entry["command"] == "test")
        check("final_status completed", entry["final_status"] == "completed")
        check("has events", len(entry["events"]) >= 3)  # opened + validator + custom + closed
        check("has env fingerprint", "env" in entry)
        check("has tool_version", entry.get("tool_version") == "token_lab")


def test_ledger_context_manager():
    section("Ledger: context manager auto-close")
    with tempfile.TemporaryDirectory() as tmpdir:
        with Ledger(output_dir=tmpdir, command="ctx test") as ledger:
            ledger.record_event("custom", msg="inside context")
            inner_run_id = ledger.run_id

        jsonl_path = Path(tmpdir) / f"{inner_run_id}.jsonl"
        check("auto-closed on exit", jsonl_path.exists())
        entries = load_ledger(str(jsonl_path))
        check("auto-completed status", entries[0]["final_status"] == "completed")


def test_ledger_exception_records_failure():
    section("Ledger: exception → status=failed")
    with tempfile.TemporaryDirectory() as tmpdir:
        exc_run_id = None
        try:
            with Ledger(output_dir=tmpdir, command="fail test") as ledger:
                exc_run_id = ledger.run_id
                raise ValueError("simulated failure")
        except ValueError:
            pass

        jsonl_path = Path(tmpdir) / f"{exc_run_id}.jsonl"
        entries = load_ledger(str(jsonl_path))
        check("failed status recorded", entries[0]["final_status"] == "failed")
        check("error message recorded", "simulated failure" in (entries[0].get("error") or ""))


def test_ledger_rejects_events_after_close():
    section("Ledger: reject events after close")
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Ledger(output_dir=tmpdir)
        ledger.close()
        try:
            ledger.record_event("late", msg="should fail")
            check("raised on late event", False, "should have raised RuntimeError")
        except RuntimeError:
            check("raised RuntimeError on late event", True)


def test_compute_hash_deterministic():
    section("Ledger: deterministic hash")
    h1 = compute_hash({"a": 1, "b": 2})
    h2 = compute_hash({"b": 2, "a": 1})  # different key order
    check("hash is 16 chars", len(h1) == 16)
    check("deterministic (order-independent)", h1 == h2)
    check("different data → different hash", h1 != compute_hash({"a": 1, "b": 3}))


def main():
    global PASS, FAIL

    test_ledger_create_and_close()
    test_ledger_context_manager()
    test_ledger_exception_records_failure()
    test_ledger_rejects_events_after_close()
    test_compute_hash_deterministic()

    total = PASS + FAIL
    verdict = "PASS" if FAIL == 0 else "FAIL"
    print(f"\n{'='*60}")
    print(f"Results: {PASS}/{total} passed, {FAIL} failed  —  {verdict}")

    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
