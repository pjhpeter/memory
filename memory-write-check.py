#!/usr/bin/env python3
"""回合结束前的记忆检查：本轮用户消息像是纠正、偏好或决策，而对应项目记忆库没有任何新改动时，返回拦截理由。

用法：
  memory-write-check.py omp --transcript <会话 jsonl> --cwd <目录>   需要拦截时输出理由文本
  memory-write-check.py codex-stop                                 从 stdin 读 Codex Stop hook JSON
  memory-write-check.py factory-stop                               从 stdin 读 Factory Droid Stop hook JSON
  memory-write-check.py claude-stop                                从 stdin 读 Claude Code Stop hook JSON
  memory-write-check.py antigravity-stop                           从 stdin 读 Antigravity Stop hook JSON
同一条用户消息只拦一次：omp 由扩展记录，Codex / Factory / Claude 靠 stop_hook_active，Antigravity 靠 continuationActive。任何异常都放行。
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime

MEMORY_ROOT = os.path.dirname(os.path.abspath(__file__))
GLOBAL_PROJECT = "_global"
# 调度者派活的长指令里也常有「必须」「统一」，人工纠正一般较短，超过这个长度不检查。
MAX_MESSAGE_CHARS = 500
SIGNALS = re.compile(
    r"记住|记下|以后|下次|每次|一律|统一|永远|总是|不要再|别再|再也别|不对|错了|搞错|说过|"
    r"应该(是|用|先|改)|我(喜欢|希望|习惯|偏好|要求)|决定|定了|就这么|就按|拍板|踩坑|原来是|根因"
)
SKIP_MARK = "无需记忆"
SYSTEM_REMINDER = re.compile(r"<system-reminder>.*?(</system-reminder>|$)", re.S)
USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
COMPACTION_PREFIXES = (
    "对话历史已被压缩",
    "This session is being continued from a previous conversation",
)
HERDR_TEAM_NAME_RE = re.compile(r"^(?:i\d+|new|delivery)-")
HERDR_TEAM_PROMPT_PREFIXES = (
    "[GitLab 收件箱]",
    "你是这项需求的 Herdr 调度者",
)
DREAM_SUBJECTS = ("dream 整理", "升格清单处理")

_RESOLVER_CACHE = None


def is_herdr_team_pane(user, cwd):
    """Herdr 团队成员与调度者窗格由协议和调度者驱动，不做交互式回合末尾记忆检查，避免把成员主汇报顶成「无需记忆」。"""
    stripped = (user or "").lstrip()
    if stripped.startswith(HERDR_TEAM_PROMPT_PREFIXES):
        return True
    # 先查 worktree 路径（不依赖 HERDR_ENV 环境变量是否透传）
    wt_root = os.path.realpath(os.environ.get("HWF_WORKTREE_ROOT") or os.path.expanduser("~/.herdr/worktrees"))
    if cwd:
        real_cwd = os.path.realpath(cwd)
        if real_cwd == wt_root or real_cwd.startswith(wt_root + os.sep):
            return True
    if os.environ.get("HERDR_ENV") != "1":
        return False
    pane_id = os.environ.get("HERDR_PANE_ID") or ""
    hwf_home = os.environ.get("HWF_HOME") or os.path.expanduser("~/.hwf")
    state_dir = os.environ.get("HWF_STATE_DIR") or os.path.join(hwf_home, "state")
    if pane_id:
        members_path = os.path.join(state_dir, "members.json")
        try:
            with open(members_path, encoding="utf-8") as handle:
                members = json.load(handle)
            if isinstance(members, dict) and pane_id in members:
                return True
        except (OSError, ValueError):
            pass
        # 仅在确实存在活跃调度者状态文件或 pane 在调度者名册内时再查 herdr，避免普通终端 tab 每次起子进程。
        sched_hint = os.path.join(state_dir, "schedulers.json")
        if os.path.isfile(sched_hint):
            try:
                if pane_id in open(sched_hint, encoding="utf-8").read():
                    return True
            except OSError:
                pass
        herdr_bin = os.environ.get("HERDR_DISCOVERY_BIN") or os.environ.get("HERDR_BIN_PATH") or "herdr"
        try:
            proc = subprocess.run(
                [herdr_bin, "agent", "list"], capture_output=True, text=True, timeout=2, check=False
            )
            if proc.returncode == 0 and proc.stdout.strip():
                agents = json.loads(proc.stdout).get("result", {}).get("agents", [])
                for agent in agents:
                    if agent.get("pane_id") == pane_id:
                        name = str(agent.get("name") or "")
                        return bool(HERDR_TEAM_NAME_RE.match(name))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return False


def load_resolver():
    global _RESOLVER_CACHE
    if _RESOLVER_CACHE is None:
        spec = importlib.util.spec_from_file_location("memory_context", os.path.join(MEMORY_ROOT, "memory-context.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _RESOLVER_CACHE = module.resolve_project
    return _RESOLVER_CACHE


def parse_time(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type", "text") in ("text", "input_text", "output_text")
        )
    return ""


def _is_compaction_notice(text):
    return (text or "").lstrip().startswith(COMPACTION_PREFIXES)


def read_omp(path):
    """返回 (最后一条真实用户消息, 时间戳, 之后最后一条助手文本)。"""
    user, at, assistant = None, None, ""
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") or {}
            if entry.get("type") != "message":
                continue
            if message.get("role") == "user" and message.get("attribution", "user") == "user":
                txt = text_of(message.get("content")).strip()
                if txt and not _is_compaction_notice(txt):
                    user, at, assistant = txt, entry.get("timestamp"), ""
            elif message.get("role") == "assistant":
                text = text_of(message.get("content"))
                if text.strip():
                    assistant = text
    return user, at, assistant


def read_codex(path):
    user, at = None, None
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            payload = entry.get("payload") or {}
            item = payload.get("item") or {}
            if payload.get("type") == "item_completed" and item.get("type") == "UserMessage":
                txt = text_of(item.get("content")).strip()
                if txt and not _is_compaction_notice(txt):
                    user, at = txt, entry.get("timestamp")
    return user, at


def read_factory(path):
    """Factory 会话里 role=user 的还有 hook 记录、工具结果和压缩摘要，只认用户亲手发的文本。"""
    user, at, assistant = None, None, ""
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") or {}
            if entry.get("type") != "message":
                continue
            if message.get("role") == "assistant":
                text = text_of(message.get("content"))
                if text.strip():
                    assistant = text
                continue
            if message.get("role") != "user" or message.get("hookEventName") or message.get("visibility") == "llm_only":
                continue
            text = SYSTEM_REMINDER.sub("", text_of(message.get("content"))).strip()
            if text and not _is_compaction_notice(text):
                user, at, assistant = text, entry.get("timestamp"), ""
    return user, at, assistant


def read_claude(path):
    """Claude Code 会话 jsonl：type=user（非 isMeta）取用户文本，type=assistant 取文本块。"""
    user, at, assistant = None, None, ""
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            etype = entry.get("type")
            message = entry.get("message") or {}
            if etype == "user" and not entry.get("isMeta"):
                content = message.get("content")
                # 忽略纯 tool_result 数组消息
                if isinstance(content, list) and all(
                    isinstance(part, dict) and part.get("type") == "tool_result" for part in content
                ):
                    continue
                text = SYSTEM_REMINDER.sub("", text_of(content)).strip()
                if text and not _is_compaction_notice(text):
                    user, at, assistant = text, entry.get("timestamp"), ""
            elif etype == "assistant":
                text = text_of(message.get("content")).strip()
                if text:
                    assistant = text
    return user, at, assistant


def read_antigravity(path):
    """Antigravity 会话优先读同目录未截断的 transcript_full.jsonl，用户消息取 <USER_REQUEST> 正文。"""
    full_path = os.path.join(os.path.dirname(path), "transcript_full.jsonl")
    target = full_path if os.path.isfile(full_path) else path
    user, at, assistant = None, None, ""
    with open(target, encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            step_type = entry.get("type")
            if step_type == "USER_INPUT" and entry.get("source", "USER_EXPLICIT") == "USER_EXPLICIT":
                raw = text_of(entry.get("content"))
                match = USER_REQUEST_RE.search(raw)
                text = (match.group(1) if match else raw).strip()
                if text and not _is_compaction_notice(text):
                    user, at, assistant = text, entry.get("created_at"), ""
            elif step_type == "PLANNER_RESPONSE":
                text = text_of(entry.get("content")).strip()
                if text:
                    assistant = f"{assistant}\n{text}".strip() if assistant else text
    return user, at, assistant


def memory_changed_since(timestamp, project):
    """仅检查当前项目目录与 _global/ 的实际记忆变动，排除空提交与其他项目/框架文件噪音。"""
    scope_paths = [p for p in (project, GLOBAL_PROJECT) if p and os.path.isdir(os.path.join(MEMORY_ROOT, p))]
    if not scope_paths:
        # 尚未建库的新项目：检查是否有新建的目标目录记忆文件
        status = subprocess.run(
            ["git", "-C", MEMORY_ROOT, "status", "--porcelain", "--", project],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        return any(line.strip().endswith(".md") for line in status.splitlines())

    status = subprocess.run(
        ["git", "-C", MEMORY_ROOT, "status", "--porcelain", "--", *scope_paths],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    if any(line.strip().endswith(".md") for line in status.splitlines()):
        return True

    # 用 --name-only 确保空提交（如历史 dream --allow-empty）不会误放行
    log = subprocess.run(
        [
            "git",
            "-C",
            MEMORY_ROOT,
            "log",
            "-20",
            "--format=@@%ct %s",
            "--name-only",
            "--",
            *scope_paths,
        ],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    cur_ts = 0
    cur_is_dream = False
    for line in log.splitlines():
        if line.startswith("@@"):
            parts = line[2:].split(" ", 1)
            cur_ts = int(parts[0])
            subj = parts[1] if len(parts) > 1 else ""
            cur_is_dream = any(mark in subj for mark in DREAM_SUBJECTS)
        elif line.strip().endswith(".md") and not cur_is_dream and cur_ts >= int(timestamp):
            return True
    return False


def check(user, at, assistant, cwd, *, project=None):
    if not user or at is None or len(user) > MAX_MESSAGE_CHARS:
        return ""
    if is_herdr_team_pane(user, cwd):
        return ""
    resolved = project or load_resolver()(cwd)
    if not resolved:
        return ""
    match = SIGNALS.search(user)
    if not match or SKIP_MARK in (assistant or ""):
        return ""
    if memory_changed_since(parse_time(at), resolved):
        return ""
    start = max(0, match.start() - 30)
    snippet = user[start : match.end() + 30].replace("\n", " ")
    index_exists = os.path.isfile(os.path.join(MEMORY_ROOT, resolved, "MEMORY.md"))
    bootstrap_hint = (
        "（先查有没有已有条目可以改；跨项目通用经验写进 ~/.agents/memory/_global/）"
        if index_exists
        else f"（本项目尚未建库：直接新建 ~/.agents/memory/{resolved}/MEMORY.md 与条目文件，并运行 `python3 ~/.agents/memory/memory-context.py --link-claude '{os.path.realpath(cwd)}'` 补齐 Claude Code 软链接）"
    )
    return (
        f"[记忆检查] 本轮用户的话里有像是纠正、偏好或决策的内容：「…{snippet}…」，但 {resolved}（及 _global）记忆库没有新改动。\n"
        f"如果其中有代码/文档里看不出来、且以后还用得上的长期经验，按 ~/.agents/rules/topics/11-memory.md 的格式写进 "
        f"~/.agents/memory/{resolved}/{bootstrap_hint}（单条精简 ≤2KB），在 MEMORY.md 补索引，然后提交并推送。\n"
        f"如果该内容已经或即将写入全局规则、仓库 AGENTS.md、PROTOCOL.md、skill 或只是本次一次性指令，不要重复记进记忆库，回复里写一句「{SKIP_MARK}」即可结束。"
    )


def main(argv):
    is_antigravity = argv[:1] == ["antigravity-stop"]
    wrote_json = False
    try:
        if argv[:1] == ["codex-stop"]:
            payload = json.load(sys.stdin)
            if payload.get("stop_hook_active") or not payload.get("transcript_path"):
                return 0
            user, at = read_codex(payload["transcript_path"])
            reason = check(user, at, payload.get("last_assistant_message") or "", payload.get("cwd") or os.getcwd())
            if reason:
                json.dump({"decision": "block", "reason": reason}, sys.stdout, ensure_ascii=False)
            return 0
        if argv[:1] == ["factory-stop"]:
            payload = json.load(sys.stdin)
            if payload.get("stop_hook_active") or not payload.get("transcript_path"):
                return 0
            user, at, assistant = read_factory(payload["transcript_path"])
            reason = check(user, at, assistant, payload.get("cwd") or os.getcwd())
            if reason:
                json.dump({"decision": "block", "reason": reason}, sys.stdout, ensure_ascii=False)
            return 0
        if argv[:1] == ["claude-stop"]:
            payload = json.load(sys.stdin)
            if payload.get("stop_hook_active") or not payload.get("transcript_path"):
                return 0
            user, at, assistant = read_claude(payload["transcript_path"])
            reason = check(user, at, assistant, payload.get("cwd") or os.getcwd())
            if reason:
                json.dump({"decision": "block", "reason": reason}, sys.stdout, ensure_ascii=False)
            return 0
        if is_antigravity:
            payload = json.load(sys.stdin)
            reason_code = payload.get("terminationReason")
            if (
                payload.get("continuationActive")
                or payload.get("fullyIdle") is False
                or (reason_code and reason_code != "NO_TOOL_CALL")
                or not payload.get("transcriptPath")
            ):
                json.dump({"decision": "stop"}, sys.stdout)
                wrote_json = True
                return 0
            user, at, assistant = read_antigravity(payload["transcriptPath"])
            resolver = load_resolver()
            candidates = [payload.get("cwd"), *(payload.get("workspacePaths") or [])]
            matched_cwd = None
            matched_proj = None
            for p in candidates:
                if p:
                    proj = resolver(p)
                    if proj:
                        matched_cwd, matched_proj = p, proj
                        break
            cwd = matched_cwd or next((p for p in candidates if p), os.getcwd())
            reason = check(user, at, assistant, cwd, project=matched_proj)
            out = {"decision": "continue", "reason": reason} if reason else {"decision": "stop"}
            json.dump(out, sys.stdout, ensure_ascii=False)
            wrote_json = True
            return 0
        if argv[:1] == ["omp"]:
            transcript = argv[argv.index("--transcript") + 1]
            cwd = argv[argv.index("--cwd") + 1] if "--cwd" in argv else os.getcwd()
            user, at, assistant = read_omp(transcript)
            reason = check(user, at, assistant, cwd)
            if reason:
                sys.stdout.write(json.dumps({"key": f"{at}", "reason": reason}, ensure_ascii=False))
    except Exception as error:  # 检查失败一律放行，不能卡住 Agent
        if is_antigravity and not wrote_json:
            sys.stdout.write('{"decision": "stop"}')
        sys.stderr.write(f"memory-write-check: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
