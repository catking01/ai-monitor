import json
import sqlite3
import psutil
from pathlib import Path
from datetime import datetime, timezone
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "agents.yaml"
DB_PATH = ROOT / "database" / "runtime_telemetry.db"
OUTPUT_PATH = ROOT / "telemetry" / "agent_coverage_audit.json"

def load_agents():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)["agents"]

def check_process(agent):
    keywords = [k.lower() for k in agent.get("include_keywords", [])]
    exclude_kw = [k.lower() for k in agent.get("exclude_keywords", [])]
    matched = []
    excluded = 0

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = proc.info.get("name") or ""
            cmdline = " ".join(proc.info.get("cmdline") or [])
            haystack = f"{name} {cmdline}".lower()
            if any(k in haystack for k in keywords):
                ex = [ek for ek in exclude_kw if ek in haystack]
                if ex:
                    excluded += 1
                else:
                    matched.append({"pid": proc.info["pid"], "name": name})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    return {
        "running": len(matched) > 0,
        "process_count": len(matched),
        "processes": matched[:5],
        "excluded_false_positives": excluded,
    }

def check_log_paths(agent):
    raw_paths = agent.get("mac_log_paths", [])
    result = {}
    for raw_path in raw_paths:
        p = Path(raw_path).expanduser()
        result[str(p)] = {
            "exists": p.exists(),
            "is_dir": p.is_dir() if p.exists() else None,
            "files": [],
        }
        if p.is_dir():
            extensions = set(agent.get("log_extensions", [".log", ".jsonl", ".txt"]))
            for ext in extensions:
                files = list(p.rglob(f"*{ext}"))[:5]
                result[str(p)]["files"].extend([str(f) for f in files])
    return result

def check_db_events(agent_name):
    if not DB_PATH.exists():
        return {"events": 0, "token_usage": 0, "has_summary": False}
    conn = sqlite3.connect(str(DB_PATH))
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM events WHERE agent = ?", (agent_name,))
    events = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM token_usage WHERE agent = ?", (agent_name,))
    token_usage = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM daily_usage_summary WHERE agent = ?", (agent_name,))
    has_summary = cursor.fetchone()[0] > 0
    conn.close()
    return {"events": events, "token_usage": token_usage, "has_summary": has_summary}

def audit_coverage():
    agents = load_agents()
    audit = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "agents": {},
    }

    for agent in agents:
        name = agent["name"]
        process_info = check_process(agent)
        log_info = check_log_paths(agent)
        db_info = check_db_events(name)

        has_config = True
        has_process = process_info["running"]
        has_logs = any(v["exists"] for v in log_info.values())
        has_events = db_info["events"] > 0
        has_token_data = db_info["token_usage"] > 0
        has_summary = db_info["has_summary"]

        if has_token_data and has_summary:
            coverage_level = "full"
        elif has_events and has_token_data:
            coverage_level = "partial_token_data"
        elif has_events:
            coverage_level = "events_only"
        elif has_logs:
            coverage_level = "logs_only"
        elif has_process:
            coverage_level = "process_only"
        else:
            coverage_level = "minimal"

        audit["agents"][name] = {
            "config_exists": has_config,
            "type": agent.get("type"),
            "process": process_info,
            "log_paths": {k: {"exists": v["exists"], "file_count": len(v["files"])} for k, v in log_info.items()},
            "db": db_info,
            "coverage_level": coverage_level,
            "issues": [],
        }

        a = audit["agents"][name]
        if not has_process:
            a["issues"].append("No running process detected")
        if not has_logs:
            a["issues"].append("No log paths exist")
        if not has_events:
            a["issues"].append("No events in database")
        if not has_token_data:
            a["issues"].append("No token_usage data extracted")
        if not has_summary:
            a["issues"].append("No daily summary entry")

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps(audit, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    audit_coverage()
