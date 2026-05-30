#!/usr/bin/env python3
"""Claude Code 完整数据解析器。

扫描 ~/.claude/projects/*/ 下所有 JSONL 文件（含 subagents），
使用 tiktoken cl100k_base 编码器精确计算 token 数。
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import tiktoken

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "database" / "runtime_telemetry.db"
PROJECTS_DIR = Path.home() / ".claude" / "projects"

_enc = tiktoken.get_encoding("cl100k_base")


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def count_tokens(text: str) -> int:
    if not text:
        return 0
    return len(_enc.encode(text))


def collect_entries(project_dir: Path) -> list[dict]:
    """递归读取 project 目录下所有 JSONL 文件（含 subagents/*.jsonl）。"""
    entries = []
    for f in sorted(project_dir.rglob("*.jsonl")):
        with open(f, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return entries


def extract_message_content(msg: dict) -> tuple[str, int, dict]:
    """从一条 message 中提取文本内容和精确 token 计数。"""
    content = msg.get("content", "")
    role = msg.get("role", "")

    if isinstance(content, str):
        return "text", count_tokens(content), {"role": role, "chars": len(content)}

    if not isinstance(content, list):
        return "empty", 0, {}

    results = {"role": role, "blocks": []}
    total_tokens = 0
    content_types = []

    for block in content:
        if not isinstance(block, dict):
            continue
        bt = block.get("type", "")
        if bt == "text":
            txt = block.get("text", "") or ""
            tok = count_tokens(txt)
            total_tokens += tok
            content_types.append("text")
            results["blocks"].append({"type": "text", "chars": len(txt), "tokens": tok})
        elif bt == "tool_use":
            name = block.get("name", "unknown")
            inp = block.get("input", {})
            inp_str = json.dumps(inp, ensure_ascii=False) if inp else ""
            tok = count_tokens(inp_str) + 20
            total_tokens += tok
            content_types.append("tool_use")
            results["blocks"].append({"type": "tool_use", "name": name, "tokens": tok})
        elif bt == "tool_result":
            result_content = block.get("content", "")
            if isinstance(result_content, list):
                result_str = ""
                for rc in result_content:
                    if isinstance(rc, dict) and rc.get("type") == "text":
                        result_str += rc.get("text", "")
                tok = count_tokens(result_str)
            elif isinstance(result_content, str):
                tok = count_tokens(result_content)
            else:
                tok = 0
            total_tokens += tok
            content_types.append("tool_result")
            results["blocks"].append({"type": "tool_result", "tokens": tok})
        elif bt == "thinking":
            thinking_text = block.get("thinking", "") or ""
            tok = count_tokens(thinking_text)
            total_tokens += tok
            content_types.append("thinking")
            results["blocks"].append({"type": "thinking", "chars": len(thinking_text), "tokens": tok})
        else:
            content_types.append(bt)

    type_label = "+".join(content_types) if content_types else "unknown"
    return type_label, total_tokens, results


def init_db(conn):
    conn.execute("DROP TABLE IF EXISTS claude_sessions")
    conn.execute(
        """CREATE TABLE claude_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT UNIQUE,
            project TEXT,
            message_count INTEGER,
            user_input_tokens INTEGER,
            assistant_text_tokens INTEGER,
            thinking_tokens INTEGER,
            tool_use_tokens INTEGER,
            tool_result_tokens INTEGER,
            total_tokens INTEGER,
            first_ts TEXT,
            last_ts TEXT,
            ingested_at TEXT
        )"""
    )

    conn.execute("DELETE FROM events WHERE agent = 'claude_code'")
    conn.execute("DELETE FROM token_usage WHERE agent = 'claude_code'")
    conn.execute("DELETE FROM token_usage_agg WHERE agent = 'claude_code'")
    conn.execute("DELETE FROM daily_usage_summary WHERE agent = 'claude_code'")
    conn.commit()


def ingest(conn):
    init_db(conn)
    now = now_iso()

    if not PROJECTS_DIR.exists():
        print("无 ~/.claude/projects 目录")
        return 0, 0, 0

    all_sessions = defaultdict(
        lambda: {
            "project": "",
            "user_input": 0,
            "assistant_text": 0,
            "thinking": 0,
            "tool_use": 0,
            "tool_result": 0,
            "first_ts": None,
            "last_ts": None,
            "entry_count": 0,
        }
    )

    total_projects = 0
    for project_dir in sorted(PROJECTS_DIR.iterdir()):
        if not project_dir.is_dir():
            continue
        total_projects += 1
        entries = collect_entries(project_dir)
        for entry in entries:
            msg = entry.get("message", {})
            sid = entry.get("sessionId", "") or msg.get("session_id", "")

            if not sid:
                continue

            ts = entry.get("timestamp", 0)
            ses = all_sessions[sid]

            if not ses["project"]:
                ses["project"] = entry.get("cwd", "") or project_dir.name

            if ts:
                ts_int = int(ts) if isinstance(ts, (int, str)) and str(ts).isdigit() else 0
                if ts_int:
                    if ses["first_ts"] is None or ts_int < ses["first_ts"]:
                        ses["first_ts"] = ts_int
                    if ses["last_ts"] is None or ts_int > ses["last_ts"]:
                        ses["last_ts"] = ts_int

            ses["entry_count"] += 1

            if isinstance(msg, dict):
                ct, tok, _ = extract_message_content(msg)
                role = msg.get("role", "")

                if role == "user":
                    if "tool_result" in ct:
                        ses["tool_result"] += tok
                    else:
                        ses["user_input"] += tok
                elif role == "assistant":
                    if "thinking" in ct:
                        ses["thinking"] += tok
                    if "text" in ct:
                        ses["assistant_text"] += tok
                    if "tool_use" in ct:
                        ses["tool_use"] += tok

    total_sessions = 0
    total_tokens_all = 0
    total_events = 0

    for sid, ses in sorted(all_sessions.items()):
        if not ses["entry_count"]:
            continue

        total_tok = ses["user_input"] + ses["assistant_text"] + ses["thinking"] + ses["tool_use"] + ses["tool_result"]

        conn.execute(
            """INSERT OR REPLACE INTO claude_sessions
               (session_id, project, message_count,
                user_input_tokens, assistant_text_tokens, thinking_tokens,
                tool_use_tokens, tool_result_tokens, total_tokens,
                first_ts, last_ts, ingested_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                sid,
                ses["project"],
                ses["entry_count"],
                ses["user_input"],
                ses["assistant_text"],
                ses["thinking"],
                ses["tool_use"],
                ses["tool_result"],
                total_tok,
                ses["first_ts"],
                ses["last_ts"],
                now,
            ),
        )

        conn.execute(
            """INSERT INTO events (event_time, ingest_time, agent, log_file,
               normalized_type, signal_score, matched_keywords, raw_json)
               VALUES (?, ?, 'claude_code', 'project_jsonl',
               'token_usage', 0.9, ?, ?)""",
            (
                now,
                now,
                f"session:{sid}",
                json.dumps(
                    {
                        "session_id": sid,
                        "total_tokens": total_tok,
                        "thinking": ses["thinking"],
                        "tool_result": ses["tool_result"],
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        event_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        conn.execute(
            """INSERT OR IGNORE INTO token_usage
               (event_id, agent, model, input_tokens, output_tokens, total_tokens)
               VALUES (?, 'claude_code', 'claude', ?, ?, ?)""",
            (event_id, ses["user_input"] + ses["tool_result"], ses["assistant_text"] + ses["thinking"], total_tok),
        )

        total_events += 1
        total_sessions += 1
        total_tokens_all += total_tok

    conn.commit()

    if total_events > 0:
        conn.execute(
            """INSERT OR REPLACE INTO token_usage_agg
               (agent, model, request_hash, event_count,
                input_tokens, output_tokens, total_tokens,
                cached_tokens, event_time, source_strategy)
               SELECT 'claude_code', 'claude', 'claude_all',
                      COUNT(*),
                      SUM(user_input_tokens + tool_result_tokens),
                      SUM(assistant_text_tokens + thinking_tokens),
                      SUM(total_tokens), 0, ?, 'claude_project_parse'
               FROM claude_sessions""",
            (now,),
        )

        today = datetime.now().strftime("%Y-%m-%d")
        conn.execute(
            """INSERT OR REPLACE INTO daily_usage_summary
               (date, agent, model, request_count, input_tokens, output_tokens,
                total_tokens, cached_tokens, retry_events, llm_call_events)
               SELECT ?, 'claude_code', 'claude',
                      COUNT(*),
                      SUM(user_input_tokens + tool_result_tokens),
                      SUM(assistant_text_tokens + thinking_tokens),
                      SUM(total_tokens), 0, 0, 0
               FROM claude_sessions""",
            (today,),
        )

    conn.commit()
    return total_events, total_tokens_all, len(all_sessions)


def main():
    conn = sqlite3.connect(str(DB_PATH))
    try:
        events, tokens, sessions = ingest(conn)
        project_count = len([d for d in PROJECTS_DIR.iterdir() if d.is_dir()]) if PROJECTS_DIR.exists() else 0
        print(f"Claude Code: 扫描 {project_count} 个项目, {sessions} 个会话")
        print(f"  事件数: {events}, 精确 Token: {tokens:,}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
