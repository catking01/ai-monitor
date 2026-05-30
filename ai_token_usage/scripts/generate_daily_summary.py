import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"

CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS daily_usage_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT,
    agent TEXT,
    model TEXT,
    request_count INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    cached_tokens INTEGER,
    cached_ratio REAL,
    retry_events INTEGER,
    llm_call_events INTEGER,
    created_at TEXT,
    UNIQUE(date, agent, model)
);

CREATE TABLE IF NOT EXISTS anomaly_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT,
    agent TEXT,
    model TEXT,
    anomaly_type TEXT,
    severity TEXT,
    metric_value REAL,
    threshold_value REAL,
    message TEXT,
    created_at TEXT
);
"""

CONTEXT_EXPLOSION_THRESHOLD = 200000
TOKEN_SPIKE_HOURLY_THRESHOLD = 500000
RETRY_STORM_COUNT = 5
RETRY_STORM_WINDOW_MINUTES = 10

def init_tables():
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    for statement in CREATE_TABLES.strip().split(";"):
        statement = statement.strip()
        if statement:
            cursor.execute(statement)
    conn.commit()
    conn.close()

def generate_daily_summary():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        return

    init_tables()

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()

    cursor.execute("""
        SELECT 
            substr(e.event_time, 1, 10) as date,
            tu.agent,
            tu.model,
            COUNT(DISTINCT tu.request_hash) as request_count,
            SUM(tu.input_tokens) as input_tokens,
            SUM(tu.output_tokens) as output_tokens,
            SUM(tu.total_tokens) as total_tokens,
            SUM(tu.cached_tokens) as cached_tokens
        FROM token_usage_agg tu
        LEFT JOIN events e ON tu.first_event_id = e.id
        WHERE tu.input_tokens IS NOT NULL OR tu.total_tokens IS NOT NULL
        GROUP BY date, tu.agent, tu.model
    """)
    summary_rows = cursor.fetchall()

    inserted_summaries = 0
    for row in summary_rows:
        date = row["date"]
        agent = row["agent"]
        model = row["model"]
        request_count = row["request_count"]
        input_tokens = row["input_tokens"] or 0
        output_tokens = row["output_tokens"] or 0
        total_tokens = row["total_tokens"] or 0
        cached_tokens = row["cached_tokens"] or 0
        cached_ratio = round(cached_tokens / input_tokens, 4) if input_tokens > 0 else 0.0

        cursor.execute(
            "SELECT COUNT(*) FROM events WHERE normalized_type = 'retry_event' AND agent = ? AND substr(event_time, 1, 10) = ?",
            (agent, date)
        )
        retry_count = cursor.fetchone()[0]

        cursor.execute(
            "SELECT COUNT(*) FROM events WHERE normalized_type = 'llm_call' AND agent = ? AND substr(event_time, 1, 10) = ?",
            (agent, date)
        )
        llm_call_count = cursor.fetchone()[0]

        try:
            cursor.execute(
                """INSERT OR REPLACE INTO daily_usage_summary 
                   (date, agent, model, request_count, input_tokens, output_tokens, 
                    total_tokens, cached_tokens, cached_ratio, retry_events, 
                    llm_call_events, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    date, agent, model, request_count, input_tokens, output_tokens,
                    total_tokens, cached_tokens, cached_ratio, retry_count,
                    llm_call_count, now,
                )
            )
            inserted_summaries += 1
        except sqlite3.IntegrityError:
            pass

    conn.commit()

    print(f"Daily summaries generated: {inserted_summaries}")
    print()
    cursor.execute("SELECT * FROM daily_usage_summary ORDER BY date, agent")
    summaries = cursor.fetchall()
    print("Daily Usage Summary:")
    for s in summaries:
        print(f"  {s['date']} | {s['agent']} | {s['model']}")
        print(f"    requests={s['request_count']} in={s['input_tokens']:,} out={s['output_tokens']:,} total={s['total_tokens']:,}")
        print(f"    cached={s['cached_tokens']:,} ratio={s['cached_ratio']:.1%} retry={s['retry_events']} llm_calls={s['llm_call_events']}")
        print()

    cursor.execute("DELETE FROM anomaly_events")
    conn.commit()

    anomalies = []

    cursor.execute("""
        SELECT date, agent, model, total_tokens, input_tokens, output_tokens, request_count
        FROM daily_usage_summary
    """)
    for row in cursor.fetchall():
        date = row["date"]
        agent = row["agent"]
        model = row["model"]
        total = row["total_tokens"] or 0
        inp = row["input_tokens"] or 0
        out = row["output_tokens"] or 0
        req_count = row["request_count"] or 1

        avg_input = inp / req_count if req_count > 0 else 0

        if avg_input > CONTEXT_EXPLOSION_THRESHOLD:
            anomalies.append({
                "date": date,
                "agent": agent,
                "model": model,
                "anomaly_type": "context_explosion",
                "severity": "high",
                "metric_value": avg_input,
                "threshold_value": CONTEXT_EXPLOSION_THRESHOLD,
                "message": f"Average input tokens per request ({avg_input:,.0f}) exceeds threshold ({CONTEXT_EXPLOSION_THRESHOLD:,})",
            })

    cursor.execute("""
        SELECT substr(event_time, 1, 10) as date, agent, COUNT(*) as cnt
        FROM events
        WHERE normalized_type = 'retry_event'
        GROUP BY date, agent
        HAVING cnt >= ?
    """, (RETRY_STORM_COUNT,))
    for row in cursor.fetchall():
        anomalies.append({
            "date": row["date"],
            "agent": row["agent"],
            "model": "unknown",
            "anomaly_type": "retry_storm",
            "severity": "medium",
            "metric_value": row["cnt"],
            "threshold_value": RETRY_STORM_COUNT,
            "message": f"Retry events ({row['cnt']}) exceed threshold ({RETRY_STORM_COUNT}) in one day",
        })

    cursor.execute("""
        SELECT date, agent, model, total_tokens
        FROM daily_usage_summary
        WHERE total_tokens > ?
    """, (TOKEN_SPIKE_HOURLY_THRESHOLD,))
    for row in cursor.fetchall():
        anomalies.append({
            "date": row["date"],
            "agent": row["agent"],
            "model": row["model"] or "unknown",
            "anomaly_type": "token_spike",
            "severity": "medium",
            "metric_value": row["total_tokens"],
            "threshold_value": TOKEN_SPIKE_HOURLY_THRESHOLD,
            "message": f"Daily total tokens ({row['total_tokens']:,}) exceeds threshold ({TOKEN_SPIKE_HOURLY_THRESHOLD:,})",
        })

    now_iso = datetime.now(timezone.utc).isoformat()
    for a in anomalies:
        cursor.execute(
            """INSERT INTO anomaly_events 
               (date, agent, model, anomaly_type, severity, metric_value, 
                threshold_value, message, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                a["date"], a["agent"], a["model"], a["anomaly_type"],
                a["severity"], a["metric_value"], a["threshold_value"],
                a["message"], now_iso,
            )
        )

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM anomaly_events")
    anomaly_count = cursor.fetchone()[0]

    print(f"Anomalies detected: {anomaly_count}")
    cursor.execute("SELECT * FROM anomaly_events ORDER BY severity, date")
    for row in cursor.fetchall():
        print(f"  [{row['severity'].upper()}] {row['anomaly_type']} | {row['agent']} | {row['message']}")

    conn.close()

if __name__ == "__main__":
    generate_daily_summary()
