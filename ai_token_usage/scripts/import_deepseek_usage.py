#!/usr/bin/env python3
"""导入 DeepSeek 平台导出的 token 用量 CSV 到数据库。

来源：https://platform.deepseek.com/usage → 导出 CSV
格式：amount-YYYY-M.csv（按 token 类型分行的日聚合数据）
"""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "database" / "runtime_telemetry.db"


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def parse_csv(csv_path: str) -> list[dict]:
    """解析 DeepSeek usage CSV，返回按日+模型聚合的用量记录。"""
    daily = {}  # key: (date, model) -> {output, cache_hit, cache_miss, requests}

    with open(csv_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            date = row["utc_date"]
            model = row["model"]
            typ = row["type"]
            amt = int(row["amount"])
            key = (date, model)

            if key not in daily:
                daily[key] = {"output": 0, "cache_hit": 0, "cache_miss": 0, "requests": 0}

            if typ == "output_tokens":
                daily[key]["output"] += amt
            elif typ == "input_cache_hit_tokens":
                daily[key]["cache_hit"] += amt
            elif typ == "input_cache_miss_tokens":
                daily[key]["cache_miss"] += amt
            elif typ == "request_count":
                daily[key]["requests"] += amt

    return [
        {
            "date": date,
            "model": model,
            "input_tokens": v["cache_hit"] + v["cache_miss"],
            "output_tokens": v["output"],
            "total_tokens": v["cache_hit"] + v["cache_miss"] + v["output"],
            "cached_tokens": v["cache_hit"],
            "request_count": v["requests"],
        }
        for (date, model), v in sorted(daily.items())
    ]


def import_data(conn, records: list[dict]):
    now = now_iso()

    # 清除旧的 claude_code 数据
    conn.execute("DELETE FROM events WHERE agent = 'claude_code'")
    conn.execute("DELETE FROM token_usage WHERE agent = 'claude_code'")
    conn.execute("DELETE FROM token_usage_agg WHERE agent = 'claude_code'")
    conn.execute("DELETE FROM daily_usage_summary WHERE agent = 'claude_code'")

    for rec in records:
        # token_usage_agg — 每日聚合
        conn.execute(
            """INSERT OR REPLACE INTO token_usage_agg
               (agent, model, request_hash, event_count,
                input_tokens, output_tokens, total_tokens,
                cached_tokens, event_time, source_strategy)
               VALUES ('claude_code', ?, ?, ?,
                       ?, ?, ?,
                       ?, ?, 'deepseek_billing_csv')""",
            (
                rec["model"],
                f"deepseek_{rec['date']}_{rec['model']}",
                rec["request_count"],
                rec["input_tokens"],
                rec["output_tokens"],
                rec["total_tokens"],
                rec["cached_tokens"],
                rec["date"],
            ),
        )

        # daily_usage_summary
        cached_ratio = round(rec["cached_tokens"] / rec["input_tokens"], 4) if rec["input_tokens"] > 0 else 0.0
        conn.execute(
            """INSERT OR REPLACE INTO daily_usage_summary
               (date, agent, model, request_count, input_tokens, output_tokens,
                total_tokens, cached_tokens, cached_ratio, retry_events, llm_call_events)
               VALUES (?, 'claude_code', ?,
                       ?, ?, ?,
                       ?, ?, ?, 0, 0)""",
            (
                rec["date"],
                rec["model"],
                rec["request_count"],
                rec["input_tokens"],
                rec["output_tokens"],
                rec["total_tokens"],
                rec["cached_tokens"],
                cached_ratio,
            ),
        )

        # events — 每日一个事件
        conn.execute(
            """INSERT INTO events (event_time, ingest_time, agent, log_file,
               normalized_type, signal_score, matched_keywords, raw_json)
               VALUES (?, ?, 'claude_code', 'deepseek_billing_csv',
               'token_usage', 1.0, ?, ?)""",
            (
                rec["date"],
                now,
                f"deepseek:{rec['date']}:{rec['model']}",
                json.dumps(rec, ensure_ascii=False),
            ),
        )
        event_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # token_usage — 每日一条
        conn.execute(
            """INSERT OR IGNORE INTO token_usage
               (event_id, agent, model, input_tokens, output_tokens, total_tokens)
               VALUES (?, 'claude_code', ?, ?, ?, ?)""",
            (event_id, rec["model"], rec["input_tokens"], rec["output_tokens"], rec["total_tokens"]),
        )

    conn.commit()


def main():
    import sys

    if len(sys.argv) < 2:
        csv_path = None
        # 自动找最新的下载
        dl = Path.home() / "Downloads"
        for d in sorted(dl.iterdir(), reverse=True):
            if d.name.startswith("usage_data_") and d.is_dir():
                amount_csv = d / sorted([f.name for f in d.glob("amount-*.csv")])[0] if list(d.glob("amount-*.csv")) else None
                if amount_csv:
                    csv_path = str(amount_csv)
                    break
        if not csv_path:
            print("用法: python import_deepseek_usage.py <amount-YYYY-M.csv>")
            return
    else:
        csv_path = sys.argv[1]

    records = parse_csv(csv_path)
    print(f"解析 {len(records)} 条日聚合记录:")

    total_tok = 0
    for r in records:
        total_tok += r["total_tokens"]
        print(f"  {r['date']} | {r['model']:20s} | "
              f"入:{r['input_tokens']:>12,} 出:{r['output_tokens']:>10,} "
              f"总:{r['total_tokens']:>12,} 缓存:{r['cached_tokens']:>12,} "
              f"请求:{r['request_count']:>5}")

    conn = sqlite3.connect(str(DB_PATH))
    try:
        import_data(conn, records)
        print(f"\n导入完成: {total_tok:,} tokens ({total_tok/1e8:.1f}亿), {sum(r['request_count'] for r in records):,} 请求")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
