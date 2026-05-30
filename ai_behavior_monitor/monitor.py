#!/usr/bin/env python3
import argparse
import json
import os
import signal
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Optional

import evaluate_risk
import slack_notifier
from service_watcher import ServiceWatcher
from correlation_engine import CorrelationEngine
from usage_forecast import UsageForecast
from content_scanner import ContentScanner
from history_bridge import sync as bridge_sync
from fallback_monitor import FallbackMonitor


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def ensure_parent(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)


def append_jsonl(path, payload):
    ensure_parent(path)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def load_pid(pid_file):
    if not os.path.exists(pid_file):
        return None
    try:
        with open(pid_file, "r", encoding="utf-8") as f:
            return int(f.read().strip())
    except Exception:
        return None


def save_pid(pid_file, pid):
    ensure_parent(pid_file)
    with open(pid_file, "w", encoding="utf-8") as f:
        f.write(str(pid))


def process_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class MonitorDaemon:
    def __init__(self, cfg):
        self.cfg = cfg
        self.paths = cfg["paths"]
        self.monitor_cfg = cfg["monitor"]
        self.stop = False
        self.started_at = time.time()
        self.last_client_ip = None
        self.last_alert_at_by_key = {}
        self._svc_watcher = ServiceWatcher(
            proxy=self.monitor_cfg.get("service_watch_proxy", ""),
        )
        self._correlation = CorrelationEngine(self.paths["metrics_jsonl"])
        self._forecast = UsageForecast(self.paths["metrics_jsonl"])
        self._content_scanner = ContentScanner()
        self._scanned_event_count = 0
        self._recent_content_scores: list[dict] = []  # Rolling window of recent scores
        self._last_content_scan = 0.0
        self._last_service_poll = 0.0
        self._last_forecast_poll = 0.0
        self._last_bridge_sync = 0.0
        self._fallback_mon = FallbackMonitor(
            base_url=self.monitor_cfg.get("freellm_url", "http://localhost:3001/v1"),
            api_key=self.monitor_cfg.get("freellm_key", "freellmapi-default"),
        )
        self._last_fallback_poll = 0.0

    def risk_cooldown_ok(self, code: str, override_cooldown_sec: int = None):
        cooldown = override_cooldown_sec if override_cooldown_sec is not None else int(self.monitor_cfg.get("alert_cooldown_sec", 60))
        now_ts = time.time()
        last = self.last_alert_at_by_key.get(code, 0)
        if now_ts - last < cooldown:
            return False
        self.last_alert_at_by_key[code] = now_ts
        return True

    def write_state(self, last_risk=None):
        payload = {
            "ts": now_iso(),
            "started_at": self.started_at,
            "uptime_sec": int(time.time() - self.started_at),
            "last_risk": last_risk or {},
        }
        path = self.paths["state_file"]
        ensure_parent(path)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    def _session_stats(self):
        events = read_jsonl(self.paths["events_jsonl"])
        session_events = []
        for ev in events:
            ts = evaluate_risk.iso_to_ts(ev.get("ts", ""))
            if ts and ts >= self.started_at:
                session_events.append(ev)
        total_tokens = sum(int(ev.get("tokens_used", 0)) for ev in session_events)
        req_types = Counter(ev.get("request_type", "?") for ev in session_events)
        return session_events, total_tokens, req_types

    def maybe_emit_ip_change(self):
        events = read_jsonl(self.paths["events_jsonl"])
        latest_ip = None
        for ev in reversed(events):
            ip = (ev.get("client_ip") or "").strip()
            if ip:
                latest_ip = ip
                break

        if not latest_ip:
            return None
        if self.last_client_ip is None:
            self.last_client_ip = latest_ip
            return None
        if latest_ip == self.last_client_ip:
            return None

        old_ip = self.last_client_ip
        self.last_client_ip = latest_ip
        if not self.risk_cooldown_ok("IP_CHANGED"):
            return None
        return {
            "ts": now_iso(),
            "type": "risk",
            "code": "IP_CHANGED",
            "level": "medium",
            "score": 0.60,
            "flags": {"ip_changed": True},
            "recommendation": f"客户端 IP 从 {old_ip} 变更为 {latest_ip}，请确认是否为本人操作",
            "details": {"old_ip": old_ip, "new_ip": latest_ip},
        }

    def maybe_emit_forced_rest(self):
        elapsed = time.time() - self.started_at
        threshold = int(self.monitor_cfg.get("session_rest_minutes", 90)) * 60
        rest_minutes = int(self.monitor_cfg.get("forced_rest_minutes", 8))
        if elapsed < threshold:
            return None
        if not self.risk_cooldown_ok("LONG_ACTIVE", override_cooldown_sec=int(self.monitor_cfg.get("long_active_cooldown_sec", 1800))):
            return None

        session_events, total_tokens, req_types = self._session_stats()

        # Don't alert if there are no real user events (daemon uptime ≠ user activity)
        if len(session_events) == 0:
            return None

        hours = int(elapsed // 3600)
        mins = int((elapsed % 3600) // 60)
        type_summary = "、".join(f"{t}×{c}" for t, c in req_types.most_common(3))

        recommendation = (
            f"已连续工作 {hours}h{mins}m，"
            f"处理 {len(session_events)} 次请求，"
            f"消耗 {total_tokens:,} tokens。"
            f"主要操作：{type_summary or '无'}。"
            f"建议休息 {rest_minutes} 分钟后继续。"
        )

        return {
            "ts": now_iso(),
            "type": "risk",
            "code": "LONG_ACTIVE",
            "level": "medium",
            "score": 0.55,
            "flags": {"long_active": True},
            "recommendation": recommendation,
            "details": {
                "elapsed_sec": int(elapsed),
                "threshold_sec": threshold,
                "session_events": len(session_events),
                "session_tokens": total_tokens,
                "request_types": dict(req_types.most_common(5)),
            },
        }

    def maybe_emit_night_alert(self, metrics_result):
        from datetime import datetime, timezone as tz
        now_local = datetime.now(tz.utc).astimezone()
        hour = now_local.hour
        if not (2 <= hour < 6):
            return None

        event_count = int(metrics_result.get("event_count", 0))
        rate = float(metrics_result.get("rate_per_min", 0))
        if event_count < 3 or rate < 0.5:
            return None
        if not self.risk_cooldown_ok("NIGHT_ACTIVITY"):
            return None

        return {
            "ts": now_iso(),
            "type": "risk",
            "code": "NIGHT_ACTIVITY",
            "level": "medium",
            "score": 0.50,
            "flags": {"night_activity": True},
            "recommendation": f"凌晨 {hour:02d}:00 检测到活跃操作（{event_count} 次请求，速率 {rate:.1f}/min），请注意休息",
            "details": {"hour": hour, "event_count": event_count, "rate_per_min": round(rate, 2)},
        }

    def maybe_emit_risk(self, risk_result):
        risk = risk_result["risk"]
        level = risk.get("level", "low")
        flags = risk.get("flags", {})
        trigger = level in ("medium", "high") or any(flags.values())
        if not trigger:
            return None

        code = "FORMULA_RISK"
        if flags.get("rate_close_to_limit"):
            code = "HIGH_RATE"
        elif flags.get("burst_high"):
            code = "BURSTINESS_HIGH"
        elif flags.get("entropy_low"):
            code = "MECHANICAL_CADENCE"
        elif flags.get("prompt_similarity_high"):
            code = "PROMPT_SIMILARITY_HIGH"

        if not self.risk_cooldown_ok(code):
            return None

        payload = {
            "ts": now_iso(),
            "type": "risk",
            "code": code,
            "level": level,
            "score": risk.get("score", 0.0),
            "flags": flags,
            "details": {
                "components": risk.get("components", {}),
                "thresholds": risk.get("thresholds", {}),
                "history_count": risk_result.get("history_count", 0),
            },
        }
        return payload

    def maybe_emit_service_outage(self):
        """Poll TensorFeed for AI service status changes (every N seconds)."""
        interval = int(self.monitor_cfg.get("service_watch_interval_sec", 120))
        if time.time() - self._last_service_poll < interval:
            return []

        self._last_service_poll = time.time()
        result = self._svc_watcher.poll()

        if not result["ok"]:
            return []

        events = []
        for alert in result["alerts"]:
            if not self.risk_cooldown_ok(f"SVC_{alert['details']['service']}", override_cooldown_sec=600):
                continue
            events.append(alert)

        for recovery in result["recoveries"]:
            events.append(recovery)

        return events

    def maybe_emit_correlation(self, outage_events: list[dict]) -> list[dict]:
        """When service outage detected, check for behavioral correlation."""
        correlated = []
        for event in outage_events:
            if event.get("type") != "risk":
                continue
            result = self._correlation.analyze(event)
            if result:
                correlated.append(result)
        return correlated

    def maybe_emit_forecast(self) -> Optional[dict]:
        """Periodically analyze usage patterns and forecast next peak."""
        interval = 1800  # 30 minutes
        if time.time() - self._last_forecast_poll < interval:
            return None

        self._last_forecast_poll = time.time()
        return self._forecast.analyze(lookback_days=7)

    def maybe_emit_content_risk(self) -> Optional[dict]:
        """Scan new prompts for toxic/harmful content (20s interval, passive)."""
        interval = 20  # Check every 20s
        if time.time() - self._last_content_scan < interval:
            return None

        self._last_content_scan = time.time()

        # Read events newer than last scan
        events = read_jsonl(self.paths["events_jsonl"])
        new_events = events[self._scanned_event_count:]

        if not new_events:
            return None

        self._scanned_event_count = len(events)

        # Scan new prompts
        for ev in new_events:
            prompt = ev.get("prompt", "")
            if not prompt:
                continue
            scores = self._content_scanner.scan(prompt)
            if scores:
                self._recent_content_scores.append(scores)

        # Keep rolling window of last 20 scores
        if len(self._recent_content_scores) > 20:
            self._recent_content_scores = self._recent_content_scores[-20:]

        if len(self._recent_content_scores) < 3:
            return None

        return self._content_scanner.detect_anomalies(self._recent_content_scores)

    def maybe_emit_fallback(self) -> Optional[dict]:
        """Probe FreeLLMAPI routing health (every 5 min, passive)."""
        interval = 300
        if time.time() - self._last_fallback_poll < interval:
            return None
        self._last_fallback_poll = time.time()
        return self._fallback_mon.poll()

    def run_loop(self):
        # Initial sync: import all historical data
        bridge_sync()
        self._last_bridge_sync = time.time()

        append_jsonl(self.paths["metrics_jsonl"], {"ts": now_iso(), "type": "monitor", "event": "monitor_started"})
        while not self.stop:
            # Periodic bridge sync: keep events fresh (every 30s)
            if time.time() - self._last_bridge_sync > 30:
                bridge_sync()
                self._last_bridge_sync = time.time()

            result = evaluate_risk.run_once(self.cfg)
            metrics_payload = result["metrics"]
            metrics_payload["type"] = "metrics"
            append_jsonl(self.paths["metrics_jsonl"], metrics_payload)

            emitted = self.maybe_emit_risk(result)
            if emitted:
                append_jsonl(self.paths["risks_jsonl"], emitted)
                slack_notifier.notify({
                    "level": emitted["level"],
                    "score": emitted["score"],
                    "code": emitted.get("code", ""),
                    "flags": emitted.get("flags", {}),
                    "components": emitted.get("details", {}).get("components", {}),
                }, self.cfg)

            rest_risk = self.maybe_emit_forced_rest()
            if rest_risk:
                append_jsonl(self.paths["risks_jsonl"], rest_risk)
                slack_notifier.notify({
                    "level": rest_risk["level"],
                    "score": rest_risk["score"],
                    "code": rest_risk.get("code", ""),
                    "recommendation": rest_risk.get("recommendation", ""),
                    "flags": rest_risk.get("flags", {}),
                }, self.cfg)

            ip_risk = self.maybe_emit_ip_change()
            if ip_risk:
                append_jsonl(self.paths["risks_jsonl"], ip_risk)
                slack_notifier.notify({
                    "level": ip_risk["level"],
                    "score": ip_risk["score"],
                    "code": ip_risk.get("code", ""),
                    "recommendation": ip_risk.get("recommendation", ""),
                    "flags": ip_risk.get("flags", {}),
                }, self.cfg)

            night_risk = self.maybe_emit_night_alert(result["metrics"])
            if night_risk:
                append_jsonl(self.paths["risks_jsonl"], night_risk)
                slack_notifier.notify({
                    "level": night_risk["level"],
                    "score": night_risk["score"],
                    "code": night_risk.get("code", ""),
                    "recommendation": night_risk.get("recommendation", ""),
                    "flags": night_risk.get("flags", {}),
                }, self.cfg)

            svc_events = self.maybe_emit_service_outage()
            for se in svc_events:
                append_jsonl(self.paths["risks_jsonl"], se)
                if se.get("type") == "risk":
                    slack_notifier.notify({
                        "level": se["level"],
                        "score": se["score"],
                        "code": se.get("code", ""),
                        "recommendation": se.get("recommendation", ""),
                        "flags": se.get("flags", {}),
                    }, self.cfg)

            # Correlation: when outage detected, check for behavioral anomalies
            outage_alerts = [e for e in svc_events if e.get("type") == "risk"]
            if outage_alerts:
                corr_events = self.maybe_emit_correlation(outage_alerts)
                for ce in corr_events:
                    append_jsonl(self.paths["risks_jsonl"], ce)
                    slack_notifier.notify({
                        "level": ce["level"],
                        "score": ce["score"],
                        "code": ce.get("code", ""),
                        "recommendation": ce.get("recommendation", ""),
                        "flags": ce.get("flags", {}),
                    }, self.cfg)

            # Usage forecast: every 30 min, predict next peak hour
            fc = self.maybe_emit_forecast()
            if fc:
                append_jsonl(self.paths["risks_jsonl"], fc)

            # Content toxicity scan: passive, only on new prompts
            cr = self.maybe_emit_content_risk()
            if cr:
                append_jsonl(self.paths["risks_jsonl"], cr)
                slack_notifier.notify({
                    "level": cr["level"],
                    "score": cr["score"],
                    "code": cr.get("code", ""),
                    "recommendation": cr.get("recommendation", ""),
                    "flags": cr.get("flags", {}),
                }, self.cfg)

            # FreeLLMAPI fallback monitor (every 5 min, passive)
            fb = self.maybe_emit_fallback()
            if fb:
                append_jsonl(self.paths["risks_jsonl"], fb)
                if fb.get("type") == "risk":
                    slack_notifier.notify({
                        "level": fb["level"],
                        "score": fb["score"],
                        "code": fb.get("code", ""),
                        "recommendation": fb.get("recommendation", ""),
                        "flags": fb.get("flags", {}),
                    }, self.cfg)

            self.write_state(last_risk=emitted or night_risk or ip_risk or rest_risk or {})
            time.sleep(float(self.monitor_cfg.get("poll_interval_sec", 2)))

        append_jsonl(self.paths["metrics_jsonl"], {"ts": now_iso(), "type": "monitor", "event": "monitor_stopped"})


def summarize(cfg):
    risks = read_jsonl(cfg["paths"]["risks_jsonl"])
    if not risks:
        return {"risk_events_total": 0, "counts_by_code": {}, "score_total": 0.0}
    counts = {}
    total = 0.0
    for r in risks:
        code = r.get("code", "UNKNOWN")
        counts[code] = counts.get(code, 0) + 1
        total += float(r.get("score", 0.0))
    return {
        "risk_events_total": len(risks),
        "counts_by_code": counts,
        "score_total": round(total, 6),
        "last_risk": risks[-1],
    }


def main():
    parser = argparse.ArgumentParser(description="AI behavior monitor v2")
    parser.add_argument("command", choices=["run", "stop", "status", "summary", "check"])
    parser.add_argument("--config", default="./config.json")
    parser.add_argument("--pid-file", default="")
    args = parser.parse_args()

    cfg = load_json(args.config)
    pid_file = args.pid_file or cfg["paths"]["pid_file"]

    if args.command == "run":
        daemon = MonitorDaemon(cfg)

        def _handler(_signo, _frame):
            daemon.stop = True

        signal.signal(signal.SIGTERM, _handler)
        signal.signal(signal.SIGINT, _handler)
        save_pid(pid_file, os.getpid())
        daemon.run_loop()
        return

    if args.command == "stop":
        pid = load_pid(pid_file)
        if not pid or not process_alive(pid):
            print("监测服务未运行")
            return
        os.kill(pid, signal.SIGTERM)
        print(f"已停止监测服务 pid={pid}")
        return

    if args.command == "status":
        pid = load_pid(pid_file)
        alive = bool(pid and process_alive(pid))
        print(json.dumps({"running": alive, "pid": pid}, ensure_ascii=False))
        return

    if args.command == "summary":
        print(json.dumps(summarize(cfg), ensure_ascii=False, indent=2))
        return

    if args.command == "check":
        result = evaluate_risk.run_once(cfg)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return


if __name__ == "__main__":
    main()
