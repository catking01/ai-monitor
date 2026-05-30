#!/usr/bin/env python3
"""Standalone Audit Ledger — JSONL append-only execution log.

Zero dependencies outside stdlib. Adapted from ai_runtime patterns.
Each run writes one JSONL line with full audit context for deterministic replay.

Usage:
  from ledger import Ledger, load_ledger, compute_hash

  ledger = Ledger(output_dir="experiments/results")
  ledger.record_event("validator_result", validator="json_schema", status="fail", ...)
  run_id = ledger.close(status="completed")

  entries = load_ledger("experiments/results/run-xxx.jsonl")
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def compute_hash(data) -> str:
    """Deterministic SHA-256 hash of any JSON-serializable data."""
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _env_fingerprint() -> dict:
    """Capture minimal environment info for reproducibility."""
    return {
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "cwd": str(Path.cwd()),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }


class Ledger:
    """Append-only JSONL audit ledger.

    Each run produces one .jsonl file. Events are accumulated in memory
    and flushed on close().
    """

    def __init__(
        self,
        output_dir: str = "experiments/results",
        run_id: str = "",
        command: str = "",
        input_hashes: Optional[dict] = None,
    ):
        self._output_dir = Path(output_dir)
        self._output_dir.mkdir(parents=True, exist_ok=True)

        self.run_id = run_id or f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        self._command = command
        self._input_hashes = input_hashes or {}
        self._events: list[dict] = []
        self._closed = False

        # Auto-record ledger_opened
        self.record_event("ledger_opened",
            command=command,
            input_hashes=self._input_hashes,
            env=_env_fingerprint(),
        )

    def record_event(self, event_type: str, **kwargs):
        """Append a typed event with arbitrary fields."""
        if self._closed:
            raise RuntimeError("Ledger already closed")
        event = {"type": event_type, **kwargs}
        self._events.append(event)

    def close(self, status: str = "completed", error: Optional[str] = None) -> str:
        """Finalize and write the JSONL entry. Returns run_id."""
        if self._closed:
            return self.run_id

        self.record_event("ledger_closed", status=status, error=error)

        entry = {
            "run_id": self.run_id,
            "command": self._command,
            "input_hashes": self._input_hashes,
            "env": _env_fingerprint(),
            "events": self._events,
            "final_status": status,
            "error": error,
            "tool_version": "token_lab",
        }

        out_path = self._output_dir / f"{self.run_id}.jsonl"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        self._closed = True
        return self.run_id

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.close(status="failed", error=str(exc_val))
        else:
            self.close(status="completed")
        return False  # re-raise


def load_ledger(path: str) -> list[dict]:
    """Load all entries from a JSONL ledger file."""
    entries = []
    p = Path(path)
    if not p.exists():
        return entries

    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def find_latest_ledger(output_dir: str = "experiments/results") -> Optional[str]:
    """Find the most recent ledger file."""
    base = Path(output_dir)
    if not base.exists():
        return None
    files = sorted(base.glob("run-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(files[0]) if files else None
