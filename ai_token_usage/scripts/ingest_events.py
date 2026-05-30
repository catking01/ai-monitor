import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"
INPUT_PATH = ROOT / "telemetry" / "normalized_events.jsonl"

HIGH_SIGNAL_TYPES = {"token_usage", "llm_call", "retry_event"}
MIN_SIGNAL_SCORE = 0.5

def ingest_events():
    if not INPUT_PATH.exists():
        print(f"Input file not found: {INPUT_PATH}")
        return

    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        print("Run scripts/init_db.py first.")
        return

    events = []
    with open(INPUT_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    high_signal = [
        e for e in events
        if e.get("normalized_type") in HIGH_SIGNAL_TYPES
        and e.get("signal_score", 0) >= MIN_SIGNAL_SCORE
        and not e.get("is_noise", False)
    ]

    print(f"Total events in input: {len(events)}")
    print(f"High signal events to ingest: {len(high_signal)}")

    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()

    cursor.execute("SELECT MAX(id) FROM events")
    max_id = cursor.fetchone()[0] or 0

    ingest_time = datetime.now(timezone.utc).isoformat()
    inserted = 0

    for event in high_signal:
        event_time = event.get("timestamp", ingest_time)
        agent = event.get("agent", "unknown")
        log_file = event.get("log_file", "")
        normalized_type = event.get("normalized_type", "unknown")
        signal_score = event.get("signal_score", 0.0)
        matched_keywords = json.dumps(event.get("matched_keywords", []), ensure_ascii=False)
        raw_line = event.get("raw_line", "")
        raw_json = json.dumps(event, ensure_ascii=False)

        cursor.execute(
            """INSERT INTO events 
               (event_time, ingest_time, agent, log_file, normalized_type, 
                signal_score, matched_keywords, raw_line, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (event_time, ingest_time, agent, log_file, normalized_type,
             signal_score, matched_keywords, raw_line, raw_json)
        )
        inserted += 1

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM events")
    total_in_db = cursor.fetchone()[0]

    conn.close()

    print(f"Inserted: {inserted}")
    print(f"Total events in database: {total_in_db}")
    print(f"Database: {DB_PATH}")

if __name__ == "__main__":
    ingest_events()
