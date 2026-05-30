#!/usr/bin/env python3
"""Mac AI 工具 History 备份脚本

仿照 Windows/Windows备份 结构，采集 Mac 端 AI 工具的对话历史数据：
  Claude Code / Cursor / VS Code Copilot / Trae CN / Lingma

用法:
  python3 mac_history_backup.py          # 执行备份
  python3 mac_history_backup.py --list   # 列出现有备份
"""

import os
import sys
import json
import shutil
import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

HOME = Path.home()
BACKUP_ROOT = Path(__file__).resolve().parent.parent / "ai_backups_files" / "mac_history_backup"

# ── AI 工具数据源定义 ──────────────────────────────────────────

SOURCES = {
    "Claude_Code": {
        "type": "copy_files",
        "paths": [
            HOME / ".claude" / "history.jsonl",
        ],
        "dirs": [
            HOME / ".claude" / "sessions",
        ],
    },
    "Cursor": {
        "type": "vscode_based",
        "app_data": HOME / "Library" / "Application Support" / "Cursor",
        "copy_global_storage": True,
        "copy_workspace_storage": True,
        "copy_logs": True,
    },
    "VS_Code_Copilot": {
        "type": "vscode_based",
        "app_data": HOME / "Library" / "Application Support" / "Code",
        "copy_global_storage": True,
        "copy_empty_window_chats": True,
        "copilot_global_storage": True,
    },
    "Trae_CN": {
        "type": "vscode_based",
        "app_data": HOME / "Library" / "Application Support" / "Trae CN",
        "copy_global_storage": True,
        "copy_workspace_storage": True,
        "copy_logs": True,
        "dot_dir": HOME / ".trae-cn",
    },
    "Lingma": {
        "type": "vscode_based",
        "app_data": HOME / "Library" / "Application Support" / "Lingma",
        "copy_global_storage": True,
        "copy_workspace_storage": True,
        "dot_dir": HOME / ".lingma",
    },
}


def sha256_hex(filepath: Path) -> str:
    """计算文件 SHA-256 哈希"""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def format_size(size_bytes: int) -> str:
    """人类友好的文件大小"""
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def safe_copy(src: Path, dst: Path, log_lines: list) -> bool:
    """安全复制文件，记录日志"""
    if not src.exists():
        log_lines.append(f"  SKIP (not found): {src}")
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    shutil.copy2(src, dst)
    h = sha256_hex(dst)
    log_lines.append(f"  COPY {src} -> {dst.name} ({format_size(size)}, sha256={h[:16]}...)")
    return True


def copy_directory_contents(src_dir: Path, dst_dir: Path, log_lines: list, pattern: str = "*"):
    """复制目录内容（仅文件，保留相对结构）"""
    if not src_dir.exists():
        log_lines.append(f"  SKIP dir (not found): {src_dir}")
        return 0
    count = 0
    for f in src_dir.rglob(pattern):
        if f.is_file():
            rel = f.relative_to(src_dir)
            target = dst_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            count += 1
    log_lines.append(f"  COPY dir: {src_dir} -> {dst_dir.name}/ ({count} files)")
    return count


def backup_vscode_based(name: str, config: dict, backup_dir: Path, log_lines: list):
    """备份 VS Code 体系产品 (Cursor/Trae/Lingma/VS Code)"""
    log_lines.append(f"\n── {name} ──")
    target = backup_dir / name
    app_data = config["app_data"]

    if not app_data.exists():
        log_lines.append(f"  SKIP: app data not found at {app_data}")
        return

    user_dir = app_data / "User"

    # globalStorage/state.vscdb
    if config.get("copy_global_storage"):
        gs = user_dir / "globalStorage" / "state.vscdb"
        if gs.exists():
            dst = target / "globalStorage" / "state.vscdb"
            safe_copy(gs, dst, log_lines)

    # VS Code Copilot 特殊处理
    if config.get("copilot_global_storage"):
        copilot_dir = user_dir / "globalStorage" / "github.copilot-chat"
        if copilot_dir.exists():
            for f in copilot_dir.glob("*.json"):
                dst = target / "globalStorage" / "github.copilot-chat" / f.name
                safe_copy(f, dst, log_lines)

    # emptyWindowChatSessions
    if config.get("copy_empty_window_chats"):
        esc = user_dir / "globalStorage" / "emptyWindowChatSessions"
        if esc.exists():
            dst = target / "emptyWindowChatSessions"
            copy_directory_contents(esc, dst, log_lines)

    # workspaceStorage
    if config.get("copy_workspace_storage"):
        ws = user_dir / "workspaceStorage"
        if ws.exists():
            for ws_dir in ws.iterdir():
                if ws_dir.is_dir():
                    vscdb = ws_dir / "state.vscdb"
                    if vscdb.exists():
                        dst = target / "workspaceStorage" / ws_dir.name / "state.vscdb"
                        safe_copy(vscdb, dst, log_lines)

    # logs
    if config.get("copy_logs"):
        logs_dir = app_data / "logs"
        if logs_dir.exists():
            for log_dir in logs_dir.iterdir():
                if log_dir.is_dir():
                    for log_file in log_dir.glob("*.log"):
                        rel = log_file.relative_to(logs_dir)
                        dst = target / "logs" / rel
                        safe_copy(log_file, dst, log_lines)

    # dot_dir (用户级配置目录，如 ~/.trae-cn, ~/.lingma)
    dot_dir = config.get("dot_dir")
    if dot_dir and dot_dir.exists():
        for item in dot_dir.iterdir():
            if item.is_file():
                dst = target / ("dot_" + dot_dir.name) / item.name
                safe_copy(item, dst, log_lines)
            elif item.is_dir() and item.name in ("memory", "skills", "builtin_skills", "user_rules", "extensions"):
                dst = target / ("dot_" + dot_dir.name) / item.name
                copy_directory_contents(item, dst, log_lines)


