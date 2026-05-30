#!/usr/bin/env python3
"""AI 对话完整备份 — 备份 Claude Code 全部数据（含回复、工具调用等）。

备份内容：
- ~/.claude/history.jsonl   → 用户提示索引
- ~/.claude/projects/        → 完整对话数据（含 Claude 回复、工具调用）★ 核心
- ~/.claude/sessions/        → 会话元数据

特性：
- 增量快照：未变文件通过 hardlink 复用，日备份不浪费磁盘
- SHA-256 清单：每个文件独立校验
- 只读验证：备份后自动校验完整性 + 逻辑一致性
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


CLAUDE_DIR = Path.home() / ".claude"
HISTORY_FILE = CLAUDE_DIR / "history.jsonl"
PROJECTS_DIR = CLAUDE_DIR / "projects"
SESSIONS_DIR = CLAUDE_DIR / "sessions"
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SCRIPT_DIR.parent / "ai_backups_files"


def now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def file_hash(path: Path) -> str:
    """SHA-256 hex digest of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_hash_buf(path: Path, buf_size: int = 1 << 20) -> str:
    """SHA-256 hex digest using buffered read (for large files)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(buf_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def notify_macos(title: str, message: str) -> None:
    t = title.replace('"', '\\"')
    m = message.replace('"', '\\"')
    subprocess.run(
        ["osascript", "-e", f'display notification "{m}" with title "{t}"'],
        check=False, capture_output=True, text=True,
    )


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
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


def count_jsonl(path: Path) -> int:
    """Count valid JSON lines without loading all into memory."""
    if not path.exists():
        return 0
    n = 0
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    json.loads(line)
                    n += 1
                except json.JSONDecodeError:
                    continue
    return n


# ═══════════════════════════════════════════════════════════════
#  备份核心
# ═══════════════════════════════════════════════════════════════

def smart_copy(src: Path, dst: Path, prev_dst: Path | None) -> str:
    """Copy src → dst. If prev_dst exists and has same hash, hardlink instead."""
    if dst.exists() and file_hash_buf(dst) == file_hash_buf(src):
        return "skip"

    if prev_dst and prev_dst.exists() and file_hash_buf(prev_dst) == file_hash_buf(src):
        ensure_dir(dst.parent)
        dst.unlink(missing_ok=True)
        os.link(prev_dst, dst)
        return "hardlink"

    ensure_dir(dst.parent)
    dst.write_bytes(src.read_bytes())
    return "copy"


def backup_directory(src_dir: Path, dst_dir: Path, prev_dir: Path | None) -> dict:
    """Recursively back up a directory. Returns {relpath: status}."""
    results: dict[str, str] = {}
    if not src_dir.exists():
        return results

    for root, dirs, files in os.walk(src_dir):
        root_path = Path(root)
        rel_root = root_path.relative_to(src_dir)

        for fname in files:
            if fname == ".DS_Store":
                continue
            src_file = root_path / fname
            rel_path = rel_root / fname
            dst_file = dst_dir / rel_path
            prev_file = prev_dir / rel_path if prev_dir else None
            status = smart_copy(src_file, dst_file, prev_file)
            results[str(rel_path)] = status

    return results


def generate_manifest(backup_dir: Path) -> dict[str, str]:
    """Generate {relpath: sha256} for all files in backup_dir."""
    manifest: dict[str, str] = {}
    if not backup_dir.exists():
        return manifest
    for root, dirs, files in os.walk(backup_dir):
        root_path = Path(root)
        for fname in sorted(files):
            if fname == "manifest.json":
                continue
            filepath = root_path / fname
            rel = str(filepath.relative_to(backup_dir))
            manifest[rel] = file_hash_buf(filepath)
    return manifest


def verify_backup(backup_dir: Path, manifest: dict[str, str]) -> tuple[bool, list[str]]:
    """Read-only verification: check every file's SHA-256 matches manifest."""
    errors: list[str] = []
    for rel, expected_hash in sorted(manifest.items()):
        fpath = backup_dir / rel
        if not fpath.exists():
            errors.append(f"缺失: {rel}")
            continue
        try:
            actual = file_hash_buf(fpath)
        except Exception as e:
            errors.append(f"读取失败: {rel} ({e})")
            continue
        if actual != expected_hash:
            errors.append(f"校验失败: {rel} (期望 {expected_hash[:12]}..., 实际 {actual[:12]}...)")
    return len(errors) == 0, errors


