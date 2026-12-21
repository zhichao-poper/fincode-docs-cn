#!/usr/bin/env python3
"""检查 fincode 官方 OpenAPI 与指南是否发生变化，不自动覆盖人工翻译基线。

OpenAPI 有变化时，同时列出原文新增、修改、删除的文本位置（JSON Pointer）。
译文按位置或字段名对应原文，原文改了而译文没改时生成与校验都不会报错，
所以更新快照时必须逐条核对这里列出的位置对应的中文。

指南按 sync_guides.py 的方式读取官方 Nuxt Content 数据库，只比较正文
（body、text、toc），不比较 meta、createdAt、updatedAt、$loki：
这些字段每次上游重新发布都会变，比较它们会让检查永远报变化。
OpenAPI 与指南任意一边有变化，退出码都是 1。
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source" / "fincode-openapi.ja.yml"
URL = "https://docs.fincode.jp/assets/api/fincode-openapi.yml"
TRANSLATABLE_KEYS = {"title", "summary", "description"}
PREVIEW_LENGTH = 80
GUIDE_SNAPSHOT = ROOT / "source" / "payment-guides.ja.json"
GUIDE_HOME_URL = "https://docs.fincode.jp/payment/fraud_protection"
GUIDE_ASSET_ORIGIN = "https://docs.fincode.jp"
# 只比较正文；时间戳与内部编号每次发布都会变
GUIDE_CONTENT_KEYS = ("body", "text", "toc")
# 上游有、但 guide_manifest.py 当前未收录的页面（错误码列表；用户 2026-11-24 决定不收录，站内链接指向官方日文页）。
# 这里列出的页面正文变化不会报；其他新出现的清单外页面会报变化
GUIDE_KNOWN_UNLISTED = {"/develop_support/error/index"}
USER_AGENT = "fincode-docs-cn-upstream-check/1.0"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_pointer_part(part: str) -> str:
    return part.replace("~", "~0").replace("/", "~1")


def collect_texts(value: Any, pointer: str = "", result: dict[str, str] | None = None) -> dict[str, str]:
    """收集所有需要翻译的文本，键为 JSON Pointer。"""
    if result is None:
        result = {}
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{pointer}/{encode_pointer_part(str(key))}"
            if isinstance(item, str) and (key in TRANSLATABLE_KEYS or str(key).startswith("x-description-")):
                result[child] = item
            else:
                collect_texts(item, child, result)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            collect_texts(item, f"{pointer}/{index}", result)
    return result


def preview(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= PREVIEW_LENGTH else flat[:PREVIEW_LENGTH] + "…"


def report_text_changes(local: bytes, remote: bytes) -> None:
    try:
        import yaml
    except ImportError:
        print("未安装 PyYAML，跳过原文改动位置的列表。")
        return
    old = collect_texts(yaml.safe_load(local))
    new = collect_texts(yaml.safe_load(remote))
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(key for key in old.keys() & new.keys() if old[key] != new[key])
    print()
    print(f"原文文本改动：新增 {len(added)} 处，修改 {len(changed)} 处，删除 {len(removed)} 处")
    print("修改的位置即使生成与校验都通过，对应中文也可能已经过期，必须逐条核对。")
    for title, keys, source in (("新增", added, new), ("修改", changed, new), ("删除", removed, old)):
        for key in keys:
            print(f"- [{title}] {key}")
            if title == "修改":
                print(f"    旧：{preview(old[key])}")
            print(f"    {'新' if title != '删除' else '旧'}：{preview(source[key])}")


def fetch(url: str, timeout: int = 30) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def check_openapi() -> bool:
    """返回 True 表示 OpenAPI 有变化。"""
    remote = fetch(URL)
    local = SOURCE.read_bytes()
    local_hash = sha256(local)
    remote_hash = sha256(remote)
    if local_hash != remote_hash:
        print(f"上游 OpenAPI 已变化：local={local_hash} remote={remote_hash}")
        print("请先审阅差异，再更新 source 快照并补充人工译文。")
        report_text_changes(local, remote)
        return True
    print(f"上游 OpenAPI 未变化：sha256={local_hash}")
    return False


def guide_content(document: dict[str, Any]) -> str:
    return json.dumps({key: document.get(key) for key in GUIDE_CONTENT_KEYS}, ensure_ascii=False, sort_keys=True)


def check_guides() -> bool:
    """返回 True 表示清单内指南的正文有变化，或上游出现了新的清单外页面。"""
    home = fetch(GUIDE_HOME_URL).decode("utf-8")
    match = re.search(r'dbHash:"([a-f0-9]+)"', home)
    if not match:
        raise RuntimeError("无法从 fincode 页面确定 Nuxt Content 数据库版本")
    db_hash = match.group(1)
    database = json.loads(fetch(f"{GUIDE_ASSET_ORIGIN}/_nuxt/content/db-{db_hash}.json", timeout=60))
    remote = {
        item.get("path"): item
        for collection in database.get("_collections", [])
        for item in collection.get("_data", [])
    }
    snapshot = json.loads(GUIDE_SNAPSHOT.read_text(encoding="utf-8"))
    local = {page["sourcePath"]: page["document"] for page in snapshot["pages"]}

    changed = sorted(path for path in local if path in remote and guide_content(local[path]) != guide_content(remote[path]))
    removed = sorted(path for path in local if path not in remote)
    unlisted = sorted(path for path in remote.keys() - local.keys() - GUIDE_KNOWN_UNLISTED if path)
    if not (changed or removed or unlisted):
        print(f"上游指南未变化：清单页面 {len(local)} 个正文一致（Nuxt Content {db_hash}）")
        return False
    print(f"上游指南已变化（Nuxt Content {db_hash}）：正文修改 {len(changed)} 页，上游删除 {len(removed)} 页，新的清单外页面 {len(unlisted)} 页")
    print("请先运行 sync_guides.py 更新快照，再逐页核对对应中文；新页面需决定是否加入 guide_manifest.py。")
    for title, paths in (("修改", changed), ("删除", removed), ("清单外新页面", unlisted)):
        for path in paths:
            print(f"- [{title}] {path}")
    return True


def main() -> None:
    openapi_changed = check_openapi()
    guides_changed = check_guides()
    if openapi_changed or guides_changed:
        sys.exit(1)


if __name__ == "__main__":
    main()
