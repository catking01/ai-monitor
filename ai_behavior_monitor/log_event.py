#!/usr/bin/env python3
import argparse
import json
import os
import uuid
from datetime import datetime, timezone


def now_iso_ms():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def ensure_parent(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)


def append_jsonl(path, payload):
    ensure_parent(path)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def append_markdown(path, payload):
    ensure_parent(path)
    line = (
        f"- `{payload['ts']}` session=`{payload['session_id']}` "
        f"type=`{payload['request_type']}` tokens={payload['tokens_used']} "
        f"context={payload['context_length']} prompt_len={len(payload['prompt'])}"
    )
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main():
    parser = argparse.ArgumentParser(description="Write one behavior event")
    parser.add_argument("--config", default="./config.json")
    parser.add_argument("--session-id", default="")
    parser.add_argument("--request-type", default="prompt", choices=["prompt", "agent", "codex", "web", "ui", "api"])
    parser.add_argument("--tokens-used", type=int, default=0)
    parser.add_argument("--context-length", type=int, default=0)
    parser.add_argument("--prompt", default="")
    parser.add_argument("--client-ip", default="", help="Client IP address for session tracking")
    parser.add_argument("--meta", default="{}", help='JSON string, e.g. {"mode":"research"}')
    args = parser.parse_args()

    cfg = load_config(args.config)
    session_id = args.session_id.strip() or f"local-{uuid.uuid4().hex[:10]}"
    try:
        meta = json.loads(args.meta)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid --meta JSON: {exc}")

    payload = {
        "ts": now_iso_ms(),
        "type": "event",
        "session_id": session_id,
        "request_type": args.request_type,
        "tokens_used": max(0, args.tokens_used),
        "context_length": max(0, args.context_length),
        "client_ip": args.client_ip.strip() or None,
        "prompt": args.prompt,
        "meta": meta,
    }

    append_jsonl(cfg["paths"]["events_jsonl"], payload)
    append_markdown(cfg["paths"]["events_md"], payload)
    print("事件已记录")


if __name__ == "__main__":
    main()
