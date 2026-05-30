import json
import hashlib
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"

CREATE_AGG_TABLE = """
CREATE TABLE IF NOT EXISTS token_usage_agg (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT,
    model TEXT,
    request_hash TEXT UNIQUE,
    first_event_id INTEGER,
    last_event_id INTEGER,
    event_count INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    cached_tokens INTEGER,
    event_time TEXT,
    source_strategy TEXT,
    raw_event_ids TEXT
);
"""

def init_agg_table():
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    cursor.execute(CREATE_AGG_TABLE)
    conn.commit()
    conn.close()

def make_request_hash(agent, model, input_tokens, output_tokens, total_tokens, cached_tokens):
    key = f"{agent}|{model}|{input_tokens}|{output_tokens}|{total_tokens}|{cached_tokens}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]

def aggregate_token_usage():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        return

    init_agg_table()

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute("""
        SELECT tu.event_id, tu.agent, tu.model, tu.input_tokens, tu.output_tokens, 
               tu.total_tokens, tu.cached_tokens, e.event_time
        FROM token_usage tu
        LEFT JOIN events e ON tu.event_id = e.id
        ORDER BY tu.event_id
    """)
    all_rows = cursor.fetchall()

    groups = {}
    for row in all_rows:
        agent = row["agent"]
        model = row["model"]
        input_tokens = row["input_tokens"]
        output_tokens = row["output_tokens"]
        total_tokens = row["total_tokens"]
        cached_tokens = row["cached_tokens"]
        event_time = row["event_time"]

        key = (agent, model, input_tokens, output_tokens, total_tokens, cached_tokens)
        if key not in groups:
            groups[key] = {
                "agent": agent,
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
                "cached_tokens": cached_tokens,
                "event_ids": [],
                "event_times": [],
            }
        groups[key]["event_ids"].append(row["event_id"])
        if event_time:
            groups[key]["event_times"].append(event_time)

    inserted = 0
    skipped_existing = 0

    for key, group in groups.items():
        agent = group["agent"]
        model = group["model"]
        input_tokens = group["input_tokens"]
        output_tokens = group["output_tokens"]
        total_tokens = group["total_tokens"]
        cached_tokens = group["cached_tokens"]
        event_ids = sorted(group["event_ids"])
        event_times = sorted(group["event_times"])

        request_hash = make_request_hash(
            agent, model, input_tokens, output_tokens, total_tokens, cached_tokens
        )

        if agent == "codex":
            strategy = "codex_rollout_dedup"
        else:
            strategy = "log_event_dedup"

        first_event_id = event_ids[0]
        last_event_id = event_ids[-1]
        event_count = len(event_ids)
        event_time = event_times[-1] if event_times else None
        raw_event_ids = json.dumps(event_ids, ensure_ascii=False)

        try:
            cursor.execute(
                """INSERT OR IGNORE INTO token_usage_agg 
                   (agent, model, request_hash, first_event_id, last_event_id, 
                    event_count, input_tokens, output_tokens, total_tokens, 
                    cached_tokens, event_time, source_strategy, raw_event_ids)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    agent, model, request_hash, first_event_id, last_event_id,
                    event_count, input_tokens, output_tokens, total_tokens,
                    cached_tokens, event_time, strategy, raw_event_ids,
                )
            )
            if cursor.rowcount > 0:
                inserted += 1
            else:
                skipped_existing += 1
        except sqlite3.IntegrityError:
            skipped_existing += 1

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM token_usage_agg")
    total_in_agg = cursor.fetchone()[0]

    cursor.execute("SELECT agent, COUNT(*), SUM(event_count), SUM(total_tokens) FROM token_usage_agg GROUP BY agent")
    by_agent = cursor.fetchall()

    cursor.execute("SELECT SUM(input_tokens), SUM(output_tokens), SUM(total_tokens), SUM(cached_tokens) FROM token_usage_agg")
    agg_row = cursor.fetchone()
    total_in = agg_row[0] or 0
    total_out = agg_row[1] or 0
    total_all = agg_row[2] or 0
    total_cached = agg_row[3] or 0

    conn.close()

    print(f"Unique request groups: {len(groups)}")
    print(f"Inserted into agg table: {inserted}")
    print(f"Skipped (existing): {skipped_existing}")
    print(f"Total in token_usage_agg: {total_in_agg}")
    print()
    print(f"Aggregate totals:")
    print(f"  input_tokens:  {total_in:,}")
    print(f"  output_tokens: {total_out:,}")
    print(f"  total_tokens:  {total_all:,}")
    print(f"  cached_tokens: {total_cached:,}")
    print(f"  cache hit rate: {total_cached/total_in*100:.1f}%" if total_in > 0 else "  cache hit rate: N/A")
    print()
    print(f"By agent:")
    for row in by_agent:
        print(f"  {row[0]}: unique_requests={row[1]} total_events={row[2]} total_tokens={row[3]:,}")

if __name__ == "__main__":
    aggregate_token_usage()
