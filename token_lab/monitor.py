#!/usr/bin/env python3
"""Token Lab Monitor — continuous token usage tracking and regression detection.

Usage:
  python3 monitor.py scan          # Scan for new conversations, analyze
  python3 monitor.py report        # Daily summary
  python3 monitor.py trend         # Show waste trend over time
  python3 monitor.py daemon        # Run continuously, scan every 5 min
  python3 monitor.py baseline      # Capture current state as baseline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MONITOR_DIR = ROOT / "experiments" / "monitor"
STATE_FILE = MONITOR_DIR / "monitor_state.json"
TREND_FILE = MONITOR_DIR / "trend.jsonl"
ALERT_FILE = MONITOR_DIR / "alerts.jsonl"

sys.path.insert(0, str(ROOT))

from harness import analyze_all_projects, WasteProfile
from ledger import Ledger, compute_hash


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _notify_macos(title: str, message: str) -> None:
    import subprocess
    title = title.replace('"', '\\"')
    message = message.replace('"', '\\"')
    script = f'display notification "{message}" with title "{title}"'
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True, text=True)


def _read_trend() -> list[dict]:
    if not TREND_FILE.exists():
        return []
    entries = []
    with open(TREND_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return entries


def _seven_day_avg_waste() -> float | None:
    """Compute 7-day average waste percentage from trend data."""
    entries = _read_trend()
    if not entries:
        return None
    cutoff = (datetime.now() - timedelta(days=7)).isoformat()
    recent = [e for e in entries if e["timestamp"] >= cutoff]
    if not recent:
        return None
    return sum(e["waste_pct"] for e in recent) / len(recent)


def _append_alert(alert: dict) -> None:
    MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    alert["ts"] = _now()
    with open(ALERT_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(alert, ensure_ascii=False) + "\n")


def _load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"last_offset": 0, "baseline_waste_pct": None, "scans": []}


def _save_state(state: dict):
    MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now()
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def cmd_scan(args=None) -> dict:
    """Scan for new conversations since last offset and analyze."""
    history_path = Path.home() / ".claude" / "history.jsonl"
    if not history_path.exists():
        print(f"History file not found: {history_path}")
        return {"status": "no_history", "new_conversations": 0}

    state = _load_state()
    last_offset = state.get("last_offset", 0)
    file_size = history_path.stat().st_size

    if file_size <= last_offset:
        print(f"No new data (offset {last_offset}/{file_size})")
        return {"status": "up_to_date", "new_conversations": 0, "offset": last_offset}

    # Read new content from last offset
    with open(history_path, "r", encoding="utf-8") as f:
        f.seek(last_offset)
        new_content = f.read()

    new_lines = [line for line in new_content.strip().split("\n") if line.strip()]
    if not new_lines:
        _save_state({**state, "last_offset": file_size})
        return {"status": "up_to_date", "new_conversations": 0, "offset": file_size}

    # Parse and analyze new conversations
    conversations = []
    for line in new_lines:
        try:
            conversations.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    print(f"Scan: {len(new_lines)} new lines, {len(conversations)} parseable conversations")

    # Run waste analysis on new data
    projects_dir = str(Path.home() / ".claude" / "projects")
    reports, aggregate = analyze_all_projects(
        projects_dir=projects_dir,
        limit=args.limit if hasattr(args, 'limit') else 50,
        min_tokens=args.min_tokens if hasattr(args, 'min_tokens') else 0,
        project_filter=getattr(args, 'project', '') or "",
    )

    # Record trend point
    trend_entry = {
        "timestamp": _now(),
        "new_lines": len(new_lines),
        "conv_analyzed": len(reports),
        "total_tokens": aggregate.total,
        "waste_total": aggregate.waste,
        "waste_pct": aggregate.waste_pct,
        "essential": aggregate.essential,
        "thinking": aggregate.thinking,
        "tool_verbose": aggregate.tool_verbose,
        "prose": aggregate.prose,
        "markdown": aggregate.markdown,
        "redundant": aggregate.redundant,
        "reflection": aggregate.reflection,
    }

    with open(TREND_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(trend_entry, ensure_ascii=False) + "\n")

    # Update state
    state["last_offset"] = file_size
    state.setdefault("scans", []).append({
        "time": _now(),
        "new_lines": len(new_lines),
        "waste_pct": aggregate.waste_pct,
    })
    # Keep last 100 scans max
    if len(state["scans"]) > 100:
        state["scans"] = state["scans"][-100:]

    _save_state(state)

    # Regression check vs baseline + 7-day average
    baseline_waste = state.get("baseline_waste_pct")
    week_avg = _seven_day_avg_waste()
    alerts = []

    if baseline_waste is not None and aggregate.waste_pct > 0:
        delta_bl = aggregate.waste_pct - baseline_waste
        if delta_bl > 5:
            msg = f"浪费率突增 +{delta_bl:.1f}pp（基线 {baseline_waste:.1f}% → 当前 {aggregate.waste_pct:.1f}%）"
            alerts.append({"type": "regression_vs_baseline", "delta_pp": round(delta_bl, 1), "message": msg})
            print(f"  REGRESSION: {msg}")

    if week_avg is not None and aggregate.waste_pct > 0:
        delta_wk = aggregate.waste_pct - week_avg
        if delta_wk > 5:
            msg = f"浪费率高于7日均值 +{delta_wk:.1f}pp（均值 {week_avg:.1f}% → 当前 {aggregate.waste_pct:.1f}%）"
            alerts.append({"type": "spike_vs_weekly", "delta_pp": round(delta_wk, 1), "message": msg})
            print(f"  SPIKE: {msg}")

    for a in alerts:
        _append_alert(a)
        _notify_macos("Token Lab 警告", a["message"])

    print(f"  Waste: {aggregate.waste_pct:.1f}% | Essential: {aggregate.essential:,}t | Total: {aggregate.total:,}t")
    if baseline_waste is not None:
        delta_bl = aggregate.waste_pct - baseline_waste
        print(f"  vs baseline ({baseline_waste:.1f}%): {delta_bl:+.1f}pp")
    if week_avg is not None:
        print(f"  vs 7d avg ({week_avg:.1f}%): {aggregate.waste_pct - week_avg:+.1f}pp")

    return {
        "status": "scanned",
        "new_conversations": len(conversations),
        "new_lines": len(new_lines),
        "offset": file_size,
        "waste_pct": aggregate.waste_pct,
        "baseline_delta": (aggregate.waste_pct - baseline_waste) if baseline_waste else None,
        "alert": alerts[0]["message"] if alerts else None,
    }


def cmd_baseline(args=None):
    """Capture current waste profile as baseline for regression detection."""
    projects_dir = str(Path.home() / ".claude" / "projects")
    reports, aggregate = analyze_all_projects(
        projects_dir=projects_dir, limit=50, min_tokens=0, project_filter="",
    )

    state = _load_state()
    state["baseline_waste_pct"] = aggregate.waste_pct
    state["baseline_captured_at"] = _now()
    state["baseline_total"] = aggregate.total
    state["baseline_essential"] = aggregate.essential
    _save_state(state)

    print(f"Baseline captured: {aggregate.waste_pct:.1f}% waste")
    print(f"  Total: {aggregate.total:,}t | Essential: {aggregate.essential:,}t")
    print(f"  State: {STATE_FILE}")

    # Record in ledger
    ledger = Ledger(output_dir=str(MONITOR_DIR), command="monitor baseline")
    ledger.record_event("baseline_captured",
        waste_pct=aggregate.waste_pct,
        total_tokens=aggregate.total,
        essential=aggregate.essential,
    )
    ledger.close(status="completed")


def cmd_report(args=None):
    """Generate daily summary report."""
    if not TREND_FILE.exists():
        print("No trend data yet. Run 'scan' first.")
        return

    entries = []
    with open(TREND_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))

    if not entries:
        print("No trend data.")
        return

    # Today filter
    today = datetime.now().date().isoformat()
    today_entries = [e for e in entries if e["timestamp"][:10] == today]

    print(f"{'='*60}")
    print(f"  Token Lab Daily Report — {today}")
    print(f"{'='*60}")

    if today_entries:
        latest = today_entries[-1]
        first = today_entries[0]
        print(f"\n  Scans today: {len(today_entries)}")
        print(f"  Conversations analyzed: {latest.get('conv_analyzed', 0)}")
        print(f"  Current waste: {latest['waste_pct']:.1f}%")
        print(f"  Total tokens: {latest['total_tokens']:,}")

        if len(today_entries) >= 2:
            wdelta = latest["waste_pct"] - first["waste_pct"]
            print(f"  Trend today: {wdelta:+.1f}pp")

        print(f"\n  Waste Breakdown (latest):")
        for key in ["thinking", "tool_verbose", "prose", "markdown", "redundant", "reflection"]:
            val = latest.get(key, 0)
            total = latest.get("total_tokens", 1)
            if val and total:
                print(f"    {key}: {val:,}t ({val/total*100:.1f}%)")
    else:
        print("\n  No data for today.")

    # State info
    state = _load_state()
    baseline = state.get("baseline_waste_pct")
    if baseline is not None:
        latest_overall = entries[-1] if entries else None
        if latest_overall:
            delta = latest_overall["waste_pct"] - baseline
            print(f"\n  vs baseline ({baseline:.1f}%): {delta:+.1f}pp")
            if delta > 5:
                print(f"  STATUS: REGRESSION DETECTED")
            elif delta < -5:
                print(f"  STATUS: IMPROVEMENT CONFIRMED")
            else:
                print(f"  STATUS: STABLE")

    # Last 7 days trend
    if len(entries) > 1:
        print(f"\n── 7-Day Trend ──")
        week_ago = (datetime.now() - timedelta(days=7)).isoformat()
        week_entries = [e for e in entries if e["timestamp"] >= week_ago]
        if len(week_entries) >= 2:
            wstart = week_entries[0]["waste_pct"]
            wend = week_entries[-1]["waste_pct"]
            print(f"  {week_entries[0]['timestamp'][:10]}: {wstart:.1f}%")
            print(f"  {week_entries[-1]['timestamp'][:10]}: {wend:.1f}%")
            print(f"  Δ: {wend - wstart:+.1f}pp")


def cmd_trend(args=None):
    """Show waste trend over time."""
    if not TREND_FILE.exists():
        print("No trend data yet.")
        return

    entries = []
    with open(TREND_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))

    if not entries:
        print("No data.")
        return

    # Show by day
    by_day = {}
    for e in entries:
        day = e["timestamp"][:10]
        by_day.setdefault(day, []).append(e)

    print(f"{'Date':<12} {'Scans':>6} {'Waste%':>8} {'Total':>12} {'vs prev':>8}")
    print("-" * 50)
    days = sorted(by_day.keys())
    prev_pct = None
    for day in days:
        day_entries = by_day[day]
        avg_waste = sum(e["waste_pct"] for e in day_entries) / len(day_entries)
        total = day_entries[-1].get("total_tokens", 0)
        delta_str = f"{avg_waste - prev_pct:+.1f}" if prev_pct is not None else "  --"
        print(f"  {day}  {len(day_entries):>4}  {avg_waste:>7.1f}%  {total:>10,}  {delta_str:>8}")
        prev_pct = avg_waste

    # Overall trend
    if len(entries) >= 2:
        first_waste = entries[0]["waste_pct"]
        last_waste = entries[-1]["waste_pct"]
        print(f"\n  Overall: {first_waste:.1f}% → {last_waste:.1f}% ({last_waste - first_waste:+.1f}pp)")


def cmd_daemon(args=None):
    """Run continuously, scanning every 5 minutes."""
    interval = getattr(args, 'interval', 300) if args else 300
    print(f"Monitor daemon — scanning every {interval}s")
    print(f"  State: {STATE_FILE}")
    print(f"  Trend: {TREND_FILE}")
    print(f"  Press Ctrl+C to stop.\n")

    try:
        while True:
            result = cmd_scan(args)
            if result.get("alert"):
                # Could trigger notification here
                pass
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nDaemon stopped.")


def main():
    parser = argparse.ArgumentParser(description="Token Lab Monitor — usage tracking and regression detection")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("scan", help="Scan for new conversations and analyze")
    sub.add_parser("report", help="Generate daily summary report")
    sub.add_parser("trend", help="Show waste trend over time")
    sub.add_parser("baseline", help="Capture current state as comparison baseline")
    p_d = sub.add_parser("daemon", help="Run continuously with periodic scanning")
    p_d.add_argument("--interval", type=int, default=300, help="Scan interval in seconds (default: 300)")

    args = parser.parse_args()

    if args.command == "scan":
        cmd_scan(args)
    elif args.command == "report":
        cmd_report(args)
    elif args.command == "trend":
        cmd_trend(args)
    elif args.command == "baseline":
        cmd_baseline(args)
    elif args.command == "daemon":
        cmd_daemon(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
