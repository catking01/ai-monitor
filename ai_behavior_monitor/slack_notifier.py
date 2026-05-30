#!/usr/bin/env python3
import json
import subprocess
import urllib.error
import urllib.request


LEVEL_ORDER = {"low": 1, "medium": 2, "high": 3}

LEVEL_CN = {"low": "低风险", "medium": "中风险", "high": "高风险"}

CODE_CN = {
    "HIGH_RATE": "请求速率过高",
    "BURSTINESS_HIGH": "突发请求密集",
    "MECHANICAL_CADENCE": "操作节奏机械",
    "PROMPT_SIMILARITY_HIGH": "提示词高度重复",
    "FORMULA_RISK": "综合风险异常",
    "LONG_ACTIVE": "持续工作时间过长",
    "IP_CHANGED": "客户端 IP 发生变更",
    "NIGHT_ACTIVITY": "凌晨时段异常活跃",
    "SERVICE_OUTAGE": "AI 服务状态异常",
    "SERVICE_RECOVERY": "AI 服务已恢复",
    "CORRELATED_OUTAGE": "关联分析：服务宕机影响",
    "USAGE_FORECAST": "使用高峰预测",
    "CONTENT_TOXICITY": "提示词内容审核",
    "FREELM_RATE_LIMITED": "API 聚合器限流",
    "FREELM_HIGH_FALLBACK": "模型回退率过高",
    "FREELM_AVAILABLE": "API 聚合器已连接",
}

FLAG_CN = {
    "burst_high": "突发密集",
    "entropy_low": "节奏单一",
    "rate_close_to_limit": "接近速率上限",
    "prompt_similarity_high": "提示词重复",
    "long_active": "长时间在线",
    "ip_changed": "IP 地址变化",
    "night_activity": "凌晨活跃",
    "service_outage": "AI服务宕机",
    "service_recovery": "AI服务恢复",
    "correlated_outage": "关联异常",
    "usage_forecast": "使用预测",
    "content_toxicity": "内容审核",
    "freellm_rate_limited": "聚合器限流",
    "freellm_high_fallback": "高回退率",
    "freellm_available": "聚合器可用",
}


def level_at_least(current: str, threshold: str):
    return LEVEL_ORDER.get(current, 0) >= LEVEL_ORDER.get(threshold, 99)


def build_message(risk_payload: dict) -> str:
    level = risk_payload.get("level", "low")
    score = risk_payload.get("score", 0)
    code = risk_payload.get("code", "")
    recommendation = risk_payload.get("recommendation", "")
    flags = risk_payload.get("flags", {})

    level_text = LEVEL_CN.get(level, level)
    code_text = CODE_CN.get(code, code) if code else "综合风险异常"

    active_flags = [FLAG_CN[k] for k, v in flags.items() if v and k in FLAG_CN]
    flag_text = "、".join(active_flags) if active_flags else "无"

    lines = [
        f"{level_text} — {code_text}",
        f"评分 {score:.0%}",
        f"触发指标：{flag_text}",
    ]
    if recommendation:
        lines.append(recommendation)

    return "\n".join(lines)


def send_macos_notification(title: str, message: str):
    title = title.replace('"', '\\"')
    message = message.replace('"', '\\"')
    script = f'display notification "{message}" with title "{title}"'
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True, text=True)


def post_webhook(url: str, text: str):
    data = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        resp.read()


def notify(risk_payload: dict, cfg: dict):
    notifications = cfg.get("notifications", {})
    channels = notifications.get("channels", [])

    level = risk_payload.get("level", "low")
    msg = build_message(risk_payload)
    title = "行为监测预警"

    if "macos" in channels and level_at_least(level, notifications.get("macos_min_level", "medium")):
        send_macos_notification(title, msg)

    slack_url = (notifications.get("slack_webhook") or "").strip()
    if "slack" in channels and slack_url and level_at_least(level, notifications.get("slack_min_level", "high")):
        try:
            post_webhook(slack_url, msg)
        except urllib.error.URLError:
            pass

    telegram_url = (notifications.get("telegram_webhook") or "").strip()
    if "telegram" in channels and telegram_url and level_at_least(level, notifications.get("telegram_min_level", "high")):
        try:
            post_webhook(telegram_url, msg)
        except urllib.error.URLError:
            pass
