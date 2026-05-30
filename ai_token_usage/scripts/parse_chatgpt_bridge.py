import json
import re
import sqlite3
import hashlib
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"
BRIDGE_LOGS_DIR = ROOT / "bridge_logs"

BRIDGE_SCAN_PATHS = [
    Path.home() / "Desktop" / "ai 自动化",
    Path.home() / "Desktop" / "Ai token使用监测",
    Path.home() / "Desktop" / "test" / "自动化脚本",
    Path.home() / "Desktop" / "激光" / "自动化运行",
    Path.home() / "Desktop" / "test",
    Path.home() / "Desktop" / "激光",
    Path.home() / "Desktop" / "ai_self_iteration",
]

BRIDGE_EXTENSIONS = {".jsonl", ".json", ".log", ".txt", ".md"}

BRIDGE_EXCLUDE_DIRS = {
    ".venv", "node_modules", ".git", "__pycache__",
    "database", "telemetry", ".trae", ".vscode",
    "bridge_logs",
}

BRIDGE_EXCLUDE_PATTERNS = [
    "process_snapshot",
    "coverage_audit",
    "normalization_summary",
    "noise_events",
    "normalized_events",
    "log_scan_state",
    "log_events",
    "parity_guide",
    "parity_spec",
    "design-",
    "task_completion",
    "copilot-instructions",
    "agents.md",
    ".vscode/",
]

BRIDGE_KEYWORDS = [
    "chatgpt", "gpt-4", "gpt-3.5", "gpt-4o",
    "clipboard", "response", "prompt", "reply",
    "copied", "paste", "bridge", "watcher", "cycle",
]

STRONG_BRIDGE_KEYWORDS = [
    "chatgpt", "gpt-4", "gpt-3.5", "gpt-4o",
    "clipboard", "bridge", "watcher",
]

BRIDGE_KEYWORD_RE = re.compile(
    "|".join(re.escape(k) for k in BRIDGE_KEYWORDS),
    re.IGNORECASE,
)

STRONG_BRIDGE_KEYWORD_RE = re.compile(
    "|".join(re.escape(k) for k in STRONG_BRIDGE_KEYWORDS),
    re.IGNORECASE,
)

