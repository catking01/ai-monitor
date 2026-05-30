import json
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"

CREATE_TOKEN_USAGE_TABLE = """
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
);
"""

def init_token_usage_table():
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    cursor.execute(CREATE_TOKEN_USAGE_TABLE)
    conn.commit()
    conn.close()

def extract_from_codex_raw_line(raw_line):
    try:
        data = json.loads(raw_line)
    except (json.JSONDecodeError, TypeError):
        return {}

    if not isinstance(data, dict):
        return {}

    result = {}
    event_data = data.get("payload", data)
    if not isinstance(event_data, dict):
        return {}

    info = event_data.get("info") or {}
    if not isinstance(info, dict):
        info = {}

    total_usage = info.get("total_token_usage") or {}
    if not isinstance(total_usage, dict):
        total_usage = {}

    last_usage = info.get("last_token_usage") or {}
    if not isinstance(last_usage, dict):
        last_usage = {}

    usage = total_usage if total_usage else last_usage

    if usage:
        result["input_tokens"] = usage.get("input_tokens")
        result["output_tokens"] = usage.get("output_tokens")
        result["total_tokens"] = usage.get("total_tokens")
        result["cached_tokens"] = usage.get("cached_input_tokens")

    model_ctx = info.get("model_context_window")
    if model_ctx:
        result["model"] = f"context_window:{model_ctx}"

    rate_limits = event_data.get("rate_limits") or {}
    if not isinstance(rate_limits, dict):
        rate_limits = {}

    if rate_limits:
        primary = rate_limits.get("primary") or {}
        if not isinstance(primary, dict):
            primary = {}
        if primary:
            result["rate_limit_remaining"] = primary.get("used_percent")
            resets_at = primary.get("resets_at")
            if resets_at:
                result["rate_limit_reset"] = datetime.fromtimestamp(
                    resets_at, tz=timezone.utc
                ).isoformat()

    return {k: v for k, v in result.items() if v is not None}

def extract_from_trae_log(raw_line):
    result = {}

    token_match = re.search(r"item_token_usage[=:]\s*(\d+)", raw_line)
    if token_match:
        result["total_tokens"] = int(token_match.group(1))

    model_match = re.search(r"source[=:]\s*([\w_]+)", raw_line)
    if model_match:
        result["model"] = model_match.group(1)

    input_match = re.search(r"(?:input|prompt)[_:]tokens[=:]\s*(\d+)", raw_line, re.IGNORECASE)
    if input_match:
        result["input_tokens"] = int(input_match.group(1))

    output_match = re.search(r"(?:output|completion)[_:]tokens[=:]\s*(\d+)", raw_line, re.IGNORECASE)
    if output_match:
        result["output_tokens"] = int(output_match.group(1))

    return result

def extract_from_generic_json(raw_json_str):
    try:
        parsed = json.loads(raw_json_str)
    except (json.JSONDecodeError, TypeError):
        return {}

    extracted = {}
    for key in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens", "model"]:
        val = parsed.get(key)
        if val is not None:
            extracted[key] = val

    if extracted:
        return extracted

    for sub_key in ["payload", "info", "usage", "data", "response"]:
        sub = parsed.get(sub_key)
        if isinstance(sub, dict):
            for key in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens", "model"]:
                val = sub.get(key)
                if val is not None:
                    extracted[key] = val
            if extracted:
                return extracted
    return {}

def extract_token_usage():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        return

    init_token_usage_table()

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        "SELECT id, agent, log_file, raw_line, raw_json FROM events WHERE normalized_type = 'token_usage'"
    )
    token_events = cursor.fetchall()

    inserted = 0
    skipped_no_data = 0
    skipped_duplicate = 0

    codex_file_cache = {}

    for event in token_events:
        event_id = event["id"]
        agent = event["agent"]
        log_file = event["log_file"] or ""
        raw_line = event["raw_line"] or ""
        raw_json_str = event["raw_json"] or ""

        extracted = {}

        if agent == "codex":
            if log_file.endswith(".jsonl") and Path(log_file).exists():
                if log_file not in codex_file_cache:
                    try:
                        with open(log_file, "r", encoding="utf-8") as f:
                            codex_file_cache[log_file] = f.readlines()
                    except OSError:
                        codex_file_cache[log_file] = []

                lines = codex_file_cache.get(log_file, [])
                for file_line in reversed(lines):
                    file_line = file_line.strip()
                    if raw_line[:80] and raw_line[:80] in file_line:
                        extracted = extract_from_codex_raw_line(file_line)
                        break
                    elif "token_count" in file_line:
                        extracted = extract_from_codex_raw_line(file_line)
                        if extracted:
                            break

            if not extracted:
                extracted = extract_from_codex_raw_line(raw_line)

        elif agent == "trae":
            extracted = extract_from_trae_log(raw_line)

        if not extracted:
            extracted = extract_from_generic_json(raw_json_str)

        if not extracted:
            text_matches = {}
            for kw in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens"]:
                pattern = rf'{kw}[=:]\s*(\d+)'
                match = re.search(pattern, raw_line, re.IGNORECASE)
                if match:
                    text_matches[kw] = int(match.group(1))
            if text_matches:
                extracted = text_matches

        if not extracted:
            skipped_no_data += 1
            continue

        model = extracted.get("model")
        input_tokens = extracted.get("input_tokens")
        output_tokens = extracted.get("output_tokens")
        total_tokens = extracted.get("total_tokens")
        cached_tokens = extracted.get("cached_tokens")
        rate_limit_remaining = extracted.get("rate_limit_remaining")
        rate_limit_reset = extracted.get("rate_limit_reset")

        try:
            cursor.execute(
                """INSERT OR IGNORE INTO token_usage 
                   (event_id, agent, model, input_tokens, output_tokens, 
                    total_tokens, cached_tokens, rate_limit_remaining, 
                    rate_limit_reset, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event_id, agent, model, input_tokens, output_tokens,
                    total_tokens, cached_tokens, rate_limit_remaining,
                    rate_limit_reset, raw_json_str,
                )
            )
            if cursor.rowcount > 0:
                inserted += 1
            else:
                skipped_duplicate += 1
        except sqlite3.IntegrityError:
            skipped_duplicate += 1

    conn.commit()

    cursor.execute("SELECT COUNT(*) FROM token_usage")
    total_in_table = cursor.fetchone()[0]

    cursor.execute("SELECT agent, COUNT(*) FROM token_usage GROUP BY agent")
    by_agent = cursor.fetchall()

    cursor.execute("SELECT COUNT(*) FROM token_usage WHERE input_tokens IS NOT NULL OR output_tokens IS NOT NULL")
    with_token_data = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage WHERE total_tokens IS NOT NULL")
    with_total = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage WHERE model IS NOT NULL")
    with_model = cursor.fetchone()[0]

    conn.close()

    print(f"Token events processed: {len(token_events)}")
    print(f"Extracted token data: {inserted}")
    print(f"Skipped (no token data): {skipped_no_data}")
    print(f"Skipped (duplicate): {skipped_duplicate}")
    print(f"Total in token_usage table: {total_in_table}")
    print(f"With input/output tokens: {with_token_data}")
    print(f"With total_tokens: {with_total}")
    print(f"With model info: {with_model}")
    print(f"By agent:")
    for row in by_agent:
        print(f"  {row[0]}: {row[1]}")

if __name__ == "__main__":
    extract_token_usage()
