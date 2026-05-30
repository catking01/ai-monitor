import json
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"
CURSOR_MONITOR = Path.home() / "Library/Application Support/Cursor/process-monitor"

ESTIMATE_CHAR_TO_TOKEN = 3.5

BRIDGE_LOGS = ROOT / "bridge_logs" / "cursor_bridge_events.jsonl"

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS cursor_bridge_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT,
    session_id TEXT,
    source_agent TEXT,
    prompt_chars INTEGER,
    response_chars INTEGER,
    estimated_input_tokens INTEGER,
    estimated_output_tokens INTEGER,
    estimated_total_tokens INTEGER,
    retry_count INTEGER,
    continue_count INTEGER,
    event_time TEXT,
    raw_text TEXT
);
"""

ACTIVE_SESSION_ESTIMATE_TOKENS = 5000
ACTIVE_HOUR_ESTIMATE_TOKENS = 15000


def init_cursor_table():
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    cursor.execute(CREATE_TABLE_SQL)
    conn.commit()
    conn.close()


def estimate_tokens(text):
    if not text:
        return 0
    return max(1, int(len(text) / ESTIMATE_CHAR_TO_TOKEN))


def try_tiktoken(text):
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except (ImportError, Exception):
        return estimate_tokens(text)


def parse_process_monitor():
    events = []
    if not CURSOR_MONITOR.exists():
        return events

    log_files = sorted(CURSOR_MONITOR.glob("*.log"))
    if not log_files:
        return events

    for log_file in log_files:
        file_date = log_file.stem
        try:
            ts = int(file_date) / 1000
            date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            date_str = file_date

        with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()

        agent_exec_samples = 0
        always_local_samples = 0
        retrieval_samples = 0
        total_cpu_ms = 0
        total_mem_mb = 0

        for line in lines:
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue

            for row in data.get("rows", []):
                name = row.get("processName", "")
                if "agent-exec" in name:
                    agent_exec_samples += 1
                    total_cpu_ms += row.get("sampleCpuTimeMs", 0)
                    total_mem_mb += row.get("sampleAvgMemMb", 0)
                elif "always-local" in name:
                    always_local_samples += 1
                elif "retrieval" in name:
                    retrieval_samples += 1

        if agent_exec_samples > 0:
            avg_mem = total_mem_mb / agent_exec_samples if agent_exec_samples > 0 else 0
            estimated_tokens = agent_exec_samples * ACTIVE_SESSION_ESTIMATE_TOKENS
            events.append({
                "source_file": str(log_file),
                "session_id": f"cursor_monitor_{file_date}",
                "source_agent": "cursor_process_monitor",
                "prompt_chars": 0,
                "response_chars": 0,
                "estimated_input_tokens": int(estimated_tokens * 0.4),
                "estimated_output_tokens": int(estimated_tokens * 0.6),
                "estimated_total_tokens": estimated_tokens,
                "retry_count": 0,
                "continue_count": 0,
                "raw_text": f"cursor agent-exec activity: {agent_exec_samples} samples, {total_cpu_ms}ms cpu, {avg_mem:.0f}MB avg mem",
                "event_time": f"{date_str}T12:00:00+00:00",
                "from_monitor": True,
                "agent_exec_samples": agent_exec_samples,
                "always_local_samples": always_local_samples,
                "retrieval_samples": retrieval_samples,
                "total_cpu_ms": total_cpu_ms,
                "avg_mem_mb": round(avg_mem, 1),
            })

    return events


def parse_bridge_logs():
    events = []
    if not BRIDGE_LOGS.exists():
        return events

    try:
        with open(BRIDGE_LOGS, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue

                role = entry.get("role", "")
                text = entry.get("text", "")
                chars = entry.get("chars", len(text))
                est_tokens = entry.get("estimated_tokens", estimate_tokens(" " * chars) if chars > 0 else 0)
                session_id = entry.get("session_id", BRIDGE_LOGS.stem)
                event_time = entry.get("event_time", "")

                prompt_chars = chars if role == "prompt" else 0
                response_chars = chars if role == "response" else 0
                input_tokens = est_tokens if role == "prompt" else 0
                output_tokens = est_tokens if role == "response" else 0

                events.append({
                    "source_file": str(BRIDGE_LOGS),
                    "session_id": session_id,
                    "source_agent": entry.get("source_agent", "cursor_bridge"),
                    "prompt_chars": prompt_chars,
                    "response_chars": response_chars,
                    "estimated_input_tokens": input_tokens,
                    "estimated_output_tokens": output_tokens,
                    "estimated_total_tokens": input_tokens + output_tokens,
                    "retry_count": 0,
                    "continue_count": 0,
                    "raw_text": text[:1000],
                    "event_time": event_time,
                    "from_bridge_log": True,
                })
    except OSError:
        pass

    return events


def get_cursor_retry_count():
    if not DB_PATH.exists():
        return 0
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    cursor.execute(
        "SELECT COUNT(*) FROM events WHERE agent = 'cursor' AND normalized_type = 'retry_event'"
    )
    count = cursor.fetchone()[0]
    conn.close()
    return count


def compute_request_hash(event):
    import hashlib
    raw = f"cursor|{event['session_id']}|{event['prompt_chars']}|{event['response_chars']}|{event['source_file']}"
    return hashlib.sha256(raw.encode()).hexdigest()


def ingest_cursor_data():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        print("Run scripts/init_db.py first.")
        return

    init_cursor_table()

    all_events = []

    monitor_events = parse_process_monitor()
    if monitor_events:
        all_events.extend(monitor_events)
        print(f"Parsed {len(monitor_events)} process-monitor events")

    bridge_events = parse_bridge_logs()
    if bridge_events:
        all_events.extend(bridge_events)
        print(f"Parsed {len(bridge_events)} bridge log events")

    retry_count = get_cursor_retry_count()
    print(f"Existing cursor retry events in DB: {retry_count}")

    if not all_events:
        print("No cursor data found (no process-monitor activity, no bridge logs).")
        print("Cursor agent activity can be logged via:")
        print(f"  python scripts/cursor_bridge_logger.py --role prompt --text \"...\"")
        return

    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()

    inserted_bridge = 0
    inserted_events = 0
    inserted_tokens = 0

    for event in all_events:
        event_time = event.get("event_time") or now
        cursor.execute(
            """INSERT INTO cursor_bridge_usage
               (source_file, session_id, source_agent,
                prompt_chars, response_chars,
                estimated_input_tokens, estimated_output_tokens, estimated_total_tokens,
                retry_count, continue_count, event_time, raw_text)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event["source_file"], event["session_id"], event["source_agent"],
                event["prompt_chars"], event["response_chars"],
                event["estimated_input_tokens"], event["estimated_output_tokens"],
                event["estimated_total_tokens"],
                event["retry_count"], event["continue_count"],
                event_time, event["raw_text"],
            )
        )
        bridge_id = cursor.lastrowid
        inserted_bridge += 1

        request_hash = compute_request_hash(event)
        total_tokens = event["estimated_total_tokens"]
        input_tokens = event["estimated_input_tokens"]
        output_tokens = event["estimated_output_tokens"]

        source_type = "monitor_estimate" if event.get("from_monitor") else "bridge_manual"
        raw_line = (
            f"cursor {source_type}: in={input_tokens} out={output_tokens} "
            f"total={total_tokens} retries={retry_count}"
        )

        cursor.execute(
            """INSERT INTO events
               (event_time, ingest_time, agent, log_file, normalized_type,
                signal_score, matched_keywords, raw_line, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event_time, now, "cursor", event["source_file"], "token_usage",
                0.5, json.dumps(["cursor", source_type, "estimated"], ensure_ascii=False),
                raw_line, json.dumps(event, ensure_ascii=False, default=str),
            )
        )
        event_id = cursor.lastrowid
        inserted_events += 1

        try:
            cursor.execute(
                """INSERT INTO token_usage
                   (event_id, agent, model, input_tokens, output_tokens,
                    total_tokens, cached_tokens, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event_id, "cursor", event["source_agent"],
                    input_tokens, output_tokens, total_tokens, 0,
                    json.dumps({"bridge_id": bridge_id, "request_hash": request_hash}, ensure_ascii=False),
                )
            )
            inserted_tokens += 1
        except sqlite3.IntegrityError:
            pass

        cursor.execute(
            """INSERT OR IGNORE INTO token_usage_agg
               (agent, model, request_hash, first_event_id, last_event_id,
                event_count, input_tokens, output_tokens, total_tokens,
                cached_tokens, event_time, source_strategy, raw_event_ids)
               VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "cursor", event["source_agent"], request_hash,
                event_id, event_id,
                input_tokens, output_tokens, total_tokens, 0,
                event_time, source_type, json.dumps([event_id], ensure_ascii=False),
            )
        )

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM cursor_bridge_usage")
    total_cursor = cursor.fetchone()[0]

    cursor.execute("SELECT SUM(estimated_input_tokens), SUM(estimated_output_tokens), SUM(estimated_total_tokens) FROM cursor_bridge_usage")
    row = cursor.fetchone()
    total_in = row[0] or 0
    total_out = row[1] or 0
    total_all = row[2] or 0

    cursor.execute("SELECT COUNT(*) FROM events WHERE agent = 'cursor' AND normalized_type = 'token_usage'")
    cursor_token_events = cursor.fetchone()[0]

    conn.close()

    print()
    print("=" * 60)
    print("Cursor Token Estimator Report")
    print("=" * 60)
    print(f"Process-monitor events parsed: {len(monitor_events)}")
    print(f"Bridge log events parsed: {len(bridge_events)}")
    print(f"Total events ingested: {len(all_events)}")
    print(f"Inserted into cursor_bridge_usage: {inserted_bridge}")
    print(f"Inserted into events: {inserted_events}")
    print(f"Inserted into token_usage: {inserted_tokens}")
    print()
    print(f"Total cursor_bridge_usage rows: {total_cursor}")
    print(f"Estimated input tokens: {total_in:,}")
    print(f"Estimated output tokens: {total_out:,}")
    print(f"Estimated total tokens: {total_all:,}")
    print(f"Cursor retry events (from DB): {retry_count}")
    print(f"Cursor token_usage events (in DB): {cursor_token_events}")
    print()

    if all_events:
        print("Parsed events:")
        for i, e in enumerate(all_events[:10], 1):
            print(f"  [{i}] {e['session_id']}")
            print(f"      in={e['estimated_input_tokens']:,} out={e['estimated_output_tokens']:,} total={e['estimated_total_tokens']:,}")
            if e.get("agent_exec_samples"):
                print(f"      agent_exec={e['agent_exec_samples']} samples, cpu={e['total_cpu_ms']:,}ms, mem={e['avg_mem_mb']}MB")
        if len(all_events) > 10:
            print(f"  ... and {len(all_events) - 10} more events")

    return total_cursor


if __name__ == "__main__":
    ingest_cursor_data()