ESTIMATE_CHAR_TO_TOKEN = 3.5

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS chatgpt_bridge_usage (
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


def init_bridge_table():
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


def discover_bridge_files():
    found = []
    for base in BRIDGE_SCAN_PATHS:
        if not base.exists():
            continue
        for ext in BRIDGE_EXTENSIONS:
            for f in base.rglob(f"*{ext}"):
                if not f.is_file():
                    continue
                if any(excl in f.parts for excl in BRIDGE_EXCLUDE_DIRS):
                    continue
                if any(pat in f.name.lower() for pat in BRIDGE_EXCLUDE_PATTERNS):
                    continue
                found.append(f)
    return found


def file_has_bridge_keywords(filepath):
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(50000)
        has_weak = bool(BRIDGE_KEYWORD_RE.search(content))
        has_strong = bool(STRONG_BRIDGE_KEYWORD_RE.search(content))
        if has_strong:
            lower = content.lower()
            is_documentation = any(
                kw in lower for kw in [
                    "# ", "## ", "### ", "documentation", "guide", "spec",
                    "design document", "architecture", "overview",
                ]
            )
            if is_documentation and not any(
                kw in lower for kw in [
                    "bridge:", "clipboard:", "watcher:", "cycle:",
                    "chatgpt api", "chatgpt session", "gpt-4 response",
                ]
            ):
                return False
            return True
        if has_weak:
            lower = content.lower()
            has_prompt_response_pair = (
                any(kw in lower for kw in ["prompt:", "user:"]) and
                any(kw in lower for kw in ["response:", "assistant:", "reply:"])
            )
            if has_prompt_response_pair:
                return True
            weak_mentions = len(BRIDGE_KEYWORD_RE.findall(content))
            strong_mentions = len(STRONG_BRIDGE_KEYWORD_RE.findall(content))
            if strong_mentions >= 3 or weak_mentions >= 10:
                return True
        return False
    except OSError:
        return False


def extract_text_block(data, keys):
    for key in keys:
        if isinstance(data, dict):
            val = data.get(key, "")
            if isinstance(val, str) and val.strip():
                return val
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    val = item.get(key, "")
                    if isinstance(val, str) and val.strip():
                        return val
    return ""


def parse_json_file(filepath):
    events = []
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return events

    if not BRIDGE_KEYWORD_RE.search(content):
        return events

    data_items = []
    if filepath.suffix == ".jsonl":
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data_items.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    else:
        try:
            parsed = json.loads(content)
            if isinstance(parsed, list):
                data_items = parsed
            elif isinstance(parsed, dict):
                data_items = [parsed]
        except json.JSONDecodeError:
            pass

    for data in data_items:
        prompt = extract_text_block(data, [
            "prompt", "input", "user_message", "user", "query",
            "question", "message", "content", "text",
        ])
        response = extract_text_block(data, [
            "response", "output", "reply", "assistant",
            "assistant_message", "answer", "result",
        ])

        prompt_chars = len(prompt)
        response_chars = len(response)

        if prompt_chars == 0 and response_chars == 0:
            raw = json.dumps(data, ensure_ascii=False, default=str)[:500]
            prompt_chars = len(raw)
            response_chars = 0

        input_tokens = try_tiktoken(prompt) if prompt else 0
        output_tokens = try_tiktoken(response) if response else 0
        total_tokens = input_tokens + output_tokens

        if total_tokens == 0:
            total_chars = prompt_chars + response_chars
            total_tokens = estimate_tokens(" " * total_chars) if total_chars > 0 else 0

        retry_count = 0
        continue_count = 0
        if isinstance(data, dict):
            retry_count = data.get("retry_count", data.get("retries", 0))
            continue_count = data.get("continue_count", data.get("continues", 0))
            if "retry" in str(data).lower():
                retry_match = re.search(r'"?retr(?:y|ies)"?\s*[:=]\s*(\d+)', str(data))
                if retry_match:
                    retry_count = int(retry_match.group(1))

        session_id = data.get("session_id", data.get("conversation_id", filepath.stem))
        source_agent = data.get("agent", data.get("model", "chatgpt_bridge"))

        events.append({
            "source_file": str(filepath),
            "session_id": str(session_id),
            "source_agent": str(source_agent),
            "prompt_chars": prompt_chars,
            "response_chars": response_chars,
            "estimated_input_tokens": input_tokens,
            "estimated_output_tokens": output_tokens,
            "estimated_total_tokens": total_tokens,
            "retry_count": retry_count,
            "continue_count": continue_count,
            "raw_text": (prompt + "\n---\n" + response)[:1000],
        })

    return events


def parse_log_or_text_file(filepath):
    events = []
    try:
        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
    except OSError:
        return events

    current_prompt = []
    current_response = []
    in_prompt = False
    in_response = False
    session_id = filepath.stem
    retry_count = 0
    continue_count = 0

    def flush_block():
        nonlocal retry_count, continue_count
        if not current_prompt and not current_response:
            return
        p_text = "\n".join(current_prompt)
        r_text = "\n".join(current_response)
        p_chars = len(p_text)
        r_chars = len(r_text)
        if p_chars > 10 or r_chars > 10:
            in_tokens = try_tiktoken(p_text) if p_text else 0
            out_tokens = try_tiktoken(r_text) if r_text else 0
            events.append({
                "source_file": str(filepath),
                "session_id": session_id,
                "source_agent": "chatgpt_bridge",
                "prompt_chars": p_chars,
                "response_chars": r_chars,
                "estimated_input_tokens": in_tokens,
                "estimated_output_tokens": out_tokens,
                "estimated_total_tokens": in_tokens + out_tokens,
                "retry_count": retry_count,
                "continue_count": continue_count,
                "raw_text": (p_text + "\n---\n" + r_text)[:1000],
            })

    for line in lines:
        line_stripped = line.strip()
        if not line_stripped:
            continue

        lower = line_stripped.lower()

        if any(kw in lower for kw in ["prompt:", "user:", "input:", "query:", "question:"]):
            flush_block()
            current_prompt = []
            current_response = []
            in_prompt = True
            in_response = False
            content_after = line_stripped.split(":", 1)[-1].strip()
            if content_after:
                current_prompt.append(content_after)
        elif any(kw in lower for kw in ["response:", "output:", "reply:", "assistant:", "answer:"]):
            in_prompt = False
            in_response = True
            content_after = line_stripped.split(":", 1)[-1].strip()
            if content_after:
                current_response.append(content_after)
        elif in_prompt:
            current_prompt.append(line_stripped)
        elif in_response:
            current_response.append(line_stripped)

        if "retry" in lower:
            m = re.search(r'retr(?:y|ies)\s*[:=]?\s*(\d+)', lower)
            if m:
                retry_count = int(m.group(1))
            else:
                retry_count += 1

        if "continue" in lower:
            continue_count += 1

    flush_block()

    if not events and BRIDGE_KEYWORD_RE.search("\n".join(lines[:200])):
        content = "\n".join(lines[-200:])
        chars = len(content)
        if chars > 50:
            events.append({
                "source_file": str(filepath),
                "session_id": session_id,
                "source_agent": "chatgpt_bridge",
                "prompt_chars": chars,
                "response_chars": 0,
                "estimated_input_tokens": 0,
                "estimated_output_tokens": 0,
                "estimated_total_tokens": estimate_tokens(" " * chars),
                "retry_count": retry_count,
                "continue_count": continue_count,
                "raw_text": content[:1000],
            })

    return events


def parse_bridge_logs():
    events = []
    if not BRIDGE_LOGS_DIR.exists():
        return events

    jsonl_files = list(BRIDGE_LOGS_DIR.glob("*.jsonl"))
    if not jsonl_files:
        return events

    for jsonl_file in jsonl_files:
        try:
            with open(jsonl_file, "r", encoding="utf-8") as f:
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
                    session_id = entry.get("session_id", jsonl_file.stem)
                    event_time = entry.get("event_time", "")

                    prompt_chars = chars if role == "prompt" else 0
                    response_chars = chars if role == "response" else 0
                    input_tokens = est_tokens if role == "prompt" else 0
                    output_tokens = est_tokens if role == "response" else 0

                    events.append({
                        "source_file": str(jsonl_file),
                        "session_id": session_id,
                        "source_agent": entry.get("source_agent", "chatgpt_bridge"),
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
            continue

    return events


def compute_request_hash(event):
    raw = f"chatgpt_bridge|{event['session_id']}|{event['prompt_chars']}|{event['response_chars']}|{event['source_file']}"
    return hashlib.sha256(raw.encode()).hexdigest()


def ingest_bridge_data():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        print("Run scripts/init_db.py first.")
        return

    init_bridge_table()

    all_events = []

    bridge_log_events = parse_bridge_logs()
    if bridge_log_events:
        all_events.extend(bridge_log_events)
        print(f"Parsed {len(bridge_log_events)} events from bridge_logs/")

    all_files = discover_bridge_files()
    print(f"Scanned {len(all_files)} candidate files across {len(BRIDGE_SCAN_PATHS)} paths")

    bridge_files = []
    for f in all_files:
        if file_has_bridge_keywords(f):
            bridge_files.append(f)

    print(f"Found {len(bridge_files)} files with bridge keywords")

    for f in bridge_files:
        if f.suffix in (".json", ".jsonl"):
            all_events.extend(parse_json_file(f))
        elif f.suffix in (".log", ".txt", ".md"):
            all_events.extend(parse_log_or_text_file(f))

    print(f"Total bridge events: {len(all_events)}")

    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()

    inserted_bridge = 0
    inserted_events = 0
    inserted_tokens = 0

    for event in all_events:
        event_time = event.get("event_time") or now
        cursor.execute(
            """INSERT INTO chatgpt_bridge_usage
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

        raw_line = (
            f"chatgpt bridge: in={input_tokens} out={output_tokens} "
            f"total={total_tokens} retries={event['retry_count']} "
            f"continues={event['continue_count']}"
        )

        cursor.execute(
            """INSERT INTO events
               (event_time, ingest_time, agent, log_file, normalized_type,
                signal_score, matched_keywords, raw_line, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event_time, now, "chatgpt", event["source_file"], "token_usage",
                0.6, json.dumps(["bridge", "chatgpt", "estimated"], ensure_ascii=False),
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
                    event_id, "chatgpt", event["source_agent"],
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
               VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 'chatgpt_bridge_estimate', ?)""",
            (
                "chatgpt", event["source_agent"], request_hash,
                event_id, event_id,
                input_tokens, output_tokens, total_tokens, 0,
                now, json.dumps([event_id], ensure_ascii=False),
            )
        )

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM chatgpt_bridge_usage")
    total_bridge = cursor.fetchone()[0]

    cursor.execute("SELECT SUM(estimated_input_tokens), SUM(estimated_output_tokens), SUM(estimated_total_tokens) FROM chatgpt_bridge_usage")
    row = cursor.fetchone()
    total_in = row[0] or 0
    total_out = row[1] or 0
    total_all = row[2] or 0

    cursor.execute("SELECT SUM(retry_count), SUM(continue_count) FROM chatgpt_bridge_usage")
    retry_row = cursor.fetchone()
    total_retries = retry_row[0] or 0
    total_continues = retry_row[1] or 0

    cursor.execute("SELECT COUNT(*) FROM events WHERE agent = 'chatgpt'")
    chatgpt_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage WHERE agent = 'chatgpt'")
    chatgpt_tokens = cursor.fetchone()[0]

    conn.close()

    print()
    print("=" * 60)
    print("ChatGPT Bridge Ingestion Report")
    print("=" * 60)
    print(f"Files scanned: {len(all_files)}")
    print(f"Files with bridge keywords: {len(bridge_files)}")
    print(f"Bridge events parsed: {len(all_events)}")
    print(f"Inserted into chatgpt_bridge_usage: {inserted_bridge}")
    print(f"Inserted into events: {inserted_events}")
    print(f"Inserted into token_usage: {inserted_tokens}")
    print()
    print(f"Total chatgpt_bridge_usage rows: {total_bridge}")
    print(f"Estimated input tokens: {total_in:,}")
    print(f"Estimated output tokens: {total_out:,}")
    print(f"Estimated total tokens: {total_all:,}")
    print(f"Retry count: {total_retries}")
    print(f"Continue count: {total_continues}")
    print()
    print(f"Events table (chatgpt): {chatgpt_events}")
    print(f"Token usage table (chatgpt): {chatgpt_tokens}")
    print()

    if all_events:
        print("Parsed events:")
        for i, e in enumerate(all_events[:10], 1):
            print(f"  [{i}] {e['source_file']}")
            print(f"      session={e['session_id']} in={e['estimated_input_tokens']} out={e['estimated_output_tokens']} total={e['estimated_total_tokens']}")
            print(f"      prompt_chars={e['prompt_chars']} response_chars={e['response_chars']} retries={e['retry_count']} continues={e['continue_count']}")
        if len(all_events) > 10:
            print(f"  ... and {len(all_events) - 10} more events")

    return total_bridge


if __name__ == "__main__":
    ingest_bridge_data()
