#!/usr/bin/env python3
"""本地终端仪表盘 — Token 用量可视化。

替代 Streamlit web UI，纯终端运行，无需浏览器。
依赖: rich, sqlite3 (标准库)
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import io

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.live import Live
from rich.text import Text
from rich import box

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "database" / "runtime_telemetry.db"


def connect():
    return sqlite3.connect(str(DB_PATH))


# ============================================================
#  数据查询
# ============================================================

def query_agent_summary(conn, days: int = 30):
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    cur = conn.execute(
        """SELECT agent,
                  COUNT(*) as requests,
                  SUM(total_tokens) as total_tok,
                  SUM(input_tokens) as input_tok,
                  SUM(output_tokens) as output_tok,
                  SUM(cached_tokens) as cached_tok,
                  ROUND(AVG(total_tokens), 0) as avg_tok,
                  MAX(total_tokens) as max_tok
           FROM token_usage_agg
           WHERE event_time >= ?
           GROUP BY agent ORDER BY total_tok DESC""",
        (cutoff,),
    )
    return cur.fetchall()


def query_daily_trend(conn, days: int = 14):
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    cur = conn.execute(
        """SELECT date, SUM(total_tokens), SUM(input_tokens), SUM(output_tokens),
                  COUNT(*), SUM(retry_events)
           FROM daily_usage_summary WHERE date >= ?
           GROUP BY date ORDER BY date ASC""",
        (cutoff,),
    )
    return cur.fetchall()


def query_anomalies(conn, days: int = 14):
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    cur = conn.execute(
        """SELECT date, agent, anomaly_type, severity, message
           FROM anomaly_events WHERE date >= ?
           ORDER BY date DESC, severity DESC""",
        (cutoff,),
    )
    return cur.fetchall()


def query_top_requests(conn, limit: int = 10):
    cur = conn.execute(
        """SELECT agent, model, total_tokens, input_tokens, output_tokens,
                  cached_tokens, event_time
           FROM token_usage_agg
           ORDER BY total_tokens DESC LIMIT ?""",
        (limit,),
    )
    return cur.fetchall()


def query_coverage(conn):
    cur = conn.execute(
        """SELECT agent, COUNT(DISTINCT event_id) as events,
                  SUM(total_tokens) as tokens
           FROM token_usage_agg GROUP BY agent"""
    )
    return cur.fetchall()


def query_totals(conn):
    cur = conn.execute("SELECT COUNT(*), SUM(total_tokens), SUM(cached_tokens) FROM token_usage_agg")
    return cur.fetchone()


def query_retry_stats(conn, days: int = 14):
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    cur = conn.execute(
        """SELECT agent, SUM(retry_events) FROM daily_usage_summary
           WHERE date >= ? GROUP BY agent ORDER BY SUM(retry_events) DESC""",
        (cutoff,),
    )
    return cur.fetchall()


# ============================================================
#  渲染函数
# ============================================================

def fmt_tokens(n: int | float | None) -> str:
    if n is None:
        return "—"
    n = int(n)
    if abs(n) >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if abs(n) >= 1_000:
        return f"{n/1_000:,.0f}K"
    return str(n)


def fmt_pct(part, total) -> str:
    if not total:
        return "0%"
    return f"{part / total * 100:.0f}%"


def render_header(conn) -> Panel:
    total_req, total_tok, cached = query_totals(conn)
    if not total_tok:
        total_tok = 0
    cache_rate = fmt_pct(cached, total_tok)

    text = Text()
    text.append("AI Token 用量监测", style="bold white")
    text.append(f"    请求 {total_req:,}    ", style="cyan")
    text.append(f"Token {fmt_tokens(total_tok)}    ", style="yellow")
    text.append(f"缓存命中 {cache_rate}", style="green")
    return Panel(text, box=box.HEAVY, border_style="blue")


def render_agent_table(conn) -> Table:
    table = Table(title="Agent Token 分布（30 天）", box=box.ROUNDED, header_style="bold cyan")
    table.add_column("Agent", style="bold")
    table.add_column("请求数", justify="right")
    table.add_column("总 Token", justify="right", style="yellow")
    table.add_column("输入", justify="right")
    table.add_column("输出", justify="right")
    table.add_column("缓存", justify="right", style="green")
    table.add_column("平均/请求", justify="right")
    table.add_column("峰值", justify="right", style="red")

    rows = query_agent_summary(conn)
    if not rows:
        table.add_row("(无数据)", "", "", "", "", "", "", "")
        return table

    for r in rows:
        agent, req, total, inp, out, cached, avg, peak = r
        table.add_row(
            agent,
            str(req),
            fmt_tokens(total),
            fmt_tokens(inp),
            fmt_tokens(out),
            fmt_tokens(cached),
            fmt_tokens(avg),
            fmt_tokens(peak),
        )
    return table


def render_daily_table(conn) -> Table:
    table = Table(title="每日趋势（14 天）", box=box.ROUNDED, header_style="bold cyan")
    table.add_column("日期", style="bold")
    table.add_column("总 Token", justify="right", style="yellow")
    table.add_column("输入", justify="right")
    table.add_column("输出", justify="right")
    table.add_column("请求数", justify="right")
    table.add_column("重试", justify="right", style="red")

    rows = query_daily_trend(conn)
    if not rows:
        table.add_row("(无数据)", "", "", "", "", "")
        return table

    for r in rows:
        date, total, inp, out, req, retry = r
        retry_str = str(retry) if retry else "0"
        table.add_row(date, fmt_tokens(total), fmt_tokens(inp), fmt_tokens(out), str(req), retry_str)
    return table


def render_anomaly_table(conn) -> Table:
    table = Table(title="异常事件（14 天）", box=box.ROUNDED, header_style="bold red")
    table.add_column("日期", style="bold")
    table.add_column("Agent")
    table.add_column("类型")
    table.add_column("等级")
    table.add_column("说明")

    rows = query_anomalies(conn)
    if not rows:
        table.add_row("(无异常)", "", "", "", "")
        return table

    severity_style = {"high": "bold red", "medium": "yellow", "low": "dim"}
    for r in rows:
        date, agent, atype, severity, msg = r
        style = severity_style.get(severity, "")
        table.add_row(date, agent, atype, Text(severity, style=style), msg or "")
    return table


def render_top_requests(conn) -> Table:
    table = Table(title="最大请求 TOP 10", box=box.ROUNDED, header_style="bold cyan")
    table.add_column("Agent", style="bold")
    table.add_column("Model")
    table.add_column("总 Token", justify="right", style="yellow")
    table.add_column("输入", justify="right")
    table.add_column("输出", justify="right")
    table.add_column("缓存", justify="right", style="green")

    rows = query_top_requests(conn)
    for r in rows:
        agent, model, total, inp, out, cached, _ts = r
        table.add_row(agent, model or "—", fmt_tokens(total), fmt_tokens(inp), fmt_tokens(out), fmt_tokens(cached))
    return table


def render_retry_table(conn) -> Table:
    table = Table(title="重试统计（14 天）", box=box.ROUNDED, header_style="bold yellow")
    table.add_column("Agent", style="bold")
    table.add_column("重试次数", justify="right", style="red")

    rows = query_retry_stats(conn)
    if not rows:
        table.add_row("(无重试)", "")
        return table

    for agent, retries in rows:
        if retries:
            table.add_row(agent, str(retries))
    return table


# ============================================================
#  主入口
# ============================================================

def run_once():
    console = Console()
    conn = connect()
    try:
        console.print(render_header(conn))
        console.print()
        console.print(render_agent_table(conn))
        console.print()
        console.print(render_daily_table(conn))
        console.print()
        console.print(render_anomaly_table(conn))
        console.print()
        console.print(render_top_requests(conn))
        console.print()
        console.print(render_retry_table(conn))
    finally:
        conn.close()


def run_live(interval: int = 10):
    console = Console()
    with Live(console=console, screen=True, auto_refresh=False) as live:
        while True:
            import io
            buf = io.StringIO()
            c = Console(file=buf, force_terminal=True, width=120)
            conn = connect()
            try:
                c.print(render_header(conn))
                c.print()
                c.print(render_agent_table(conn))
                c.print()
                c.print(render_daily_table(conn))
                c.print()
                c.print(render_anomaly_table(conn))
                c.print()
                c.print(render_top_requests(conn))
                c.print()
                c.print(render_retry_table(conn))
            finally:
                conn.close()
            live.update(Panel(buf.getvalue(), title="AI Token 用量监测仪表盘"))
            live.refresh()
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description="AI Token 用量终端仪表盘")
    parser.add_argument("--live", action="store_true", help="实时刷新模式")
    parser.add_argument("--interval", type=int, default=10, help="刷新间隔（秒，默认 10）")
    args = parser.parse_args()

    if args.live:
        run_live(interval=args.interval)
    else:
        run_once()


if __name__ == "__main__":
    main()
