import json
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"
LINGMA_CACHE = Path.home() / ".lingma" / "cache" / "projects"
LINGMA_LOGS = Path.home() / "Library" / "Application Support" / "Lingma" / "logs"

ESTIMATE_CHAR_TO_TOKEN = 3.5

def init_db():
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS token_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER UNIQUE,
            agent TEXT,
            model TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            total_tokens INTEGER,
            cached_tokens INTEGER,
            rate_limit_remaining INTEGER,
            rate_limit_reset TEXT,
            raw_json TEXT,
            FOREIGN KEY(event_id) REFERENCES events(id)
        )
    """)
    cursor.execute("""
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
        )
    """)
    conn.commit()
    conn.close()

def estimate_tokens(text):
    if not text:
        return 0
    return max(1, int(len(text) / ESTIMATE_CHAR_TO_TOKEN))

def parse_conversation_jsonl(filepath):
    project_name = filepath.parts[-3]
    session_id = filepath.stem

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]
    except (json.JSONDecodeError, OSError):
        return []

    events = []
    user_tokens = 0
    assistant_tokens = 0
    tool_calls = 0
    image_refs = 0

    for entry in lines:
        role = entry.get("role", "")
        message = entry.get("message", {})
        content_list = message.get("content", [])

        entry_text = ""
        entry_tool = 0
        entry_image = 0

        for item in content_list:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    entry_text += item.get("text", "")
                elif item.get("type") == "image":
                    entry_image += 1
                elif item.get("type") == "tool_use":
                    entry_tool += 1

        tokens = estimate_tokens(entry_text)

        if role == "user":
            user_tokens += tokens
        elif role == "assistant":
            assistant_tokens += tokens
            tool_calls += entry_tool
            image_refs += entry_image

    total_tokens = user_tokens + assistant_tokens

    events.append({
        "agent": "lingma",
        "model": f"lingma_project:{project_name}",
        "session_id": session_id,
        "project_name": project_name,
        "input_tokens": user_tokens,
        "output_tokens": assistant_tokens,
        "total_tokens": total_tokens,
        "tool_calls": tool_calls,
        "image_refs": image_refs,
        "message_count": len(lines),
        "source": "conversation_history",
        "log_file": str(filepath),
    })

    return events

def parse_quest_log(filepath):
    events = []

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            lines = f.readlines()[-200:]
    except OSError:
        return []

    api_calls = []
    retries = 0

    for line in lines:
        line = line.strip()
        if not line:
            continue

        if "api.call.start" in line:
            match = re.search(r'"methodName":"([^"]+)"', line)
            method = match.group(1) if match else "unknown"
            retry_match = re.search(r'"retryCount":(\d+)', line)
            retry = int(retry_match.group(1)) if retry_match else 0
            api_calls.append({"method": method, "retry": retry, "status": "start"})
            if retry > 0:
                retries += 1

        elif "api.call.success" in line:
            match = re.search(r'"durationMs":(\d+)', line)
            duration = int(match.group(1)) if match else 0
            method_match = re.search(r'"methodName":"([^"]+)"', line)
            method = method_match.group(1) if method_match else "unknown"
            api_calls.append({"method": method, "duration": duration, "status": "success"})

        elif "api.call.error" in line or "[error]" in line.lower():
            api_calls.append({"status": "error"})

    if api_calls:
        events.append({
            "agent": "lingma",
            "model": "quest_mode",
            "session_id": filepath.parent.name,
            "api_call_count": len(api_calls),
            "retry_count": retries,
            "avg_duration": sum(c.get("duration", 0) for c in api_calls if "duration" in c) / max(1, len([c for c in api_calls if "duration" in c])),
            "source": "quest_log",
            "log_file": str(filepath),
        })

    return events

def parse_codex_bridge_log(filepath):
    events = []

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            lines = f.readlines()[-200:]
    except OSError:
        return []

    bridge_active = False
    socket_paths = []

    for line in lines:
        if "Desktop bridge active" in line:
            bridge_active = True
        if "socketPath=" in line:
            match = re.search(r'socketPath="([^"]+)"', line)
            if match:
                socket_paths.append(match.group(1))

    if bridge_active or socket_paths:
        events.append({
            "agent": "lingma",
            "model": "chatgpt_bridge",
            "bridge_active": bridge_active,
            "socket_count": len(socket_paths),
            "source": "codex_bridge_log",
            "log_file": str(filepath),
        })

    return events

def discover_files():
    jsonl_files = []
    quest_files = []
    codex_files = []

    if LINGMA_CACHE.exists():
        for project_dir in LINGMA_CACHE.iterdir():
            conv_dir = project_dir / "conversation-history"
            if conv_dir.is_dir():
                for session_dir in conv_dir.iterdir():
                    if session_dir.is_dir():
                        for f in session_dir.iterdir():
                            if f.suffix == ".jsonl" and f.is_file():
                                jsonl_files.append(f)

    if LINGMA_LOGS.exists():
        for session_dir in LINGMA_LOGS.iterdir():
            if not session_dir.is_dir():
                continue
            for window_dir in session_dir.iterdir():
                if not window_dir.is_dir() or not window_dir.name.startswith("window"):
                    continue
                quest_file = window_dir / "quest.log"
                if quest_file.is_file():
                    quest_files.append(quest_file)
                codex_dir = window_dir / "exthost" / "openai.chatgpt"
                if codex_dir.is_dir():
                    codex_file = codex_dir / "Codex.log"
                    if codex_file.is_file():
                        codex_files.append(codex_file)

    return jsonl_files, quest_files, codex_files

def ingest_lingma_data():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        print("Run scripts/init_db.py first.")
        return

    init_db()

    jsonl_files, quest_files, codex_files = discover_files()
    print(f"Found: {len(jsonl_files)} conversation JSONL, {len(quest_files)} quest logs, {len(codex_files)} codex bridge logs")

    all_events = []

    for f in jsonl_files:
        all_events.extend(parse_conversation_jsonl(f))

    for f in quest_files:
        all_events.extend(parse_quest_log(f))

    for f in codex_files:
        all_events.extend(parse_codex_bridge_log(f))

    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()

    ingested = 0
    now = datetime.now(timezone.utc).isoformat()

    for event in all_events:
        source = event.get("source", "unknown")
        agent = event["agent"]
        model = event.get("model", "unknown")

        if source == "conversation_history":
            input_tokens = event.get("input_tokens", 0)
            output_tokens = event.get("output_tokens", 0)
            total_tokens = event.get("total_tokens", 0)
            log_file = event.get("log_file", "")
            session_id = event.get("session_id", "")

            raw_json = json.dumps({
                "project_name": event.get("project_name"),
                "session_id": session_id,
                "tool_calls": event.get("tool_calls"),
                "image_refs": event.get("image_refs"),
                "message_count": event.get("message_count"),
            }, ensure_ascii=False)

            raw_line = f"lingma conversation: {session_id} in={input_tokens} out={output_tokens} total={total_tokens} msgs={event.get('message_count')}"

            cursor.execute(
                """INSERT INTO events 
                   (event_time, ingest_time, agent, log_file, normalized_type, 
                    signal_score, matched_keywords, raw_line, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    now, now, agent, log_file, "token_usage",
                    0.8, json.dumps(["token", "usage", "conversation"], ensure_ascii=False),
                    raw_line, raw_json,
                )
            )
            event_id = cursor.lastrowid

            try:
                cursor.execute(
                    """INSERT INTO token_usage 
                       (event_id, agent, model, input_tokens, output_tokens, 
                        total_tokens, cached_tokens, raw_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        event_id, agent, model, input_tokens, output_tokens,
                        total_tokens, 0, raw_json,
                    )
                )
                ingested += 1
            except sqlite3.IntegrityError:
                pass

        elif source == "quest_log":
            api_count = event.get("api_call_count", 0)
            retry_count = event.get("retry_count", 0)
            log_file = event.get("log_file", "")

            if retry_count > 0:
                raw_line = f"lingma quest: api={api_count} retry={retry_count}"
                raw_json = json.dumps(event, ensure_ascii=False, default=str)

                cursor.execute(
                    """INSERT INTO events 
                       (event_time, ingest_time, agent, log_file, normalized_type, 
                        signal_score, matched_keywords, raw_line, raw_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        now, now, agent, log_file, "retry_event",
                        0.7, json.dumps(["retry", "api", "quest"], ensure_ascii=False),
                        raw_line, raw_json,
                    )
                )
                ingested += 1

        elif source == "codex_bridge_log":
            bridge_active = event.get("bridge_active", False)
            socket_count = event.get("socket_count", 0)
            log_file = event.get("log_file", "")

            raw_line = f"lingma codex bridge: active={bridge_active} sockets={socket_count}"
            raw_json = json.dumps(event, ensure_ascii=False, default=str)

            cursor.execute(
                """INSERT INTO events 
                   (event_time, ingest_time, agent, log_file, normalized_type, 
                    signal_score, matched_keywords, raw_line, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    now, now, agent, log_file, "llm_call",
                    0.6, json.dumps(["bridge", "codex", "chatgpt"], ensure_ascii=False),
                    raw_line, raw_json,
                )
            )
            ingested += 1

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM events WHERE agent = 'lingma'")
    lingma_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage WHERE agent = 'lingma'")
    lingma_tokens = cursor.fetchone()[0]

    cursor.execute("SELECT SUM(input_tokens), SUM(output_tokens), SUM(total_tokens) FROM token_usage WHERE agent = 'lingma'")
    token_row = cursor.fetchone()
    total_in = token_row[0] or 0
    total_out = token_row[1] or 0
    total_all = token_row[2] or 0

    conn.close()

    print(f"Lingma events ingested: {ingested}")
    print(f"Lingma events in DB: {lingma_events}")
    print(f"Lingma token_usage entries: {lingma_tokens}")
    print(f"Token totals: input={total_in:,} output={total_out:,} total={total_all:,}")

    if jsonl_files:
        print()
        print("Conversation sessions parsed:")
        for e in all_events:
            if e.get("source") == "conversation_history":
                print(f"  {e['project_name']}/{e['session_id']}: {e['message_count']} msgs, {e['input_tokens']:,} in, {e['output_tokens']:,} out, {e['total_tokens']:,} total")

if __name__ == "__main__":
    ingest_lingma_data()
