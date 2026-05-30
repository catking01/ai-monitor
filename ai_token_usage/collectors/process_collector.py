import json
import time
from pathlib import Path
import psutil
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "agents.yaml"
RAW_OUTPUT_PATH = ROOT / "telemetry" / "raw_process_snapshot.json"
REFINED_OUTPUT_PATH = ROOT / "telemetry" / "refined_process_snapshot.json"

def load_agents():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)["agents"]

def _collect_all_processes():
    procs = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "cpu_percent", "memory_info"]):
        try:
            name = proc.info.get("name") or ""
            cmdline = " ".join(proc.info.get("cmdline") or [])
            mem = proc.info.get("memory_info")
            procs.append({
                "pid": proc.info["pid"],
                "name": name,
                "cmdline": cmdline,
                "cpu_percent": proc.info.get("cpu_percent"),
                "memory_mb": round(mem.rss / 1024 / 1024, 2) if mem else None,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return procs

def save_raw_snapshot(all_procs, agents):
    raw_results = []
    for agent in agents:
        include_kw = [k.lower() for k in agent.get("include_keywords", [])]
        matched = []
        for p in all_procs:
            haystack = f"{p['name']} {p['cmdline']}".lower()
            if any(k in haystack for k in include_kw):
                matched.append({
                    "pid": p["pid"],
                    "name": p["name"],
                    "cmdline": p["cmdline"][:500],
                    "cpu_percent": p["cpu_percent"],
                    "memory_mb": p["memory_mb"],
                })
        raw_results.append({
            "agent": agent["name"],
            "type": agent["type"],
            "running": len(matched) > 0,
            "process_count": len(matched),
            "processes": matched,
        })
    snapshot = {
        "timestamp": time.time(),
        "agents": raw_results,
    }
    RAW_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RAW_OUTPUT_PATH.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")

def match_process(proc, agent):
    haystack = f"{proc['name']} {proc['cmdline']}".lower()

    include_kw = [k.lower() for k in agent.get("include_keywords", [])]
    exclude_kw = [k.lower() for k in agent.get("exclude_keywords", [])]
    min_conf = agent.get("min_confidence", 0.5)

    matched_kw = [k for k in include_kw if k in haystack]
    if not matched_kw:
        return None

    excluded_by = [k for k in exclude_kw if k in haystack]
    if excluded_by:
        return {"excluded_by": excluded_by}

    include_hit_ratio = len(matched_kw) / max(len(include_kw), 1)
    confidence = round(min(1.0, include_hit_ratio * (0.5 if len(exclude_kw) > 0 else 0.7) + 0.3), 2)

    if confidence < min_conf:
        return None

    return {
        "pid": proc["pid"],
        "name": proc["name"],
        "cmdline": proc["cmdline"][:500],
        "cpu_percent": proc["cpu_percent"],
        "memory_mb": proc["memory_mb"],
        "matched_keywords": matched_kw,
        "excluded_by": [],
        "confidence_score": confidence,
    }

def collect_processes():
    agents = load_agents()
    all_procs = _collect_all_processes()

    save_raw_snapshot(all_procs, agents)

    refined_results = []
    total_excluded = 0

    for agent in agents:
        matched_processes = []
        excluded_count = 0

        for proc in all_procs:
            result = match_process(proc, agent)
            if result is None:
                continue
            if "excluded_by" in result and len(result["excluded_by"]) > 0:
                excluded_count += 1
                continue
            matched_processes.append(result)

        total_excluded += excluded_count

        agent_confidences = [p["confidence_score"] for p in matched_processes if p.get("confidence_score")]
        avg_confidence = round(sum(agent_confidences) / len(agent_confidences), 2) if agent_confidences else 0.0

        refined_results.append({
            "agent": agent["name"],
            "type": agent["type"],
            "running": len(matched_processes) > 0,
            "process_count": len(matched_processes),
            "false_positives_excluded": excluded_count,
            "avg_confidence_score": avg_confidence,
            "processes": matched_processes,
        })

    snapshot = {
        "timestamp": time.time(),
        "total_false_positives_excluded": total_excluded,
        "agents": refined_results,
    }

    REFINED_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REFINED_OUTPUT_PATH.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(snapshot, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    collect_processes()
