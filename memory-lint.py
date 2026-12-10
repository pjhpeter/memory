#!/usr/bin/env python3
"""共用记忆库零 Token 静态体检脚本（类似全局规则的 check.sh）。

检查项：
1. 索引 1:1 一致性（缺失文件、孤儿文件、重复索引、超 200 行硬上限）
2. 跨条目 [[wikilink]] 完整性（支持同项目与 _global/）
3. Frontmatter 规范（name/description/type 合法、created_by/updated_by 统一规范作者名，禁止非标别名）
4. 体积与可读性告警（单条 >3KB 告警 / >6KB 报错、单项目 >60 条告警、_global >15 条告警、索引行超 160 字告警）
5. 可选 anchors 代码锚点校验（frontmatter 中若写了 anchors: [path1, path2]，核对本地仓库对应文件是否仍存在）

用法：
  python3 ~/.agents/memory/memory-lint.py [--project <名>] [--strict] [--json]
退出码：0=通过（允许 warning）；1=存在 error（--strict 时 warning 也返回 1）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

MEMORY_ROOT = Path(__file__).resolve().parent
GLOBAL_PROJECT = "_global"
VALID_TYPES = frozenset({"user", "feedback", "project", "reference"})
BANNED_AUTHORS = {"agy": "antigravity"}
MAX_INDEX_LINES = 200
WARN_PROJECT_ENTRIES = 60
WARN_GLOBAL_ENTRIES = 15
WARN_INDEX_LINE_CHARS = 160
WARN_ENTRY_BYTES = 3072
ERR_ENTRY_BYTES = 6144
LINK_RE = re.compile(r"\(([^)]+\.md)\)")
WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")


def _discover_local_repo(project: str) -> Path | None:
    """按常见位置查找项目本地仓库，用于核对可选 anchors 路径。"""
    if project == GLOBAL_PROJECT:
        return None
    if project == "team-up":
        p = Path.home() / ".hwf"
        return p if p.is_dir() else None
    code_root = Path.home() / "code"
    direct = code_root / project
    if direct.is_dir():
        return direct
    if code_root.is_dir():
        for child in sorted(code_root.iterdir()):
            if child.is_dir() and child.name.startswith(project + "-") and (child / ".git").exists():
                return child
    return None


def _parse_frontmatter(text: str) -> tuple[dict[str, object] | None, list[str]]:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        return None, []
    block = match.group(1)
    data: dict[str, object] = {}
    anchors: list[str] = []
    in_anchors = False
    for raw_line in block.splitlines():
        if re.match(r"^\s*anchors:\s*\[(.*)\]\s*$", raw_line):
            inner = re.match(r"^\s*anchors:\s*\[(.*)\]\s*$", raw_line).group(1)
            anchors.extend(item.strip().strip("'\"") for item in inner.split(",") if item.strip())
            in_anchors = False
            continue
        if re.match(r"^\s*anchors:\s*$", raw_line):
            in_anchors = True
            continue
        if in_anchors:
            item_m = re.match(r"^\s*-\s+(.+?)\s*$", raw_line)
            if item_m:
                anchors.append(item_m.group(1).strip().strip("'\""))
                continue
            in_anchors = False
        kv = re.match(r"^\s*([a-zA-Z0-9_]+):\s*(.+?)\s*$", raw_line)
        if kv:
            data[kv.group(1)] = kv.group(2).strip().strip("'\"")
    return data, anchors


def lint_memory(projects_filter: list[str] | None = None) -> dict[str, object]:
    all_projects = sorted(
        d.name for d in MEMORY_ROOT.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name != "skills" and (d / "MEMORY.md").is_file()
    )
    if projects_filter:
        projects = [p for p in all_projects if p in projects_filter]
    else:
        projects = all_projects

    global_stems = set()
    gdir = MEMORY_ROOT / GLOBAL_PROJECT
    if gdir.is_dir():
        global_stems = {f.stem for f in gdir.glob("*.md") if f.name != "MEMORY.md"}

    errors: list[str] = []
    warnings: list[str] = []
    summary: list[dict[str, object]] = []

    for proj in projects:
        pdir = MEMORY_ROOT / proj
        mem_path = pdir / "MEMORY.md"
        idx_lines = [line for line in mem_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        idx_files = []
        for lineno, line in enumerate(idx_lines, 1):
            m = LINK_RE.search(line)
            if m:
                idx_files.append(m.group(1))
            if len(line) > WARN_INDEX_LINE_CHARS:
                warnings.append(f"{proj}/MEMORY.md:{lineno} 索引行过长（{len(line)} 字，建议 ≤{WARN_INDEX_LINE_CHARS}）")

        if len(idx_lines) > MAX_INDEX_LINES:
            errors.append(f"{proj}/MEMORY.md 超过 {MAX_INDEX_LINES} 行硬上限（当前 {len(idx_lines)} 行）")

        disk_files = sorted(f.name for f in pdir.glob("*.md") if f.name != "MEMORY.md")
        disk_set = set(disk_files)
        idx_set = set(idx_files)
        stems = {f[:-3] for f in disk_files} | global_stems

        for missing in sorted(idx_set - disk_set):
            errors.append(f"{proj}/MEMORY.md 引用了不存在的文件：{missing}")
        for orphan in sorted(disk_set - idx_set):
            errors.append(f"{proj}/{orphan} 未登记在 MEMORY.md 索引中")
        if len(idx_files) != len(idx_set):
            dups = sorted({x for x in idx_files if idx_files.count(x) > 1})
            errors.append(f"{proj}/MEMORY.md 存在重复索引：{', '.join(dups)}")

        if proj == GLOBAL_PROJECT and len(disk_files) > WARN_GLOBAL_ENTRIES:
            warnings.append(f"{proj} 条目总数 {len(disk_files)} 超出上限（规则要求严控 ≤{WARN_GLOBAL_ENTRIES} 条，请合并或迁回项目）")
        elif proj != GLOBAL_PROJECT and len(disk_files) > WARN_PROJECT_ENTRIES:
            warnings.append(f"{proj} 条目总数 {len(disk_files)} 偏多（建议 ≤{WARN_PROJECT_ENTRIES}，考虑整理/升格）")

        local_repo = _discover_local_repo(proj)
        total_bytes = mem_path.stat().st_size

        for fn in disk_files:
            fp = pdir / fn
            sz = fp.stat().st_size
            total_bytes += sz
            text = fp.read_text(encoding="utf-8")

            if sz > ERR_ENTRY_BYTES:
                errors.append(f"{proj}/{fn} 体积过大（{sz} B > {ERR_ENTRY_BYTES} B），请拆解或瘦身")
            elif sz > WARN_ENTRY_BYTES:
                warnings.append(f"{proj}/{fn} 偏大（{sz} B > {WARN_ENTRY_BYTES} B），建议控制在 2–3KB 内")

            fm, anchors = _parse_frontmatter(text)
            if fm is None:
                errors.append(f"{proj}/{fn} 缺少 YAML frontmatter")
            else:
                if not fm.get("name"):
                    errors.append(f"{proj}/{fn} frontmatter 缺少 name")
                if not fm.get("description"):
                    errors.append(f"{proj}/{fn} frontmatter 缺少 description")
                tval = str(fm.get("type") or "")
                if tval not in VALID_TYPES:
                    errors.append(f"{proj}/{fn} frontmatter type 非法：{tval!r}")
                for key in ("created_by", "updated_by"):
                    aval = str(fm.get(key) or "")
                    if not aval:
                        errors.append(f"{proj}/{fn} frontmatter 缺少 {key}")
                    elif aval in BANNED_AUTHORS:
                        errors.append(f"{proj}/{fn} {key} 使用了非标别名 {aval!r}，请统一改为 {BANNED_AUTHORS[aval]!r}")

            # 仅在正文（frontmatter 之后）检查 [[wikilink]]
            body = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S)
            for m in WIKILINK_RE.finditer(body):
                target = m.group(1)
                if target not in stems:
                    warnings.append(f"{proj}/{fn} 存在未解析内链 [[{target}]]")

            if anchors and local_repo:
                for anchor in anchors:
                    if not (local_repo / anchor).exists():
                        warnings.append(f"{proj}/{fn} 绑定代码锚点已不存在：{anchor}（仓库 {local_repo.name}）")

        summary.append({
            "project": proj,
            "entries": len(disk_files),
            "index_bytes": mem_path.stat().st_size,
            "total_bytes": total_bytes,
        })

    return {
        "ok": not errors,
        "projects": summary,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="共用记忆库零 Token 静态体检工具")
    parser.add_argument("--project", action="append", help="仅检查指定项目（可重复传参）")
    parser.add_argument("--strict", action="store_true", help="有 warning 时也返回退出码 1")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出体检报告")
    opts = parser.parse_args(argv)

    result = lint_memory(opts.project)
    if opts.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for row in result["projects"]:
            print(
                f"  {row['project']:14s} | {row['entries']:3d} 条 | 索引 {row['index_bytes']:5d} B | 总计 {row['total_bytes']:6d} B"
            )
        if result["errors"]:
            print(f"\n❌ 发现 {len(result['errors'])} 项错误：")
            for e in result["errors"]:
                print(f"  - {e}")
        if result["warnings"]:
            print(f"\n⚠️ 发现 {len(result['warnings'])} 项提醒：")
            for w in result["warnings"]:
                print(f"  - {w}")
        if not result["errors"] and not result["warnings"]:
            print("\n✓ 记忆库静态体检全部通过，0 错误 0 提醒")
        elif not result["errors"]:
            print("\n✓ 记忆库静态体检通过（0 错误）")

    if result["errors"]:
        return 1
    if opts.strict and result["warnings"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
