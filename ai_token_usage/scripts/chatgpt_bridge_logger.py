import json
import subprocess
import sys
import argparse
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
BRIDGE_LOGS_DIR = ROOT / "bridge_logs"
EVENTS_FILE = BRIDGE_LOGS_DIR / "chatgpt_bridge_events.jsonl"

ESTIMATE_CHAR_TO_TOKEN = 3.5

ROLE_PROMPT = "prompt"
ROLE_RESPONSE = "response"

VALID_ROLES = {ROLE_PROMPT, ROLE_RESPONSE}


def get_clipboard_text():
    try:
        import pyperclip
        text = pyperclip.paste()
        if text and text.strip():
            return text.strip()
    except Exception:
        pass

    try:
        result = subprocess.run(
            ["pbpaste"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.stdout and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass

    return None


def estimate_tokens(text):
    if not text:
        return 0
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        return max(1, int(len(text) / ESTIMATE_CHAR_TO_TOKEN))


def log_event(role, text=None):
    BRIDGE_LOGS_DIR.mkdir(parents=True, exist_ok=True)

    clipboard = get_clipboard_text()

    if text:
        actual_text = text
    elif clipboard:
        actual_text = clipboard
    else:
        print("剪贴板为空，且未提供 --text 参数。")
        print("请在 ChatGPT 中复制 prompt 或 response 后重试。")
        sys.exit(1)

    now = datetime.now(timezone.utc)
    session_id = now.strftime("%Y%m%d-%H%M%S")

    event = {
        "event_time": now.isoformat(),
        "source_agent": "chatgpt_bridge",
        "role": role,
        "text": actual_text,
        "chars": len(actual_text),
        "estimated_tokens": estimate_tokens(actual_text),
        "session_id": session_id,
    }

    with open(EVENTS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")

    print(f"[{role.upper()}] 已记录到 bridge log")
    print(f"  时间: {event['event_time']}")
    print(f"  会话: {session_id}")
    print(f"  字符: {event['chars']:,}")
    print(f"  估算 token: {event['estimated_tokens']:,}")
    print(f"  文件: {EVENTS_FILE}")


def main():
    parser = argparse.ArgumentParser(description="ChatGPT Bridge Logger")
    parser.add_argument(
        "--role",
        choices=VALID_ROLES,
        required=True,
        help="数据类型: prompt 或 response",
    )
    parser.add_argument(
        "--text",
        default=None,
        help="直接传入文本（不读剪贴板）",
    )
    args = parser.parse_args()

    log_event(args.role, args.text)


if __name__ == "__main__":
    main()
