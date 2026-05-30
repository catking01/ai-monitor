import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"

CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_time TEXT,
    ingest_time TEXT,
    agent TEXT,
    log_file TEXT,
    normalized_type TEXT,
    signal_score REAL,
    matched_keywords TEXT,
    raw_line TEXT,
    raw_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_agent ON events(agent);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(normalized_type);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(event_time);
"""

def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()

    for statement in CREATE_TABLES.strip().split(";"):
        statement = statement.strip()
        if statement:
            cursor.execute(statement)

    conn.commit()
    conn.close()
    print(f"Database initialized: {DB_PATH}")

if __name__ == "__main__":
    init_db()
