#!/usr/bin/env python3
"""共用记忆库并发安全提交与推送工具。

多 Agent（如 Herdr 并行成员）同时写 ~/.agents/memory/ 时，直接各自 git commit && git push
容易撞上索引锁或远端 non-fast-forward 拒绝。本脚本用文件排他锁串行化：
  1. 校验静态体检（memory-lint.py），有错误直接中止；
  2. 有未提交改动时提交（需提供 -m）；
  3. git pull --rebase --autostash origin <branch>；
  4. git push origin <branch>（若遇远端并发拒绝，自动再 rebase 重试一次）。

用法：
  python3 ~/.agents/memory/memory-sync.py -m "docs(web-v1): 记录某排查根因"
  python3 ~/.agents/memory/memory-sync.py --push-only     # 仅同步并推送本地已有提交
"""
from __future__ import annotations

import argparse
import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

MEMORY_ROOT = Path(__file__).resolve().parent
LINT_SCRIPT = MEMORY_ROOT / "memory-lint.py"
LOCK_FILE = MEMORY_ROOT / ".git" / "memory-sync.lock"
LOCK_TIMEOUT_S = 60.0
MAX_PUSH_ATTEMPTS = 2


def _git(*args: str, check: bool = True, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        ["git", "-C", str(MEMORY_ROOT), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} 失败（exit {res.returncode}）：{detail}")
    return res


def _acquire_lock(lock_path: Path, timeout_s: float = LOCK_TIMEOUT_S):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("w", encoding="utf-8")
    deadline = time.monotonic() + max(1.0, timeout_s)
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            handle.write(f"{os.getpid()}\n")
            handle.flush()
            return handle
        except BlockingIOError:
            if time.monotonic() >= deadline:
                handle.close()
                raise TimeoutError(f"等待记忆库并发锁超时（>{timeout_s:.0f}s）：{lock_path}")
            time.sleep(0.2)


def _current_branch() -> str:
    out = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not out or out == "HEAD":
        raise RuntimeError("当前记忆库处于游离 HEAD，请先切回 main 分支")
    return out


def _run_lint() -> None:
    res = subprocess.run(
        [sys.executable, str(LINT_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stdout + "\n" + res.stderr).strip()
        raise RuntimeError(f"memory-lint.py 体检未通过，已拒绝提交：\n{detail}")


def _pull_rebase(remote: str, branch: str) -> None:
    res = _git("pull", "--rebase", "--autostash", remote, branch, check=False, timeout=60)
    if res.returncode == 0:
        return
    # 若 rebase 冲突，先还原工作区再报明确错误，避免把仓库留在半冲突状态
    if (MEMORY_ROOT / ".git" / "rebase-merge").exists() or (MEMORY_ROOT / ".git" / "rebase-apply").exists():
        _git("rebase", "--abort", check=False)
    detail = (res.stderr or res.stdout or "").strip()
    raise RuntimeError(f"git pull --rebase 失败（已回退 rebase）：{detail}")


def sync_memory(*, message: str = "", paths: list[str] | None = None, remote: str = "origin", push_only: bool = False) -> str:
    lock_handle = _acquire_lock(LOCK_FILE)
    try:
        _run_lint()
        branch = _current_branch()

        status_args = ["status", "--porcelain"]
        if paths:
            status_args.extend(["--", *paths])
        dirty = bool(_git(*status_args).stdout.strip())

        committed_sha = ""
        if dirty:
            if push_only:
                raise RuntimeError("工作区有未提交改动，--push-only 模式已中止；请传 -m 提交")
            if not message.strip():
                raise RuntimeError("工作区有未提交改动，必须提供提交说明（-m）")
            if paths:
                _git("add", "--", *paths)
            else:
                _git("add", "-A")
            # 确认暂存区确实有改动（避免仅有被忽略文件时打空提交）
            if _git("diff", "--cached", "--quiet", check=False).returncode != 0:
                _git("commit", "-m", message.strip())
                committed_sha = _git("rev-parse", "--short", "HEAD").stdout.strip()

        for attempt in range(1, MAX_PUSH_ATTEMPTS + 1):
            _pull_rebase(remote, branch)
            push = _git("push", remote, branch, check=False, timeout=60)
            if push.returncode == 0:
                head_sha = _git("rev-parse", "--short", "HEAD").stdout.strip()
                action = f"已提交 {committed_sha} 并推送" if committed_sha else "已同步并推送"
                return f"{action}：{remote}/{branch} @ {head_sha}"
            detail = (push.stderr or push.stdout or "").strip()
            if attempt < MAX_PUSH_ATTEMPTS and any(
                tok in detail.lower() for tok in ("non-fast-forward", "fetch first", "rejected", "stale info")
            ):
                continue
            raise RuntimeError(f"git push 失败：{detail}")
        raise RuntimeError("git push 重试次数耗尽")
    finally:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
        finally:
            lock_handle.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="共用记忆库并发安全提交与推送")
    parser.add_argument("-m", "--message", default="", help="Git 提交说明（有改动时必填）")
    parser.add_argument("--path", action="append", default=[], help="仅暂存并提交指定相对路径（可重复）")
    parser.add_argument("--remote", default="origin", help="远端名称（默认 origin）")
    parser.add_argument("--push-only", action="store_true", help="仅体检、rebase 并推送本地已有提交")
    opts = parser.parse_args(argv)
    try:
        print(sync_memory(message=opts.message, paths=opts.path or None, remote=opts.remote, push_only=opts.push_only))
        return 0
    except (RuntimeError, TimeoutError, OSError, subprocess.SubprocessError) as exc:
        print(f"memory-sync 失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
