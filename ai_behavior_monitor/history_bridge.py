#!/usr/bin/env python3
"""Claude Code History Bridge — 将 ~/.claude/history.jsonl 导入 monitor 事件管道。

解决 behavior_risk_monitor 的"空转"问题：
  之前 events.jsonl 只有测试数据 → 所有风险检测形同虚设
  现在实时接入真实对话数据 → 8 维监控真正起作用

用法:
  python3 history_bridge.py sync           # 一次性全量导入
  python3 history_bridge.py sync --since 2026-05-20  # 增量导入
  python3 history_bridge.py watch          # 守护模式：文件变化时自动导入
  python3 history_bridge.py status         # 查看同步状态
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HISTORY_PATH = os.path.expanduser("~/.claude/history.jsonl")
STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "bridge_state.json")


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def iso_from_unix_ms(ms: int) -> str:
    """Convert Unix milliseconds to ISO 8601."""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def load_state() -> dict:
    """Load bridge state (last synced line number)."""
    if not os.path.exists(STATE_PATH):
        return {"last_line": 0, "last_sync_ts": "", "total_synced": 0}
    with open(STATE_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def estimate_tokens(text: str) -> int:
    """Rough token estimation: ~1.5 chars per token for mixed CN/EN text."""
    if not text:
        return 0
    return max(1, int(len(text) / 1.5))


def convert_entry(entry: dict) -> dict:
    """Convert Claude Code history entry to monitor event format."""
    # Combine display text + pasted content as the full prompt
    prompt = entry.get("display", "")
    pasted = entry.get("pastedContents", {})
    if pasted:
        for k, v in pasted.items():
            if isinstance(v, str) and v.strip():
                prompt += "\n" + v

    ts = iso_from_unix_ms(entry.get("timestamp", 0))
    project = entry.get("project", "")

    token_est = estimate_tokens(prompt)

    # Infer request type from project name
    request_type = "agent"
    if "test" in project.lower() or "实验" in project:
        request_type = "experiment"
    elif "激光" in project or "laser" in project.lower():
        request_type = "science"

    return {
        "ts": ts,
        "type": "event",
        "session_id": entry.get("sessionId", ""),
        "request_type": request_type,
        "tokens_used": token_est,
        "context_length": token_est,
        "prompt": prompt,
        "meta": {
            "source": "history_bridge",
            "project": project,
            "entry_timestamp_ms": entry.get("timestamp", 0),
        },
    }


def sync(since: str = "", dry_run: bool = False) -> dict:
    """Sync new entries from history.jsonl to events.jsonl.

    Args:
        since: ISO date (2026-05-20) or empty for all new entries
        dry_run: If True, don't actually write

    Returns:
        {"synced": int, "skipped": int, "errors": int}
    """
    state = load_state()
    events_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "events.jsonl")

    if not os.path.exists(HISTORY_PATH):
        return {"synced": 0, "skipped": 0, "errors": 1, "error_msg": "history.jsonl not found"}

    # Read all entries
    all_entries = []
    with open(HISTORY_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                all_entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    # Determine which entries to sync
    since_ts = 0
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
            since_ts = int(since_dt.timestamp() * 1000)
        except (ValueError, TypeError):
            pass

    new_entries = all_entries[state["last_line"]:]
    if since_ts:
        new_entries = [e for e in new_entries if e.get("timestamp", 0) >= since_ts]

    synced = 0
    skipped = 0
    errors = 0

    if not dry_run and new_entries:
        os.makedirs(os.path.dirname(events_path), exist_ok=True)
        with open(events_path, "a", encoding="utf-8") as f:
            for entry in new_entries:
                try:
                    event = convert_entry(entry)
                    f.write(json.dumps(event, ensure_ascii=False) + "\n")
                    synced += 1
                except Exception:
                    errors += 1

        state["last_line"] = len(all_entries)
        state["last_sync_ts"] = now_iso()
        state["total_synced"] += synced
        save_state(state)

    return {"synced": synced, "skipped": skipped, "errors": errors}


def watch(interval: int = 30):
    """Watch mode: periodically check for new history entries and sync them."""
    print(f"History Bridge — watching {HISTORY_PATH}")
    print(f"Events → {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs', 'events.jsonl')}")
    print(f"Poll interval: {interval}s")
    print()

    while True:
        result = sync()
        if result["synced"] > 0:
            print(f"[{now_iso()}] Synced {result['synced']} new events")
        elif result.get("errors", 0) > 0:
            print(f"[{now_iso()}] Errors: {result['errors']}")

        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nBridge stopped")
            return


def cmd_status():
    """Show bridge sync status."""
    state = load_state()
    total_lines = 0
    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            total_lines = sum(1 for _ in f)

    unprocessed = max(0, total_lines - state["last_line"])
    print(f"History file: {HISTORY_PATH}")
    print(f"  Total entries: {total_lines}")
    print(f"  Last synced line: {state['last_line']}")
    print(f"  Unprocessed: {unprocessed}")
    print(f"  Total imported: {state['total_synced']}")
    print(f"  Last sync: {state.get('last_sync_ts', 'never')}")

    events_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "events.jsonl")
    if os.path.exists(events_path):
        with open(events_path, "r", encoding="utf-8") as f:
            event_count = sum(1 for _ in f)
        print(f"\nEvents file: {events_path}")
        print(f"  Total events: {event_count}")


def main():
    parser = argparse.ArgumentParser(description="Claude Code History Bridge")
    parser.add_argument("command", choices=["sync", "watch", "status"])
    parser.add_argument("--since", type=str, default="",
                        help="Only sync entries since date (e.g. 2026-05-20)")
    parser.add_argument("--interval", type=int, default=30,
                        help="Watch poll interval in seconds")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be synced without writing")
    args = parser.parse_args()

    if args.command == "sync":
        result = sync(since=args.since, dry_run=args.dry_run)
        if args.dry_run:
            print(f"Would sync: {result['synced']} entries")
        else:
            print(f"Synced: {result['synced']} entries")
            if result["errors"]:
                print(f"Errors: {result['errors']}")

    elif args.command == "watch":
        watch(interval=args.interval)

    elif args.command == "status":
        cmd_status()


if __name__ == "__main__":
    main()
