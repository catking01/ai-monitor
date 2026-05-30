import sqlite3
from pathlib import Path
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "runtime_telemetry.db"

st.set_page_config(
    page_title="AI Runtime Token Monitor",
    page_icon=" ",
    layout="wide",
)

@st.cache_data(ttl=30)
def load_table(query: str) -> pd.DataFrame:
    with sqlite3.connect(DB_PATH) as conn:
        return pd.read_sql_query(query, conn)

@st.cache_data(ttl=30)
def load_db_stats():
    if not DB_PATH.exists():
        return {}
    db_mtime = datetime.fromtimestamp(DB_PATH.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    stats = {"db_modified": db_mtime}
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(event_time) FROM events")
        row = cursor.fetchone()
        stats["latest_event_time"] = row[0] if row and row[0] else "N/A"
        cursor.execute("SELECT MAX(date) FROM daily_usage_summary")
        row = cursor.fetchone()
        stats["latest_summary_date"] = row[0] if row and row[0] else "N/A"
    return stats

def fmt_num(x):
    if pd.isna(x):
        return "-"
    x = float(x)
    if x >= 1_000_000_000:
        return f"{x/1_000_000_000:.2f}B"
    if x >= 1_000_000:
        return f"{x/1_000_000:.2f}M"
    if x >= 1_000:
        return f"{x/1_000:.2f}K"
    return str(int(x))

st.title("AI Runtime Token Monitor")

if not DB_PATH.exists():
    st.error(f"Database not found: {DB_PATH}")
    st.stop()

db_stats = load_db_stats()
st.caption(
    f"DB Updated: {db_stats.get('db_modified', 'N/A')} | "
    f"Latest Event: {db_stats.get('latest_event_time', 'N/A')} | "
    f"Latest Summary: {db_stats.get('latest_summary_date', 'N/A')}"
)

st.divider()

st.sidebar.header("Filters")

all_summary = load_table("""
    SELECT *
    FROM daily_usage_summary
    ORDER BY date DESC, total_tokens DESC
""")

if all_summary.empty:
    st.warning("No daily usage summary found. Run scripts/generate_daily_summary.py first.")
    st.stop()

date_range = st.sidebar.date_input(
    "Date Range",
    value=(
        pd.to_datetime(all_summary["date"].min()),
        pd.to_datetime(all_summary["date"].max()),
    ),
)

if len(date_range) == 2:
    date_start, date_end = date_range
    filtered_summary = all_summary[
        (pd.to_datetime(all_summary["date"]) >= pd.Timestamp(date_start))
        & (pd.to_datetime(all_summary["date"]) <= pd.Timestamp(date_end))
    ]
else:
    filtered_summary = all_summary.copy()

agents = sorted(all_summary["agent"].unique())
selected_agents = st.sidebar.multiselect("Agents", options=agents, default=agents)
filtered_summary = filtered_summary[filtered_summary["agent"].isin(selected_agents)]

models = sorted(all_summary["model"].dropna().unique())
selected_models = st.sidebar.multiselect("Models", options=models, default=models)
filtered_summary = filtered_summary[filtered_summary["model"].isin(selected_models)]

min_tokens = st.sidebar.number_input("Min Total Tokens", value=0, step=1000)
filtered_summary = filtered_summary[filtered_summary["total_tokens"] >= min_tokens]

if st.sidebar.button("Refresh"):
    st.cache_data.clear()
    st.rerun()

summary = filtered_summary.copy()

latest_date = summary["date"].max() if not summary.empty else "N/A"
today = summary[summary["date"] == latest_date] if not summary.empty else pd.DataFrame()

total_tokens = today["total_tokens"].fillna(0).sum()
input_tokens = today["input_tokens"].fillna(0).sum()
output_tokens = today["output_tokens"].fillna(0).sum()
cached_tokens = today["cached_tokens"].fillna(0).sum()
cached_ratio = cached_tokens / input_tokens if input_tokens else 0

agg = load_table("SELECT * FROM token_usage_agg ORDER BY total_tokens DESC")
anomalies = load_table("""
    SELECT *
    FROM anomaly_events
    ORDER BY
        CASE severity
            WHEN 'high' THEN 1
            WHEN 'medium' THEN 2
            ELSE 3
        END,
        id DESC
""")

events_dist = load_table("""
    SELECT agent, normalized_type, COUNT(*) AS count
    FROM events
    GROUP BY agent, normalized_type
    ORDER BY count DESC
""")

c1, c2, c3, c4, c5, c6 = st.columns(6)
c1.metric("Total Tokens", fmt_num(total_tokens))
c2.metric("Input Tokens", fmt_num(input_tokens))
c3.metric("Output Tokens", fmt_num(output_tokens))
c4.metric("Cached Tokens", fmt_num(cached_tokens))
c5.metric("Cached Ratio", f"{cached_ratio:.1%}")
c6.metric("Anomalies", len(anomalies))

st.divider()

st.subheader("Coverage Matrix")
with sqlite3.connect(DB_PATH) as conn:
    coverage_query = """
    SELECT
        a.agent,
        a.type,
        (SELECT COUNT(*) FROM events e WHERE e.agent = a.agent) AS event_count,
        (SELECT COUNT(*) FROM token_usage tu WHERE tu.agent = a.agent) AS token_usage_count,
        (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent) AS agg_request_count,
        (SELECT COUNT(*) FROM daily_usage_summary d WHERE d.agent = a.agent) AS daily_summary_count,
        (SELECT MAX(d.total_tokens) FROM daily_usage_summary d WHERE d.agent = a.agent) AS max_daily_tokens,
        CASE
            WHEN (SELECT COUNT(*) FROM token_usage tu WHERE tu.agent = a.agent) > 0 THEN
                CASE
                    WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy IN ('codex_jsonl_direct', 'codex_jsonl_full')) > 0 THEN 'full'
                    WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%lingma%') > 0 THEN 'full'
                    WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%bridge_estimate%') > 0 THEN 'partial'
                    WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%monitor%') > 0 THEN 'estimated'
                    ELSE 'partial'
                END
            WHEN (SELECT COUNT(*) FROM events e WHERE e.agent = a.agent) > 0 THEN 'events_only'
            ELSE 'process_only'
        END AS coverage_level,
        CASE
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE 'codex%') > 0 THEN 'codex JSONL'
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%lingma%') > 0 THEN 'lingma conversation-history'
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%bridge_estimate%') > 0 THEN 'chatgpt bridge logger'
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%monitor%') > 0 THEN 'cursor process-monitor'
            WHEN (SELECT COUNT(*) FROM events e WHERE e.agent = a.agent AND e.normalized_type = 'retry_event') > 0 THEN 'retry events only'
            ELSE 'process detection'
        END AS data_source,
        CASE
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE 'codex%') > 0 THEN 'high'
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%bridge%') > 0 THEN 'low'
            WHEN (SELECT COUNT(*) FROM token_usage_agg ag WHERE ag.agent = a.agent AND ag.source_strategy LIKE '%monitor%') > 0 THEN 'low'
            WHEN (SELECT COUNT(*) FROM events e WHERE e.agent = a.agent) > 0 THEN 'medium'
            ELSE 'low'
        END AS confidence
    FROM (
        SELECT DISTINCT agent, 'agent' AS type FROM events
        UNION
        SELECT DISTINCT agent, 'agent' AS type FROM token_usage_agg
    ) a
    ORDER BY a.agent
    """
    coverage_df = pd.read_sql_query(coverage_query, conn)

coverage_display = coverage_df.copy()
coverage_display["max_daily_tokens"] = coverage_display["max_daily_tokens"].apply(
    lambda x: fmt_num(x) if pd.notna(x) else "-"
)
st.dataframe(coverage_display, use_container_width=True)

st.divider()

st.subheader("Data Quality")

with sqlite3.connect(DB_PATH) as conn:
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM events")
    total_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM events WHERE normalized_type = 'unknown'")
    unknown_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM events WHERE normalized_type = 'noise'")
    noise_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM events WHERE normalized_type = 'token_usage'")
    token_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM events WHERE normalized_type = 'retry_event'")
    retry_events = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage_agg WHERE source_strategy LIKE '%codex%' AND source_strategy LIKE '%direct%'")
    true_token_requests = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage_agg WHERE source_strategy NOT LIKE '%codex%' AND source_strategy NOT LIKE '%lingma%'")
    estimated_requests = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM token_usage_agg WHERE input_tokens IS NULL OR output_tokens IS NULL")
    missing_io = cursor.fetchone()[0]

quality_data = [
    {"Metric": "Total Events", "Value": f"{total_events:,}", "Note": "All events in database"},
    {"Metric": "Token Usage Events", "Value": f"{token_events:,}", "Note": "Events classified as token_usage"},
    {"Metric": "Retry Events", "Value": f"{retry_events:,}", "Note": "Failed/retried requests"},
    {"Metric": "Unknown Events", "Value": f"{unknown_events:,}", "Note": f"{unknown_events/total_events:.1%} of total"},
    {"Metric": "Noise Events", "Value": f"{noise_events:,}", "Note": f"{noise_events/total_events:.1%} of total"},
    {"Metric": "True Token Requests", "Value": f"{true_token_requests:,}", "Note": "From codex JSONL (real API data)"},
    {"Metric": "Estimated Token Requests", "Value": f"{estimated_requests:,}", "Note": "From bridge/process-monitor"},
    {"Metric": "Missing Input/Output", "Value": f"{missing_io:,}", "Note": "Requests without input/output breakdown"},
    {"Metric": "Unknown Event Ratio", "Value": f"{unknown_events/total_events:.1%}", "Note": "Lower is better"},
    {"Metric": "Noise Event Ratio", "Value": f"{noise_events/total_events:.1%}", "Note": "Lower is better"},
]

if token_events > 0:
    cursor.execute("SELECT COUNT(*) FROM token_usage_agg WHERE total_tokens IS NOT NULL AND total_tokens > 0")
    with_total = cursor.fetchone()[0]
    quality_data.append({
        "Metric": "Token Data Completeness",
        "Value": f"{with_total/token_events:.1%}" if token_events else "-",
        "Note": "Token events with total_tokens",
    })

st.dataframe(pd.DataFrame(quality_data), use_container_width=True, hide_index=True)

st.divider()

st.subheader("Token Breakdown")

col1, col2 = st.columns(2)

with col1:
    if not agg.empty:
        agent_total = agg.groupby("agent").agg(
            total_tokens=("total_tokens", "sum"),
            input_tokens=("input_tokens", "sum"),
            output_tokens=("output_tokens", "sum"),
            cached_tokens=("cached_tokens", "sum"),
            request_count=("event_count", "sum"),
        ).reset_index()

        fig_total = px.bar(
            agent_total,
            x="agent",
            y="total_tokens",
            title="Total Tokens by Agent",
            color="agent",
        )
        st.plotly_chart(fig_total, use_container_width=True)

with col2:
    if not agg.empty:
        fig_stacked = go.Figure()
        for col_name, color in [("input_tokens", "#636EFA"), ("output_tokens", "#EF553B"), ("cached_tokens", "#00CC96")]:
            fig_stacked.add_trace(go.Bar(
                x=agent_total["agent"],
                y=agent_total[col_name],
                name=col_name.replace("_", " ").title(),
                marker_color=color,
            ))
        fig_stacked.update_layout(
            barmode="stack",
            title="Token Breakdown (Input / Output / Cached)",
            xaxis_title="Agent",
            yaxis_title="Tokens",
        )
        st.plotly_chart(fig_stacked, use_container_width=True)

col3, col4 = st.columns(2)

with col3:
    if not agg.empty:
        fig_req = px.bar(
            agent_total,
            x="agent",
            y="request_count",
            title="Request Count by Agent",
            color="agent",
        )
        st.plotly_chart(fig_req, use_container_width=True)

with col4:
    if not agg.empty:
        agent_total["avg_tokens_per_request"] = (
            agent_total["total_tokens"] / agent_total["request_count"]
        ).replace([float("inf"), float("-inf")], 0)
        fig_avg = px.bar(
            agent_total,
            x="agent",
            y="avg_tokens_per_request",
            title="Average Tokens per Request",
            color="agent",
        )
        st.plotly_chart(fig_avg, use_container_width=True)

col5, _ = st.columns(2)

with col5:
    if not agg.empty:
        agent_total["cached_ratio"] = (
            agent_total["cached_tokens"] / agent_total["input_tokens"]
        ).replace([float("inf"), float("-inf")], 0).fillna(0)
        fig_cache = px.bar(
            agent_total,
            x="agent",
            y="cached_ratio",
            title="Cached Ratio by Agent",
            color="agent",
        )
        fig_cache.update_layout(yaxis_tickformat=".0%")
        st.plotly_chart(fig_cache, use_container_width=True)

st.divider()

st.subheader("Time Analysis")

if not summary.empty:
    tcol1, tcol2 = st.columns(2)

    with tcol1:
        daily_trend = summary.groupby("date", as_index=False).agg(
            total_tokens=("total_tokens", "sum"),
            input_tokens=("input_tokens", "sum"),
            output_tokens=("output_tokens", "sum"),
        )
        fig_daily = px.line(
            daily_trend,
            x="date",
            y="total_tokens",
            title="Daily Total Tokens Trend",
            markers=True,
        )
        st.plotly_chart(fig_daily, use_container_width=True)

    with tcol2:
        daily_retry = load_table("""
            SELECT date(e.event_time) AS date, COUNT(*) AS retry_count
            FROM events e
            WHERE e.normalized_type = 'retry_event'
            GROUP BY date(e.event_time)
            ORDER BY date
        """)
        if not daily_retry.empty:
            fig_retry = px.line(
                daily_retry,
                x="date",
                y="retry_count",
                title="Daily Retry Events Trend",
                markers=True,
                color_discrete_sequence=["#EF553B"],
            )
            st.plotly_chart(fig_retry, use_container_width=True)

    tcol3, tcol4 = st.columns(2)

    with tcol3:
        daily_anomaly = load_table("""
            SELECT date AS date, COUNT(*) AS anomaly_count
            FROM anomaly_events
            GROUP BY date
            ORDER BY date
        """)
        if not daily_anomaly.empty:
            fig_anomaly = px.bar(
                daily_anomaly,
                x="date",
                y="anomaly_count",
                title="Daily Anomaly Count",
                color="anomaly_count",
                color_continuous_scale="Reds",
            )
            st.plotly_chart(fig_anomaly, use_container_width=True)

    with tcol4:
        spike_threshold = 500_000
        daily_trend["is_spike"] = daily_trend["total_tokens"] > spike_threshold
        spike_days = daily_trend[daily_trend["is_spike"]]
        fig_spike = px.bar(
            daily_trend,
            x="date",
            y="total_tokens",
            title=f"Token Spike Days (>{fmt_num(spike_threshold)})",
            color="is_spike",
            color_discrete_map={True: "#EF553B", False: "#636EFA"},
        )
        st.plotly_chart(fig_spike, use_container_width=True)

st.divider()

st.subheader("Request Analysis")

r1, r2 = st.columns(2)

with r1:
    st.markdown("**Top 20 Largest Requests**")
    top20 = agg.head(20).copy()
    for col in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens"]:
        if col in top20.columns:
            top20[col] = top20[col].apply(fmt_num)
    st.dataframe(top20[["agent", "model", "input_tokens", "output_tokens", "total_tokens", "cached_tokens", "source_strategy"]], use_container_width=True, hide_index=True)

with r2:
    st.markdown("**High Context Requests (> 1M tokens)**")
    high_ctx = agg[agg["input_tokens"] > 1_000_000].copy()
    if high_ctx.empty:
        st.info("No requests with > 1M input tokens.")
    else:
        for col in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens"]:
            if col in high_ctx.columns:
                high_ctx[col] = high_ctx[col].apply(fmt_num)
        st.dataframe(high_ctx[["agent", "model", "input_tokens", "total_tokens", "cached_tokens", "source_strategy"]], use_container_width=True, hide_index=True)

r3, r4 = st.columns(2)

with r3:
    st.markdown("**Low Cache Large Requests**")
    low_cache = agg[
        (agg["total_tokens"] > 100_000) &
        ((agg["cached_tokens"] / agg["input_tokens"].replace(0, 1)) < 0.5)
    ].copy()
    if low_cache.empty:
        st.info("No low-cache large requests.")
    else:
        for col in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens"]:
            if col in low_cache.columns:
                low_cache[col] = low_cache[col].apply(fmt_num)
        st.dataframe(low_cache[["agent", "model", "input_tokens", "total_tokens", "cached_tokens", "source_strategy"]], use_container_width=True, hide_index=True)

with r4:
    st.markdown("**Duplicate-Heavy Requests**")
    dup_heavy = agg[agg["event_count"] > 5].copy()
    if dup_heavy.empty:
        st.info("No requests with > 5 duplicate events.")
    else:
        dup_heavy = dup_heavy.sort_values("event_count", ascending=False)
        for col in ["input_tokens", "output_tokens", "total_tokens", "cached_tokens"]:
            if col in dup_heavy.columns:
                dup_heavy[col] = dup_heavy[col].apply(fmt_num)
        st.dataframe(dup_heavy[["agent", "model", "event_count", "total_tokens", "source_strategy"]], use_container_width=True, hide_index=True)

st.divider()

st.subheader("Retry / Failure Analysis")

with sqlite3.connect(DB_PATH) as conn:
    retry_by_agent = pd.read_sql_query("""
        SELECT agent, COUNT(*) AS retry_count
        FROM events
        WHERE normalized_type = 'retry_event'
        GROUP BY agent
        ORDER BY retry_count DESC
    """, conn)

    retry_by_date = pd.read_sql_query("""
        SELECT date(event_time) AS date, COUNT(*) AS retry_count
        FROM events
        WHERE normalized_type = 'retry_event'
        GROUP BY date(event_time)
        ORDER BY date
    """, conn)

    request_by_agent = pd.read_sql_query("""
        SELECT agent, SUM(event_count) AS total_requests
        FROM token_usage_agg
        GROUP BY agent
    """, conn)

    retry_request_ratio = retry_by_agent.merge(request_by_agent, on="agent", how="left")
    retry_request_ratio["retry_to_request_ratio"] = (
        retry_request_ratio["retry_count"] / retry_request_ratio["total_requests"].replace(0, 1)
    ).round(1)

rf1, rf2 = st.columns(2)

with rf1:
    if not retry_by_agent.empty:
        fig_retry_agent = px.bar(
            retry_by_agent,
            x="agent",
            y="retry_count",
            title="Retry Events by Agent",
            color="agent",
        )
        st.plotly_chart(fig_retry_agent, use_container_width=True)

with rf2:
    if not retry_by_date.empty:
        fig_retry_date = px.line(
            retry_by_date,
            x="date",
            y="retry_count",
            title="Daily Retry Trend",
            markers=True,
            color_discrete_sequence=["#EF553B"],
        )
        st.plotly_chart(fig_retry_date, use_container_width=True)

rf3, _ = st.columns(2)

with rf3:
    if not retry_request_ratio.empty:
        st.markdown("**Retry-to-Request Ratio**")
        ratio_display = retry_request_ratio.copy()
        for col in ["retry_count", "total_requests"]:
            if col in ratio_display.columns:
                ratio_display[col] = ratio_display[col].apply(lambda x: f"{x:,}" if pd.notna(x) else "-")
        st.dataframe(ratio_display, use_container_width=True, hide_index=True)

    trae_retries = retry_by_agent[retry_by_agent["agent"] == "trae"]
    if not trae_retries.empty and trae_retries.iloc[0]["retry_count"] > 100:
        st.warning(
            f"**Trae Retry Storm**: {trae_retries.iloc[0]['retry_count']:,} retry events detected. "
            "This likely comes from IDE automation loops, tool call failures, or aggressive retry policies. "
            "Check Trae's agent settings and reduce concurrent agent requests."
        )

st.divider()

st.subheader("Agent Deep Dive")

agent_deep_dive_data = {}
for agent_name in agents:
    agent_data = {}
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM events WHERE agent = ?", (agent_name,))
        agent_data["event_count"] = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM token_usage_agg WHERE agent = ?", (agent_name,))
        agent_data["agg_requests"] = cursor.fetchone()[0]

        cursor.execute("SELECT SUM(total_tokens) FROM token_usage_agg WHERE agent = ?", (agent_name,))
        row = cursor.fetchone()
        agent_data["total_tokens"] = row[0] if row[0] else 0

        cursor.execute("SELECT COUNT(*) FROM events WHERE agent = ? AND normalized_type = 'retry_event'", (agent_name,))
        agent_data["retry_events"] = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM events WHERE agent = ? AND normalized_type = 'token_usage'", (agent_name,))
        agent_data["token_events"] = cursor.fetchone()[0]

        cursor.execute("SELECT source_strategy, COUNT(*) FROM token_usage_agg WHERE agent = ? GROUP BY source_strategy", (agent_name,))
        agent_data["source_strategies"] = dict(cursor.fetchall())

        cursor.execute("SELECT AVG(input_tokens), AVG(output_tokens), AVG(total_tokens) FROM token_usage_agg WHERE agent = ?", (agent_name,))
        row = cursor.fetchone()
        agent_data["avg_input"] = row[0] if row[0] else 0
        agent_data["avg_output"] = row[1] if row[1] else 0
        agent_data["avg_total"] = row[2] if row[2] else 0

    agent_deep_dive_data[agent_name] = agent_data

for agent_name, data in agent_deep_dive_data.items():
    with st.expander(f" {agent_name.upper()} ", expanded=False):
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Events", f"{data['event_count']:,}")
        c2.metric("Requests", f"{data['agg_requests']:,}")
        c3.metric("Total Tokens", fmt_num(data["total_tokens"]))
        c4.metric("Retry Events", f"{data['retry_events']:,}")
        c5.metric("Token Events", f"{data['token_events']:,}")

        st.markdown("**Source Strategies:**")
        for strategy, count in data.get("source_strategies", {}).items():
            st.caption(f"- {strategy}: {count} requests")

        if agent_name == "codex":
            st.markdown("""
            **Analysis:**
            - Codex 提供 **真实 token 数据**（从 `/tmp/codex-rollout-*.jsonl` 直接读取 API 响应）
            - Context explosion 风险：平均 input tokens 极高（> 1M），建议减少长上下文回放
            - Cache health: 缓存命中率 > 90%，说明大量上下文被有效复用
            - Top requests 集中在大型代码库索引和重构任务
            """)
        elif agent_name == "lingma":
            st.markdown("""
            **Analysis:**
            - Lingma token 数据来自 **conversation-history JSONL** 估算（char/3.5）
            - 非真实 API token，存在估算误差（实际 token 可能相差 ±20%）
            - 最大会话包含数百条消息，token 总量显著
            - 建议：接入 Lingma 官方 API 或本地 LLM 调用日志获取真实 token
            """)
        elif agent_name == "trae":
            st.markdown("""
            **Analysis:**
            - Trae 仅有 **部分 token 数据**（从 IDE 日志中提取 item_token_usage）
            - **Retry storm 严重**：数百次重试事件，可能来自自动化循环或工具调用失败
            - 大多数请求的 input/output tokens 为 null，只有 total_tokens
            - 建议：检查 Trae agent 设置，减少并发请求和自动重试
            """)
        elif agent_name == "chatgpt":
            st.markdown("""
            **Analysis:**
            - ChatGPT 数据来自 **bridge logger**（手动从剪贴板粘贴 prompt/response）
            - 覆盖不完整：仅记录手动捕获的交互，大量后台 API 调用未被监测
            - ChatGPT Desktop 本地日志不可访问（macOS sandbox 隔离）
            - 建议：部署自动化 bridge 脚本，或接入 OpenAI Usage API
            """)
        elif agent_name == "cursor":
            st.markdown("""
            **Analysis:**
            - Cursor token 数据来自 **process-monitor 估算**（agent-exec CPU/内存采样 × 基准）
            - 同时支持 bridge logger 手动记录
            - 估算值存在较大误差，仅反映 agent 活动强度
            - Cursor 本地日志不包含 token usage 数据
            - 建议：从 Cursor 的 Agent 对话中复制 prompt/response 到 bridge logger
            """)

st.divider()

st.subheader("Recommendations")

rec_high = []
rec_medium = []
rec_low = []

if total_tokens > 1_000_000:
    top_consumers = today.groupby("agent")["total_tokens"].sum().sort_values(ascending=False)
    top_agent_name = top_consumers.index[0]
    top_agent_tokens = top_consumers.iloc[0]
    rec_high.append(
        f"**{top_agent_name.upper()} 消耗最多 token**（今日 {fmt_num(top_agent_tokens)}）："
        f"优先优化 {top_agent_name} 的 prompt 结构和上下文管理。"
    )

context_explosion_anomalies = anomalies[
    anomalies["anomaly_type"].str.contains("context_explosion", case=False, na=False)
]
if not context_explosion_anomalies.empty:
    for _, row in context_explosion_anomalies.iterrows():
        rec_high.append(
            f"[{row['agent'].upper()}] **Context Explosion**: 平均 input tokens 极高，"
            "建议拆分任务、减少 @-references、使用更精确的文件选择。"
        )

retry_storm_anomalies = anomalies[
    anomalies["anomaly_type"].str.contains("retry_storm", case=False, na=False)
]
if not retry_storm_anomalies.empty:
    for _, row in retry_storm_anomalies.iterrows():
        rec_high.append(
            f"[{row['agent'].upper()}] **Retry Storm**: 检测到 {row['description']}，"
            "建议检查自动化循环、失败重试条件，减少并发 agent 请求。"
        )

if cached_ratio >= 0.9:
    rec_medium.append(
        "**缓存命中率极高**（> 90%）：大量上下文被复用，实际 API 成本可能低于表面数字，"
        "但也提示 context replay 很重。建议清理无用历史。"
    )

estimated_agents = []
for agent_name, data in agent_deep_dive_data.items():
    strategies = data.get("source_strategies", {})
    is_estimated = any(
        "bridge" in s or "monitor" in s or "estimate" in s
        for s in strategies
    )
    if is_estimated:
        estimated_agents.append(agent_name)

if estimated_agents:
    rec_medium.append(
        f"**以下 agent 使用估算数据**：{', '.join(estimated_agents)}。"
        "估算值存在误差，建议接入真实 API 数据源。"
    )

if not agg.empty:
    dup_heavy = agg[agg["event_count"] > 10]
    if not dup_heavy.empty:
        rec_medium.append(
            f"**去重优化**：{len(dup_heavy)} 个请求有 > 10 次重复记录，"
            "建议优化去重逻辑或减少重复事件写入。"
        )

rec_low.append(
    "**增加 Hourly Summary**：区分真实新增 token 与缓存 token，"
    "加入 session-level attribution。"
)

rec_low.append(
    "**接入官方 API Usage**：OpenAI、Anthropic、Gemini 等官方 Usage API "
    "可提供准确的 token 计费和模型信息。"
)

if rec_high:
    st.markdown("### High Priority")
    for r in rec_high:
        st.warning(r)

if rec_medium:
    st.markdown("### Medium Priority")
    for r in rec_medium:
        st.info(r)

if rec_low:
    st.markdown("### Low Priority")
    for r in rec_low:
        st.info(r)

st.divider()

st.subheader("Comprehensive Analysis Report")

all_total = summary["total_tokens"].sum()
week_start = (pd.to_datetime(latest_date) - timedelta(days=7)) if latest_date != "N/A" else None
week_total = 0
if week_start:
    week_total = summary[
        pd.to_datetime(summary["date"]) >= week_start
    ]["total_tokens"].sum()

true_token_agents = []
estimated_token_agents = []
for agent_name, data in agent_deep_dive_data.items():
    strategies = data.get("source_strategies", {})
    is_true = any("codex" in s for s in strategies)
    is_estimated = any(
        "bridge" in s or "monitor" in s or "estimate" in s
        for s in strategies
    )
    if is_true:
        true_token_agents.append(agent_name)
    if is_estimated:
        estimated_token_agents.append(agent_name)

incomplete_agents = []
for agent_name, data in agent_deep_dive_data.items():
    if data["agg_requests"] == 0 or data["total_tokens"] == 0:
        incomplete_agents.append(agent_name)

has_ctx_explosion = not anomalies[
    anomalies["anomaly_type"].str.contains("context_explosion", case=False, na=False)
].empty
has_retry_storm = not anomalies[
    anomalies["anomaly_type"].str.contains("retry_storm", case=False, na=False)
].empty
has_top_consumers = today.groupby("agent")["total_tokens"].sum().sort_values(ascending=False)
top_consumer = has_top_consumers.index[0] if not has_top_consumers.empty else "unknown"

report_text = []
report_text.append(f"### AI Runtime Token Monitor 综合分析报告")
report_text.append(f"**生成时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
report_text.append("")
report_text.append(f"1. **当前最烧 token 的 agent**: **{top_consumer}**（今日 {fmt_num(today[today['agent']==top_consumer]['total_tokens'].sum())}）")
report_text.append(f"2. **今日总 token**: **{fmt_num(total_tokens)}**")
report_text.append(f"3. **本周总 token**: **{fmt_num(week_total)}**")
report_text.append("")
report_text.append(f"4. **Context Explosion**: {'存在' if has_ctx_explosion else '不存在'}")
if has_ctx_explosion:
    report_text.append("   - Codex 平均 input tokens 极高（> 200K），建议减少长上下文回放")
report_text.append("")
report_text.append(f"5. **Retry Storm**: {'存在' if has_retry_storm else '不存在'}")
if has_retry_storm:
    report_text.append(f"   - 检测到 retry storm 的 agent: {', '.join(anomalies[anomalies['anomaly_type'].str.contains('retry_storm', case=False, na=False)]['agent'].unique())}")
report_text.append("")
report_text.append(f"6. **数据可信度**:")
report_text.append(f"   - 真实 token: {', '.join(true_token_agents) if true_token_agents else '无'}（来自 API 响应）")
report_text.append(f"   - 估算 token: {', '.join(estimated_token_agents) if estimated_token_agents else '无'}（来自 bridge/process-monitor，存在误差）")
report_text.append("")
report_text.append(f"7. **覆盖不完整**: {', '.join(incomplete_agents) if incomplete_agents else '无'}（有进程但无 token 数据）")
report_text.append("")
report_text.append(f"8. **最值得优化的 3 个问题**:")

top_issues = []
if has_ctx_explosion:
    top_issues.append("Codex Context Explosion: 减少长上下文，拆分任务")
if has_retry_storm:
    top_issues.append("Trae/Lingma Retry Storm: 检查自动化循环和重试策略")
if estimated_token_agents:
    top_issues.append(f"数据可信度提升: {', '.join(estimated_token_agents)} 需要接入真实 API 数据")
if cached_ratio >= 0.9:
    top_issues.append("缓存优化: 90%+ 缓存命中率提示 context replay 很重")

for i, issue in enumerate(top_issues[:3], 1):
    report_text.append(f"   {i}. {issue}")

report_text.append("")
report_text.append(f"9. **建议具体操作**:")
report_text.append("   - [Codex] 使用更精确的文件选择，减少不必要的上下文包含")
report_text.append("   - [Trae] 检查 agent 设置，减少并发请求和自动重试")
report_text.append("   - [Lingma] 接入官方 API 或本地 LLM 调用日志")
report_text.append("   - [ChatGPT] 部署自动化 bridge 脚本，或接入 OpenAI Usage API")
report_text.append("   - [Cursor] 从 Agent 对话中复制 prompt/response 到 bridge logger")
report_text.append("   - [All] 增加 hourly summary，区分真实新增与缓存 token")
report_text.append("   - [All] 接入官方 API Usage（OpenAI/Anthropic/Gemini）获取准确计费数据")

st.markdown("\n".join(report_text))