def backup_claude_code(config: dict, backup_dir: Path, log_lines: list):
    """备份 Claude Code history"""
    log_lines.append(f"\n── Claude_Code ──")
    target = backup_dir / "Claude_Code"

    for p in config["paths"]:
        if p.exists():
            safe_copy(p, target / p.name, log_lines)
        else:
            log_lines.append(f"  SKIP (not found): {p}")

    for d in config["dirs"]:
        if d.exists():
            copy_directory_contents(d, target / d.name, log_lines)
        else:
            log_lines.append(f"  SKIP dir (not found): {d}")


def verify_backup(backup_dir: Path, log_lines: list) -> dict:
    """校验备份完整性"""
    log_lines.append(f"\n── Integrity Check ──")
    total_files = 0
    total_size = 0
    errors = []

    for f in backup_dir.rglob("*"):
        if f.is_file() and f.name != "backup_log.txt":
            total_files += 1
            total_size += f.stat().st_size
            try:
                with open(f, "rb") as fh:
                    fh.read(8192)
            except Exception as e:
                errors.append(f"  ERROR reading {f}: {e}")

    log_lines.append(f"  Total files: {total_files}")
    log_lines.append(f"  Total size: {format_size(total_size)}")
    if errors:
        log_lines.append(f"  ERRORS: {len(errors)}")
        for e in errors:
            log_lines.append(e)
    else:
        log_lines.append(f"  All files readable: PASS")

    return {"files": total_files, "size": total_size, "errors": len(errors)}


def run_backup():
    """执行完整备份"""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = BACKUP_ROOT / timestamp
    backup_dir.mkdir(parents=True, exist_ok=True)

    log_lines = []
    log_lines.append(f"Mac AI Tools History Backup")
    log_lines.append(f"Started: {datetime.now().isoformat()}")
    log_lines.append(f"Backup dir: {backup_dir}")
    log_lines.append(f"Host: {os.uname().nodename}")

    # 备份各 AI 工具
    for name, config in SOURCES.items():
        if config["type"] == "copy_files":
            backup_claude_code(config, backup_dir, log_lines)
        elif config["type"] == "vscode_based":
            backup_vscode_based(name, config, backup_dir, log_lines)

    # 完整性校验
    result = verify_backup(backup_dir, log_lines)

    log_lines.append(f"\nFinished: {datetime.now().isoformat()}")
    log_lines.append(f"Summary: {result['files']} files, {format_size(result['size'])}")

    # 写日志
    log_path = backup_dir / "backup_log.txt"
    log_text = "\n".join(log_lines)
    with open(log_path, "w", encoding="utf-8") as f:
        f.write(log_text)

    # 输出到控制台
    print(log_text)
    print(f"\nBackup log saved to: {log_path}")
    return backup_dir, result


def list_backups():
    """列出已有备份"""
    if not BACKUP_ROOT.exists():
        print("No backups found.")
        return
    backups = sorted(BACKUP_ROOT.iterdir(), reverse=True)
    for b in backups:
        if b.is_dir():
            log = b / "backup_log.txt"
            if log.exists():
                size = sum(f.stat().st_size for f in b.rglob("*") if f.is_file() and f.name != "backup_log.txt")
                print(f"  {b.name}  ({format_size(size)})")


if __name__ == "__main__":
    if "--list" in sys.argv:
        list_backups()
    else:
        run_backup()
