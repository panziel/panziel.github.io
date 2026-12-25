#!/usr/bin/env python3
"""
同步脚本：依据 sync-map.json（及可选的本地私有配置 sync-map.local.json）
将课程讲义与静态工具站点同步至本仓库；支持 encrypted=true 条目的本地静态加密同步，
以及 type=directory 条目的按需构建、目录镜像同步与计数更新。
用法：
  python3 scripts/sync.py         # 同步更新有变化的文件与静态站点
  python3 scripts/sync.py --check # 仅检查是否有更新，不执行写入
"""

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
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


def collect_dir_manifest(directory: str, algo: str = "sha256") -> dict[str, str]:
    """返回目录下所有文件的 {相对POSIX路径: 哈希} 映射。"""
    manifest: dict[str, str] = {}
    if not os.path.isdir(directory):
        return manifest
    for root, dirs, files in os.walk(directory):
        dirs.sort()
        files.sort()
        for name in files:
            full_path = os.path.join(root, name)
            rel_path = os.path.relpath(full_path, directory).replace(os.sep, "/")
            manifest[rel_path] = get_file_hash(full_path, algo=algo) or ""
    return manifest


def compute_paths_digest(base_dir: str, rel_paths: list[str]) -> str | None:
    """对一组相对文件/目录路径计算稳定 SHA-256 摘要，任一关键输入变动都会触发变更。"""
    h = hashlib.sha256()
    found_any = False
    for rel in sorted(rel_paths):
        full = os.path.join(base_dir, rel)
        if os.path.isfile(full):
            found_any = True
            h.update(f"F:{rel}:{get_file_hash(full, 'sha256')}\n".encode("utf-8"))
        elif os.path.isdir(full):
            found_any = True
            manifest = collect_dir_manifest(full, algo="sha256")
            for sub_rel, file_hash in sorted(manifest.items()):
                h.update(f"D:{rel}/{sub_rel}:{file_hash}\n".encode("utf-8"))
    return h.hexdigest() if found_any else None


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
        return {"encrypted_sources": {}, "directory_sources": {}}
    data = load_json(state_file)
    if "encrypted_sources" not in data or not isinstance(data["encrypted_sources"], dict):
        data["encrypted_sources"] = {}
    if "directory_sources" not in data or not isinstance(data["directory_sources"], dict):
        data["directory_sources"] = {}
    return data


