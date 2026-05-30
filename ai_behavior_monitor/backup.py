#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import shutil
import tarfile
from datetime import datetime, timedelta, timezone


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def backup_save(cfg):
    paths = cfg["paths"]
    backup_root = paths["backups_dir"]
    ensure_dir(backup_root)

    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d")
    target = os.path.join(backup_root, f"daily_{stamp}")
    ensure_dir(target)

    manifest = []
    for key in ["events_jsonl", "events_md", "metrics_jsonl", "risks_jsonl", "state_file"]:
        src = paths[key]
        if os.path.exists(src):
            dst = os.path.join(target, os.path.basename(src))
            shutil.copy2(src, dst)
            manifest.append({"file": os.path.basename(dst), "sha256": sha256_file(dst)})

    manifest_path = os.path.join(target, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump({"created_at": datetime.now().isoformat(), "files": manifest}, f, ensure_ascii=False, indent=2)

    print(target)


def backup_archive(cfg):
    paths = cfg["paths"]
    keep_days = int(cfg["backup"]["archive_keep_days"])
    compress_level = int(cfg["backup"].get("compress_level", 6))
    root = paths["backups_dir"]
    ensure_dir(root)

    now = datetime.now(timezone.utc).astimezone()
    archived = []
    for name in os.listdir(root):
        full = os.path.join(root, name)
        if not os.path.isdir(full) or not name.startswith("daily_"):
            continue
        try:
            day = datetime.strptime(name.replace("daily_", ""), "%Y%m%d")
        except ValueError:
            continue
        age = (now.date() - day.date()).days
        if age < keep_days:
            continue

        tar_path = os.path.join(root, f"{name}.tar.gz")
        with tarfile.open(tar_path, mode="w:gz", compresslevel=compress_level) as tar:
            tar.add(full, arcname=name)
        shutil.rmtree(full)
        archived.append(tar_path)

    print(json.dumps({"archived": archived, "count": len(archived)}, ensure_ascii=False, indent=2))


def backup_verify(cfg):
    root = cfg["paths"]["backups_dir"]
    ensure_dir(root)
    result = []

    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        if not os.path.isdir(folder) or not name.startswith("daily_"):
            continue
        manifest_path = os.path.join(folder, "manifest.json")
        if not os.path.exists(manifest_path):
            result.append({"backup": name, "ok": False, "reason": "manifest_missing"})
            continue
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        ok = True
        mismatches = []
        for item in manifest.get("files", []):
            file_path = os.path.join(folder, item["file"])
            if not os.path.exists(file_path):
                ok = False
                mismatches.append({"file": item["file"], "reason": "missing"})
                continue
            digest = sha256_file(file_path)
            if digest != item["sha256"]:
                ok = False
                mismatches.append({"file": item["file"], "reason": "sha256_mismatch"})
        result.append({"backup": name, "ok": ok, "mismatches": mismatches})

    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Backup manager for monitor v2")
    parser.add_argument("command", choices=["save", "archive", "verify"])
    parser.add_argument("--config", default="./config.json")
    args = parser.parse_args()

    cfg = load_json(args.config)
    if args.command == "save":
        backup_save(cfg)
        return
    if args.command == "archive":
        backup_archive(cfg)
        return
    if args.command == "verify":
        backup_verify(cfg)
        return


if __name__ == "__main__":
    main()
