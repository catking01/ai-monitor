import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"

def fmt_tokens(n):
    if n is None:
        return "N/A"
    if n >= 1_000_000_000:
        return f"{n/1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n/1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)

def generate_report():
    if not DB_PATH.exists():
        print(f"Database not found: {DB_PATH}")
        print("Run the full pipeline first: init_db -> ingest_events -> extract_token_usage -> aggregate_token_usage -> generate_daily_summary")
        return

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    print("=" * 60)
    print(f"AI Runtime Monitor - Daily Report")
    print(f"Date: {today}")
    print("=" * 60)

    cursor.execute("""
        SELECT SUM(total_tokens), SUM(input_tokens), SUM(output_tokens),
               SUM(request_count), SUM(retry_events), SUM(llm_call_events)
        FROM daily_usage_summary WHERE date = ?
    """, (today,))
    row = cursor.fetchone()
    total_tokens = row[0] or 0
    total_input = row[1] or 0
    total_output = row[2] or 0
    total_requests = row[3] or 0
    total_retries = row[4] or 0
    total_llm_calls = row[5] or 0

    print()
    print(f"Total Tokens:     {fmt_tokens(total_tokens)} ({total_tokens:,})")
    print(f"  Input:          {fmt_tokens(total_input)}")
    print(f"  Output:         {fmt_tokens(total_output)}")
    print(f"Unique Requests:  {total_requests}")
    print(f"Retry Events:     {total_retries}")
    print(f"LLM Call Events:  {total_llm_calls}")

    print()
    print("-" * 60)
    print("Agent Breakdown")
    print("-" * 60)
    print(f"{'Agent':<12} {'Requests':>8} {'Total Tokens':>14} {'Input':>12} {'Output':>10} {'Retry':>6} {'LLM Calls':>9}")
    print("-" * 60)

    cursor.execute("""
        SELECT agent, SUM(request_count) as reqs, SUM(total_tokens) as total,
               SUM(input_tokens) as inp, SUM(output_tokens) as outp,
               SUM(retry_events) as retries, SUM(llm_call_events) as llms
        FROM daily_usage_summary WHERE date = ?
        GROUP BY agent ORDER BY total DESC
    """, (today,))
    for row in cursor.fetchall():
        print(f"{row['agent']:<12} {row['reqs']:>8} {fmt_tokens(row['total']):>14} "
              f"{fmt_tokens(row['inp']):>12} {fmt_tokens(row['outp']):>10} "
              f"{row['retries']:>6} {row['llms']:>9}")

    print()
    print("-" * 60)
    print("Top 5 Largest Requests")
    print("-" * 60)
    print(f"{'Agent':<12} {'Model':<25} {'Input Tokens':>14} {'Output':>10} {'Cached':>10}")
    print("-" * 60)

    cursor.execute("""
        SELECT agent, model, input_tokens, output_tokens, cached_tokens
        FROM token_usage_agg
        WHERE input_tokens IS NOT NULL
        ORDER BY input_tokens DESC LIMIT 5
    """)
    for row in cursor.fetchall():
        print(f"{row['agent']:<12} {str(row['model'])[:25]:<25} "
              f"{fmt_tokens(row['input_tokens']):>14} "
              f"{fmt_tokens(row['output_tokens']):>10} "
              f"{fmt_tokens(row['cached_tokens']):>10}")

    print()
    print("-" * 60)
    print("Anomaly Events")
    print("-" * 60)

    cursor.execute("""
        SELECT severity, anomaly_type, agent, model, metric_value, threshold_value, message
        FROM anomaly_events WHERE date = ?
        ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 END
    """, (today,))
    anomalies = cursor.fetchall()

    if not anomalies:
        print("  No anomalies detected.")
    else:
        for a in anomalies:
            sev_icon = {"high": "[!!]", "medium": "[!]", "low": "[~]"}
            icon = sev_icon.get(a["severity"], "[?]")
            print(f"  {icon} [{a['severity'].upper()}] {a['anomaly_type']} ({a['agent']})")
            print(f"      {a['message']}")

    print()
    print("-" * 60)
    print("Recommendations")
    print("-" * 60)

    cursor.execute("""
        SELECT agent, anomaly_type, metric_value, threshold_value
        FROM anomaly_events WHERE date = ?
    """, (today,))
    anomaly_types = {f"{a['agent']}_{a['anomaly_type']}": a for a in cursor.fetchall()}

    if "codex_context_explosion" in anomaly_types:
        a = anomaly_types["codex_context_explosion"]
        print(f"  [COD] Context Explosion: Codex avg input {fmt_tokens(int(a['metric_value']))} tokens")
        print(f"       Review session prompts for unnecessary file/context inclusion.")
        print(f"       Consider using more targeted @-references.")

    if "trae_retry_storm" in anomaly_types:
        a = anomaly_types["trae_retry_storm"]
        print(f"  [TRA] Retry Storm: Trae had {int(a['metric_value'])} retry events")
        print(f"       Check network stability or API quota.")
        print(f"       Consider reducing concurrent agent requests.")

    if "cursor_retry_storm" in anomaly_types:
        a = anomaly_types["cursor_retry_storm"]
        print(f"  [CUR] Retry Warning: Cursor had {int(a['metric_value'])} retry events")
        print(f"       Monitor for API rate limiting.")

    if "codex_token_spike" in anomaly_types:
        a = anomaly_types["codex_token_spike"]
        print(f"  [COD] Token Spike: {fmt_tokens(int(a['metric_value']))} daily tokens")
        print(f"       Review if this is expected for current workload.")

    print()
    print("=" * 60)
    print("Report generated from: runtime_telemetry.db")
    print("=" * 60)

    conn.close()

if __name__ == "__main__":
    generate_report()
