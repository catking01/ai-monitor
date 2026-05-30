#!/usr/bin/env python3
import argparse
import base64
import io
import json
import os
from datetime import datetime


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def maybe_plot(metrics_rows):
    try:
        import matplotlib.pyplot as plt
    except Exception:
        return None

    ts = [m.get("ts", "") for m in metrics_rows if m.get("type") == "metrics"]
    ent = [float(m.get("cadence_entropy", 0.0)) for m in metrics_rows if m.get("type") == "metrics"]
    burst = [float(m.get("burst_score", 0.0)) for m in metrics_rows if m.get("type") == "metrics"]
    rate = [float(m.get("rate_per_min", 0.0)) for m in metrics_rows if m.get("type") == "metrics"]

    if not ts:
        return None

    fig, axes = plt.subplots(3, 1, figsize=(10, 9), sharex=True)
    axes[0].plot(ts, ent, color="#006d77", linewidth=1.2)
    axes[0].set_title("Cadence Entropy")
    axes[0].set_ylim(0, 1.05)

    axes[1].plot(ts, burst, color="#d62828", linewidth=1.2)
    axes[1].set_title("Burst Score")
    axes[1].set_ylim(0, 1.05)

    axes[2].plot(ts, rate, color="#1d3557", linewidth=1.2)
    axes[2].set_title("Rate per Minute")

    for ax in axes:
        ax.grid(alpha=0.25)

    plt.xticks(rotation=20)
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=140)
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def build_html(image_b64, summary, out_path):
    title = "AI Behavior Monitor v2 Dashboard"
    html = [
        "<!doctype html>",
        "<html><head><meta charset='utf-8'>",
        f"<title>{title}</title>",
        "<style>body{font-family: -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;margin:24px;background:#f5f7fb;color:#1f2937;}",
        ".card{background:white;border-radius:14px;padding:16px 18px;box-shadow:0 8px 24px rgba(0,0,0,.06);margin-bottom:16px;}",
        "pre{white-space:pre-wrap;word-break:break-word;font-size:13px;}",
        "img{max-width:100%;border-radius:10px;border:1px solid #e5e7eb;}",
        "</style></head><body>",
        f"<h1>{title}</h1>",
        f"<p>Generated at {datetime.now().isoformat(timespec='seconds')}</p>",
        "<div class='card'><h2>Summary</h2>",
        "<pre>" + json.dumps(summary, ensure_ascii=False, indent=2) + "</pre></div>",
    ]

    if image_b64:
        html.append("<div class='card'><h2>Metrics Trend</h2>")
        html.append(f"<img src='data:image/png;base64,{image_b64}' alt='metrics chart' />")
        html.append("</div>")
    else:
        html.append("<div class='card'><h2>Metrics Trend</h2><p>matplotlib unavailable or no data.</p></div>")

    html.append("</body></html>")

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(html))


def main():
    parser = argparse.ArgumentParser(description="Build HTML dashboard")
    parser.add_argument("--config", default="../config.json")
    parser.add_argument("--output", default="./dashboard_output.html")
    args = parser.parse_args()

    cfg = load_config(args.config)
    metrics_rows = read_jsonl(cfg["paths"]["metrics_jsonl"])
    risk_rows = read_jsonl(cfg["paths"]["risks_jsonl"])

    summary = {
        "metrics_rows": len([x for x in metrics_rows if x.get("type") == "metrics"]),
        "risk_rows": len(risk_rows),
        "last_risk": risk_rows[-1] if risk_rows else None,
    }

    image_b64 = maybe_plot(metrics_rows)
    build_html(image_b64, summary, args.output)
    print(args.output)


if __name__ == "__main__":
    main()