def save_state(state_file: str, state: dict) -> None:
    with open(state_file, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


def compute_count_update(repo_root: str, item: dict) -> tuple[str, str, str] | None:
    """计算计数更新规则的新旧文本，若需修改返回 (目标文件路径, 新内容, 计数文本)。"""
    rule = item.get("count_update")
    if not rule:
        return None
    source_root = item["_source_root"]
    pattern = os.path.join(source_root, rule["source_glob"])
    excluded = set(rule.get("exclude", []))
    item_regex = re.compile(rule["item_regex"], re.MULTILINE)
    count = 0
    for file_path in sorted(glob.glob(pattern)):
        if os.path.basename(file_path) in excluded or not os.path.isfile(file_path):
            continue
        with open(file_path, "r", encoding="utf-8") as f:
            count += len(item_regex.findall(f.read()))

    target_file = os.path.join(repo_root, rule["file"])
    if not os.path.exists(target_file):
        return None
    with open(target_file, "r", encoding="utf-8") as f:
        original = f.read()

    replace_regex = re.compile(rule["replace_regex"])
    updated, subs = replace_regex.subn(lambda m: f"{count}{m.group(2)}", original, count=1)
    if subs == 0 or updated == original:
        return None
    return target_file, updated, str(count)


def sync_directory_entry(
    repo_root: str,
    item: dict,
    directory_sources: dict,
    check_only: bool,
) -> tuple[bool, bool, bool]:
    """同步目录型静态项目，返回 (changed, missing, state_dirty)。"""
    source_root = item["_source_root"]
    src_dir = os.path.join(source_root, item["source"])
    tgt_dir = os.path.join(repo_root, item["target"])
    title = item.get("title", item["target"])
    build_cmd = item.get("build_cmd")
    watch_paths = item.get("watch_paths")
    clean = bool(item.get("clean", True))

    if not os.path.isdir(source_root):
        print(f"[缺失源项目] {title}\n  -> {source_root}")
        return False, True, False

    watch_digest = compute_paths_digest(source_root, watch_paths) if watch_paths else None
    recorded_digest = directory_sources.get(item["target"])
    source_changed = watch_digest is not None and watch_digest != recorded_digest

    if not build_cmd and not os.path.isdir(src_dir):
        print(f"[缺失源目录] {title}\n  -> {src_dir}")
        return False, True, False

    count_patch = compute_count_update(repo_root, item)

    if check_only:
        src_manifest = collect_dir_manifest(src_dir) if os.path.isdir(src_dir) else None
        tgt_manifest = collect_dir_manifest(tgt_dir)
        dir_diff = src_manifest is None or src_manifest != tgt_manifest
        if source_changed or dir_diff or count_patch is not None:
            print(f"[待更新(目录)] {title} ({item.get('course', '')})")
            print(f"  源项目: {source_root}")
            print(f"  目标: {tgt_dir}")
            return True, False, False
        print(f"[一致] {title} (目录)")
        return False, False, False

    if build_cmd and (source_changed or not os.path.isdir(src_dir)):
        print(f"[构建中] {title}: {' '.join(build_cmd)}")
        result = subprocess.run(build_cmd, cwd=source_root, capture_output=True, text=True)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"构建失败 ({title}): {detail}")

    if not os.path.isdir(src_dir):
        print(f"[缺失构建产物目录] {title}\n  -> {src_dir}")
        return False, True, False

    src_manifest = collect_dir_manifest(src_dir)
    tgt_manifest = collect_dir_manifest(tgt_dir)
    changed = False
    state_dirty = False

    if src_manifest != tgt_manifest:
        os.makedirs(tgt_dir, exist_ok=True)
        for rel_path, src_hash in src_manifest.items():
            if tgt_manifest.get(rel_path) != src_hash:
                src_file = os.path.join(src_dir, *rel_path.split("/"))
                tgt_file = os.path.join(tgt_dir, *rel_path.split("/"))
                os.makedirs(os.path.dirname(tgt_file), exist_ok=True)
                shutil.copy2(src_file, tgt_file)
                changed = True
        if clean:
            stale_files = sorted(set(tgt_manifest) - set(src_manifest))
            for rel_path in stale_files:
                os.remove(os.path.join(tgt_dir, *rel_path.split("/")))
                changed = True
            for walk_root, dirs, files in os.walk(tgt_dir, topdown=False):
                if walk_root != tgt_dir and not dirs and not files:
                    os.rmdir(walk_root)

    if count_patch is not None:
        target_file, updated_text, count_text = count_patch
        with open(target_file, "w", encoding="utf-8") as f:
            f.write(updated_text)
        changed = True
        print(f"[已更新计数] {title} -> {count_text}")

    if watch_digest is not None and recorded_digest != watch_digest:
        directory_sources[item["target"]] = watch_digest
        state_dirty = True

    if changed:
        print(f"[已更新(目录)] {title} -> {item['target']} ({len(src_manifest)} 个文件)")
    else:
        print(f"[一致] {title} (目录)")

    return changed, False, state_dirty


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
    directory_sources = state["directory_sources"]

    print(f"仓库根目录: {repo_root}\n")

    changed_count = 0
    missing_count = 0
    cached_password = None
    state_dirty = False

    for item in entries:
        if item.get("type") == "directory":
            changed, missing, dirty = sync_directory_entry(
                repo_root, item, directory_sources, check_only
            )
            if changed:
                changed_count += 1
            if missing:
                missing_count += 1
            if dirty:
                state_dirty = True
            continue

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
        print(f"检查完成：{changed_count} 个条目待更新，{missing_count} 个源文件缺失。")
    else:
        print(f"同步完成：已更新 {changed_count} 个条目，{missing_count} 个源文件缺失。")

    return changed_count, missing_count


def main() -> None:
    check_only = "--check" in sys.argv
    try:
        sync_repo(REPO_ROOT, check_only=check_only)
    except (FileNotFoundError, RuntimeError) as err:
        print(err)
        sys.exit(1)


if __name__ == "__main__":
    main()