def verify_logical(backup_dir: Path) -> tuple[bool, list[str]]:
    """Logical consistency check: JSONL validity, message counts, structure."""
    issues: list[str] = []

    # 1. Check history.jsonl
    hist_path = backup_dir / "history.jsonl"
    if hist_path.exists():
        history = read_jsonl(hist_path)
        if not history:
            issues.append("history.jsonl 为空")
        else:
            for i, entry in enumerate(history):
                if "sessionId" not in entry:
                    issues.append(f"history.jsonl 第 {i+1} 行缺少 sessionId")
                if "display" not in entry:
                    issues.append(f"history.jsonl 第 {i+1} 行缺少 display")
    else:
        issues.append("history.jsonl 不存在")

    # 2. Check project session JSONL files
    projects_dir = backup_dir / "projects"
    if projects_dir.exists():
        for jsonl_file in sorted(projects_dir.rglob("*.jsonl")):
            rel = str(jsonl_file.relative_to(backup_dir))
            try:
                entries = read_jsonl(jsonl_file)
            except Exception as e:
                issues.append(f"无法解析 {rel}: {e}")
                continue
            if not entries:
                issues.append(f"空会话文件: {rel}")
                continue

            # Check for assistant responses (not just user prompts)
            types = set(e.get("type", "") for e in entries)
            if "assistant" not in types and "user" in types:
                issues.append(f"{rel}: 有用户消息但无 assistant 回复")

    # 3. Check session JSON files
    sessions_dir = backup_dir / "sessions"
    if sessions_dir.exists():
        for sfile in sessions_dir.glob("*.json"):
            try:
                json.loads(sfile.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                issues.append(f"会话元数据损坏: {sfile.name} ({e})")

    return len(issues) == 0, issues


def backup_summary(backup_dir: Path) -> dict:
    """Generate a human-readable summary of what was backed up."""
    summary: dict = {"projects": {}, "total_sessions": 0, "total_messages": 0, "total_bytes": 0}

    # history.jsonl
    hist = backup_dir / "history.jsonl"
    if hist.exists():
        summary["history_entries"] = count_jsonl(hist)
        summary["total_bytes"] += hist.stat().st_size

    # projects/
    proj_dir = backup_dir / "projects"
    if proj_dir.exists():
        for proj_path in sorted(proj_dir.iterdir()):
            if not proj_path.is_dir():
                continue
            proj_name = proj_path.name
            proj_info: dict = {"sessions": 0, "messages": 0, "bytes": 0}
            for f in proj_path.rglob("*"):
                if f.is_file() and f.name != ".DS_Store":
                    proj_info["bytes"] += f.stat().st_size
                    if f.suffix == ".jsonl":
                        proj_info["sessions"] += 1
                        proj_info["messages"] += count_jsonl(f)
            summary["projects"][proj_name] = proj_info
            summary["total_sessions"] += proj_info["sessions"]
            summary["total_messages"] += proj_info["messages"]
            summary["total_bytes"] += proj_info["bytes"]

    # sessions/
    sess_dir = backup_dir / "sessions"
    if sess_dir.exists():
        summary["session_meta_files"] = len(list(sess_dir.glob("*.json")))

    return summary


# ═══════════════════════════════════════════════════════════════
#  备份入口
# ═══════════════════════════════════════════════════════════════

def backup_full(root: Path, notify: bool) -> dict | None:
    """执行完整备份：history + projects + sessions。"""
    ts = now_local()
    day = ts.strftime("%Y-%m-%d")
    day_dir = root / "Claude" / day
    ensure_dir(day_dir)

    # 找前一天的备份目录（用于 hardlink 复用）
    claude_root = root / "Claude"
    prev_dir: Path | None = None
    if claude_root.exists():
        days = sorted([d for d in claude_root.iterdir() if d.is_dir() and d.name != day], reverse=True)
        for d in days:
            if (d / "manifest.json").exists():
                prev_dir = d
                break

    stats: dict[str, dict] = {}

    # 1. 备份 history.jsonl
    if HISTORY_FILE.exists():
        jsonl_dst = day_dir / "history.jsonl"
        md_dst = day_dir / "history.md"
        prev_jsonl = prev_dir / "history.jsonl" if prev_dir else None
        status = smart_copy(HISTORY_FILE, jsonl_dst, prev_jsonl)
        stats["history.jsonl"] = {"status": status, "size": HISTORY_FILE.stat().st_size}

        # 生成 Markdown
        history = read_jsonl(HISTORY_FILE)
        sessions: set[str] = set()
        for entry in history:
            sid = entry.get("sessionId", "")
            if sid:
                sessions.add(sid)

        md_lines = [
            "# Claude Code 对话备份",
            "",
            f"- 时间: {ts.isoformat()}",
            f"- 用户消息: {len(history)}",
            f"- 会话数: {len(sessions)}",
            "",
            "---",
            "",
        ]
        for i, entry in enumerate(history, 1):
            display = entry.get("display", "").strip()
            ts_entry = entry.get("timestamp", "")
            project = entry.get("project", "")
            sid = entry.get("sessionId", "")[:8]
            md_lines.append(f"## {i}. {ts_entry}")
            md_lines.append(f"- 项目: `{project}` | 会话: `{sid}`")
            md_lines.append("")
            md_lines.append(display)
            md_lines.append("")
        md_dst.write_text("\n".join(md_lines), encoding="utf-8")

    # 2. 备份 projects/（完整对话数据 — 最重要的部分）
    if PROJECTS_DIR.exists():
        proj_dst = day_dir / "projects"
        prev_proj = prev_dir / "projects" if prev_dir else None
        stats["projects"] = backup_directory(PROJECTS_DIR, proj_dst, prev_proj)

    # 3. 备份 sessions/
    if SESSIONS_DIR.exists():
        sess_dst = day_dir / "sessions"
        prev_sess = prev_dir / "sessions" if prev_dir else None
        stats["sessions"] = backup_directory(SESSIONS_DIR, sess_dst, prev_sess)

    # 4. 生成 SHA-256 清单
    manifest = generate_manifest(day_dir)
    manifest_path = day_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 5. 只读验证
    ok, errors = verify_backup(day_dir, manifest)
    logical_ok, logical_issues = verify_logical(day_dir)

    # 6. 摘要
    summary = backup_summary(day_dir)
    summary_path = day_dir / "backup_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 7. 报告
    report_lines = [
        f"备份完成: {day}",
        f"  文件校验: {'通过' if ok else '失败 (' + str(len(errors)) + ' 个错误)'}",
        f"  逻辑检查: {'通过' if logical_ok else '警告 (' + str(len(logical_issues)) + ' 个问题)'}",
        f"  项目数: {len(summary.get('projects', {}))}",
        f"  会话文件数: {summary.get('total_sessions', 0)}",
        f"  消息总数: {summary.get('total_messages', 0):,}",
        f"  备份大小: {summary.get('total_bytes', 0) / (1<<20):.1f} MB",
    ]
    if not ok:
        for e in errors:
            report_lines.append(f"    [校验] {e}")
    if not logical_ok:
        for issue in logical_issues:
            report_lines.append(f"    [逻辑] {issue}")

    report = "\n".join(report_lines)
    print(report)

    if notify:
        notify_macos(
            "对话完整备份",
            f"{day}: {summary.get('total_sessions', 0)} 会话, {summary.get('total_messages', 0):,} 消息, {'✓' if ok else '✗ 校验失败'}",
        )

    return {
        "day": day,
        "hash_verify": ok,
        "logical_verify": logical_ok,
        "errors": errors,
        "logical_issues": logical_issues,
        "summary": summary,
    }


# ═══════════════════════════════════════════════════════════════
#  文件监控（watch 模式）
# ═══════════════════════════════════════════════════════════════

def stat_poll_watch(root: Path, interval: float, notify: bool) -> None:
    """监控 ~/.claude/ 变化，变化时触发完整备份。"""
    # 初始哈希：history + projects 中最新文件的 mtime
    def state_snapshot() -> str:
        h = hashlib.sha256()
        if HISTORY_FILE.exists():
            h.update(str(HISTORY_FILE.stat().st_mtime).encode())
        if PROJECTS_DIR.exists():
            for f in sorted(PROJECTS_DIR.rglob("*")):
                if f.is_file() and f.name != ".DS_Store":
                    h.update(str(f.stat().st_mtime).encode())
        return h.hexdigest()

    last_snapshot = state_snapshot()
    print(f"监听: {CLAUDE_DIR}")
    print(f"备份: {root}")

    while True:
        try:
            current = state_snapshot()
            if current != last_snapshot:
                result = backup_full(root, notify=notify)
                if result:
                    ts = now_local().strftime("%H:%M:%S")
                    s = result["summary"]
                    print(f"[{ts}] 备份: {s.get('total_sessions', 0)} 会话, {s.get('total_messages', 0):,} 消息, "
                          f"{'✓' if result['hash_verify'] else '✗'}")
                last_snapshot = current
        except Exception as e:
            print(f"[{now_local().strftime('%H:%M:%S')}] 错误: {e}", file=sys.stderr)
        time.sleep(interval)


# ═══════════════════════════════════════════════════════════════
#  ChatGPT 备份（保持不变）
# ═══════════════════════════════════════════════════════════════

def backup_chatgpt_session(root: Path, input_json: Path, notify: bool, session_prefix: str = "chat") -> dict:
    messages = json.loads(input_json.read_text(encoding="utf-8"))
    if not isinstance(messages, list):
        raise ValueError("输入 JSON 必须是消息数组")

    for i, m in enumerate(messages):
        if not isinstance(m, dict) or "role" not in m or "content" not in m:
            raise ValueError(f"messages[{i}] 需要 role 和 content 字段")

    ts = now_local()
    day = ts.strftime("%Y-%m-%d")
    session_id = f"{session_prefix}_{ts.strftime('%H%M%S')}"
    day_dir = root / "ChatGPT" / day
    ensure_dir(day_dir)

    json_payload = {
        "session_id": session_id,
        "timestamp": ts.isoformat(),
        "messages": messages,
    }
    json_path = day_dir / f"{session_id}.json"
    json_path.write_text(
        json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md_lines = [
        f"# ChatGPT 对话 {session_id}",
        "",
        f"- 时间: {ts.isoformat()}",
        f"- 消息数: {len(messages)}",
        "",
        "---",
        "",
    ]
    for i, msg in enumerate(messages, 1):
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        if isinstance(content, list):
            content = json.dumps(content, ensure_ascii=False, indent=2)
        md_lines.append(f"## {i}. {role}")
        md_lines.append("")
        md_lines.append(str(content))
        md_lines.append("")
    md_path = day_dir / f"{session_id}.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    if notify:
        notify_macos("对话备份", f"ChatGPT: 已保存 {session_id}")

    return {"tool": "ChatGPT", "day": day, "session_id": session_id, "messages": len(messages)}


# ═══════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════

def main() -> int:
    parser = argparse.ArgumentParser(description="AI 对话完整备份（含 Claude 回复）")
    sub = parser.add_subparsers(dest="command", required=True)

    back_cmd = sub.add_parser("backup", help="立即完整备份 Claude Code（含回复数据）")
    back_cmd.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    back_cmd.add_argument("--notify", action="store_true")

    verify_cmd = sub.add_parser("verify", help="只读验证最近备份")
    verify_cmd.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    verify_cmd.add_argument("--day", type=str, default=None, help="指定日期 YYYY-MM-DD，默认最近")

    save_cmd = sub.add_parser("save", help="保存单次 ChatGPT 对话")
    save_cmd.add_argument("--input-json", type=Path, required=True)
    save_cmd.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    save_cmd.add_argument("--session-prefix", default="chat")
    save_cmd.add_argument("--notify", action="store_true")

    watch_cmd = sub.add_parser("watch", help="持续监控并完整备份")
    watch_cmd.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    watch_cmd.add_argument("--interval", type=float, default=60)
    watch_cmd.add_argument("--notify", action="store_true")

    list_cmd = sub.add_parser("list", help="列出所有备份")
    list_cmd.add_argument("--root", type=Path, default=DEFAULT_ROOT)

    import_cmd = sub.add_parser("import", help="导入外部对话")
    import_cmd.add_argument("--chatgpt", action="store_true")

    args = parser.parse_args()

    if args.command == "backup":
        root = args.root.expanduser().resolve()
        ensure_dir(root)
        result = backup_full(root, notify=args.notify)
        if result:
            if not result["hash_verify"]:
                return 1
        return 0

    if args.command == "verify":
        root = args.root.expanduser().resolve()
        claude_root = root / "Claude"
        if not claude_root.exists():
            print("无备份记录")
            return 1

        if args.day:
            day_dir = claude_root / args.day
        else:
            days = sorted([d for d in claude_root.iterdir() if d.is_dir()], reverse=True)
            if not days:
                print("无备份记录")
                return 1
            day_dir = days[0]

        print(f"验证备份: {day_dir.name}")
        manifest_path = day_dir / "manifest.json"
        if not manifest_path.exists():
            print("  无 manifest.json，跳过校验")
            return 1

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        ok, errors = verify_backup(day_dir, manifest)
        logical_ok, logical_issues = verify_logical(day_dir)

        print(f"  文件完整性: {'通过' if ok else '失败'}")
        for e in errors:
            print(f"    ✗ {e}")
        print(f"  逻辑一致性: {'通过' if logical_ok else '警告'}")
        for issue in logical_issues:
            print(f"    ⚠ {issue}")

        # 摘要
        summary_path = day_dir / "backup_summary.json"
        if summary_path.exists():
            s = json.loads(summary_path.read_text(encoding="utf-8"))
            print(f"\n  备份摘要:")
            print(f"    项目: {len(s.get('projects', {}))}")
            for pname, pinfo in s.get("projects", {}).items():
                print(f"      {pname}: {pinfo['sessions']} 会话, {pinfo['messages']:,} 消息, {pinfo['bytes']/(1<<20):.1f}MB")
            print(f"    总计: {s.get('total_sessions', 0)} 会话, {s.get('total_messages', 0):,} 消息, {s.get('total_bytes', 0)/(1<<20):.1f}MB")

        return 0 if ok else 1

    if args.command == "save":
        root = args.root.expanduser().resolve()
        ensure_dir(root)
        try:
            result = backup_chatgpt_session(
                root,
                input_json=args.input_json.expanduser().resolve(),
                notify=args.notify,
                session_prefix=args.session_prefix,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
        except Exception as e:
            print(f"备份失败: {e}", file=sys.stderr)
            return 1
        return 0

    if args.command == "watch":
        root = args.root.expanduser().resolve()
        ensure_dir(root)

        def _handler(_sig, _frame):
            print("\n已停止监听")
            sys.exit(0)

        signal.signal(signal.SIGINT, _handler)
        signal.signal(signal.SIGTERM, _handler)
        stat_poll_watch(root, interval=args.interval, notify=args.notify)
        return 0

    if args.command == "list":
        root = args.root.expanduser().resolve()
        if not root.exists():
            print("暂无备份")
            return 0

        for tool_dir in sorted(root.iterdir()):
            if not tool_dir.is_dir():
                continue
            print(f"\n[{tool_dir.name}]")
            for day_dir in sorted(tool_dir.iterdir()):
                if not day_dir.is_dir():
                    continue
                summary_path = day_dir / "backup_summary.json"
                if summary_path.exists():
                    s = json.loads(summary_path.read_text(encoding="utf-8"))
                    total_sessions = s.get("total_sessions", 0)
                    total_msgs = s.get("total_messages", 0)
                    total_mb = s.get("total_bytes", 0) / (1 << 20)
                    print(f"  {day_dir.name}: {total_sessions} 会话, {total_msgs:,} 消息, {total_mb:.1f}MB")
                else:
                    # 旧格式备份
                    files = list(day_dir.glob("*.jsonl")) + list(day_dir.glob("*.json"))
                    total = 0
                    for f in files:
                        total += count_jsonl(f) if f.suffix == ".jsonl" else len(json.loads(f.read_text()).get("messages", []))
                    print(f"  {day_dir.name}: {len(files)} 文件, {total} 消息 (旧格式)")
        return 0

    if args.command == "import":
        if args.chatgpt:
            print("ChatGPT 导入功能请使用: python3 ai_conversation_backup.py save --input-json <path>")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
