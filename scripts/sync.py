#!/usr/bin/env python3
"""
同步脚本：依据 sync-map.json（及可选的本地私有配置 sync-map.local.json）
将课程讲义同步至本仓库；支持 encrypted=true 条目的本地静态加密同步。
用法：
  python3 scripts/sync.py         # 同步更新有变化的文件
  python3 scripts/sync.py --check # 仅检查是否有更新，不执行写入
"""

import hashlib
import json
import os
import shutil
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from encrypt_page import build_doc_id, encrypt_file, prompt_password  # noqa: E402

REPO_ROOT = os.path.dirname(SCRIPT_DIR)
MAP_FILE = os.path.join(REPO_ROOT, "sync-map.json")
LOCAL_MAP_FILE = os.path.join(REPO_ROOT, "sync-map.local.json")
STATE_FILE = os.path.join(REPO_ROOT, ".sync-state.json")


def get_file_hash(path: str, algo: str = "md5") -> str | None:
    if not os.path.exists(path):
        return None
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_mappings(repo_root: str) -> list[dict]:
    """合并公开配置 sync-map.json 与本地私有配置 sync-map.local.json。"""
    map_file = os.path.join(repo_root, "sync-map.json")
    if not os.path.exists(map_file):
        raise FileNotFoundError(f"错误：未找到配置文件 {map_file}")

    config = load_json(map_file)
    default_root = os.path.abspath(os.path.expanduser(config.get("source_root", "")))
    entries = []

    for item in config.get("mappings", []):
        item_root = item.get("source_root")
        resolved_root = os.path.abspath(os.path.expanduser(item_root)) if item_root else default_root
        entries.append({**item, "_source_root": resolved_root})

    local_map_file = os.path.join(repo_root, "sync-map.local.json")
    if os.path.exists(local_map_file):
        local_config = load_json(local_map_file)
        local_default_root = local_config.get("source_root")
        resolved_local_default = (
            os.path.abspath(os.path.expanduser(local_default_root))
            if local_default_root
            else default_root
        )
        for item in local_config.get("mappings", []):
            item_root = item.get("source_root")
            resolved_root = (
                os.path.abspath(os.path.expanduser(item_root))
                if item_root
                else resolved_local_default
            )
            entries.append({**item, "_source_root": resolved_root})

    return entries


def load_state(state_file: str) -> dict:
    if not os.path.exists(state_file):
        return {"encrypted_sources": {}}
    data = load_json(state_file)
    if "encrypted_sources" not in data or not isinstance(data["encrypted_sources"], dict):
        data["encrypted_sources"] = {}
    return data


def save_state(state_file: str, state: dict) -> None:
    with open(state_file, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


def sync_repo(
    repo_root: str = REPO_ROOT,
    check_only: bool = False,
    password_provider=None,
) -> tuple[int, int]:
    """执行同步并返回 (changed_count, missing_count)。"""
    entries = load_mappings(repo_root)
    state_file = os.path.join(repo_root, ".sync-state.json")
    state = load_state(state_file)
    encrypted_sources = state["encrypted_sources"]

    print(f"仓库根目录: {repo_root}\n")

    changed_count = 0
    missing_count = 0
    cached_password = None
    state_dirty = False

    for item in entries:
        src = os.path.join(item["_source_root"], item["source"])
        tgt = os.path.join(repo_root, item["target"])
        title = item.get("title", item["target"])
        is_encrypted = bool(item.get("encrypted", False))

        if not os.path.exists(src):
            print(f"[缺失源文件] {title}\n  -> {src}")
            missing_count += 1
            continue

        if not is_encrypted:
            src_hash = get_file_hash(src, algo="md5")
            tgt_hash = get_file_hash(tgt, algo="md5")
            if src_hash != tgt_hash:
                changed_count += 1
                if check_only:
                    print(f"[待更新] {title} ({item['course']})")
                    print(f"  源: {src}")
                    print(f"  目标: {tgt}")
                else:
                    os.makedirs(os.path.dirname(tgt), exist_ok=True)
                    shutil.copy2(src, tgt)
                    print(f"[已更新] {title} -> {item['target']}")
            else:
                print(f"[一致] {title}")
            continue

        src_sha256 = get_file_hash(src, algo="sha256")
        if os.path.exists(tgt) and encrypted_sources.get(item["target"]) == src_sha256:
            print(f"[一致] {title} (加密)")
            continue

        changed_count += 1
        if check_only:
            print(f"[待更新(加密)] {title} ({item['course']})")
            print(f"  源: {src}")
            print(f"  目标: {tgt}")
            continue

        if cached_password is None:
            if password_provider is not None:
                cached_password = password_provider()
            else:
                cached_password = prompt_password("请输入加密口令（用于本次加密同步）: ", confirm=True)

        encrypt_file(
            src_path=src,
            tgt_path=tgt,
            password=cached_password,
            title=title,
            doc_id=item.get("doc_id") or build_doc_id(item["target"]),
            back_href=item.get("back_href", "./"),
            back_label=item.get("back_label", item.get("course", "返回")),
        )
        encrypted_sources[item["target"]] = src_sha256
        state_dirty = True
        print(f"[已加密更新] {title} -> {item['target']}")

    if state_dirty and not check_only:
        save_state(state_file, state)

    print("\n" + "=" * 40)
    if check_only:
        print(f"检查完成：{changed_count} 个文件待更新，{missing_count} 个源文件缺失。")
    else:
        print(f"同步完成：已更新 {changed_count} 个文件，{missing_count} 个源文件缺失。")

    return changed_count, missing_count


def main() -> None:
    check_only = "--check" in sys.argv
    try:
        sync_repo(REPO_ROOT, check_only=check_only)
    except FileNotFoundError as err:
        print(err)
        sys.exit(1)


if __name__ == "__main__":
    main()
