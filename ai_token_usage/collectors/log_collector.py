import json
import time
import sqlite3
import subprocess
from pathlib import Path
from datetime import datetime, timezone
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "agents.yaml"
OUTPUT_PATH = ROOT / "telemetry" / "log_events.jsonl"
STATE_PATH = ROOT / "telemetry" / ".log_scan_state.json"

HIGH_SIGNAL_KEYWORDS = [
    "token", "tokens", "prompt_tokens", "completion_tokens",
    "usage", "retry", "cost",
]

LOW_SIGNAL_KEYWORDS = [
    "request", "response", "model", "context", "error",
]

NOISE_FILE_PATTERNS = [
    "network", "telemetry", "views", "notebook", "textModelChanges",
    "userDataSync", "remoteTunnelService", "mcp-servers", "messageCenter",
    "editSessions", "terminal", "sharedprocess",
    ".DS_Store",
]

AI_AGENT_FILE_PATTERNS = [
    "ai-agent", "aha", "ckg", "agent", "dynamicConfig",
]

TAIL_LINES = 200
MAX_EVENTS = 5000

def load_agents():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)["agents"]

def load_scan_state():
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}

def save_scan_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")

def resolve_path(raw_path):
    return Path(raw_path).expanduser()

def is_noise_file(filepath):
    name_lower = filepath.name.lower()
    for pattern in NOISE_FILE_PATTERNS:
        if pattern in name_lower:
            return True
    return False

def is_ai_agent_file(filepath):
    name_lower = filepath.name.lower()
    for pattern in AI_AGENT_FILE_PATTERNS:
        if pattern in name_lower:
            return True
    return False

def discover_log_files(agent):
    raw_paths = agent.get("mac_log_paths", [])
    extensions = set(agent.get("log_extensions", [".log", ".jsonl", ".txt"]))
    patterns = agent.get("log_patterns", [])

    found = []
    for raw_path in raw_paths:
        base = resolve_path(raw_path)
        if not base.exists():
            continue
        if base.is_file() and base.suffix.lower() in extensions:
            found.append(base)
            continue
        for ext in extensions:
            for f in base.rglob(f"*{ext}"):
                if f.is_file():
                    found.append(f)
        for pat in patterns:
            if "*" in pat:
                for f in base.rglob(pat):
                    if f.is_file() and f not in found:
                        found.append(f)
            else:
                for f in base.rglob(pat):
                    if f.is_file() and f not in found:
                        found.append(f)

    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found

def read_tail(filepath, n=TAIL_LINES):
    try:
        result = subprocess.run(
            ["tail", "-n", str(n), str(filepath)],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            return result.stdout.splitlines(keepends=True)
    except Exception:
        pass

    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
            return lines[-n:]
    except OSError:
        return []

def scan_file_for_keywords(filepath, agent_name, scan_state):
    file_stat = filepath.stat()
    file_mtime = file_stat.st_mtime
    file_size = file_stat.st_size

    state_key = str(filepath.resolve())
    last_offset = scan_state.get(state_key, {}).get("offset", 0)
    last_mtime = scan_state.get(state_key, {}).get("mtime", 0)

    if file_mtime == last_mtime and file_size == last_offset:
        return []

    if file_mtime > last_mtime:
        lines = read_tail(filepath, TAIL_LINES)
    elif file_size > last_offset:
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                f.seek(last_offset)
                content = f.read()
                lines = content.splitlines(keepends=True)
        except OSError:
            lines = read_tail(filepath, TAIL_LINES)
    else:
        lines = read_tail(filepath, TAIL_LINES)

    scan_state[state_key] = {"mtime": file_mtime, "offset": file_size, "size": file_size}

    events = []
    for line in lines:
        stripped = line.rstrip("\n\r")
        if not stripped:
            continue
        lower_line = stripped.lower()

        high_matches = [kw for kw in HIGH_SIGNAL_KEYWORDS if kw in lower_line]

        if is_ai_agent_file(filepath):
            low_matches = [kw for kw in LOW_SIGNAL_KEYWORDS if kw in lower_line]
            matched = high_matches + low_matches
        else:
            matched = high_matches

        if matched:
            events.append({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "agent": agent_name,
                "log_file": str(filepath),
                "event_type": "keyword_match",
                "matched_keywords": matched,
                "raw_line": stripped[:500],
            })
    return events

def scan_sqlite_logs(agent):
    sqlite_paths = agent.get("sqlite_db", [])
    events = []
    for raw_db in sqlite_paths:
        db_path = resolve_path(raw_db)
        if not db_path.exists():
            continue
        try:
            conn = sqlite3.connect(str(db_path))
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [row[0] for row in cursor.fetchall()]

            for table in tables:
                if table.lower() in ("_sqlx_migrations",):
                    continue
                try:
                    cursor.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT {TAIL_LINES}")
                    rows = cursor.fetchall()
                    col_names = [desc[0] for desc in cursor.description]

                    for row in rows:
                        row_dict = dict(zip(col_names, row))
                        row_text = json.dumps(row_dict, default=str, ensure_ascii=False).lower()

                        matched_high = [kw for kw in HIGH_SIGNAL_KEYWORDS if kw in row_text]
                        matched_low = [kw for kw in LOW_SIGNAL_KEYWORDS if kw in row_text]
                        matched = matched_high + matched_low

                        if matched:
                            events.append({
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                "agent": agent["name"],
                                "log_file": str(db_path),
                                "event_type": "sqlite_match",
                                "matched_keywords": matched,
                                "raw_line": json.dumps(row_dict, default=str, ensure_ascii=False)[:500],
                            })
                except sqlite3.OperationalError:
                    continue
            conn.close()
        except sqlite3.Error:
            continue
    return events

def collect_log_events():
    agents = load_agents()
    scan_state = load_scan_state()
    all_events = []
    files_scanned = 0
    files_with_events = 0

    for agent in agents:
        log_files = discover_log_files(agent)
        agent_events = 0

        for lf in log_files:
            if is_noise_file(lf):
                continue

            events = scan_file_for_keywords(lf, agent["name"], scan_state)
            files_scanned += 1

            if events:
                files_with_events += 1
                agent_events += len(events)
                all_events.extend(events)

        sqlite_events = scan_sqlite_logs(agent)
        agent_events += len(sqlite_events)
        all_events.extend(sqlite_events)

    all_events = all_events[:MAX_EVENTS]

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        for event in all_events:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    save_scan_state(scan_state)

    summary = {}
    for agent in agents:
        count = sum(1 for e in all_events if e["agent"] == agent["name"])
        summary[agent["name"]] = count

    print(json.dumps({
        "timestamp": time.time(),
        "total_events": len(all_events),
        "events_per_agent": summary,
        "files_scanned": files_scanned,
        "files_with_events": files_with_events,
        "output": str(OUTPUT_PATH),
    }, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    collect_log_events()
