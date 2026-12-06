#!/usr/bin/env python3
"""按当前工作目录找到对应项目的共用记忆库，叠加 _global/ 跨项目记忆后输出注入上下文。

用法：
  memory-context.py --cwd <目录>               输出纯文本（omp 扩展与调试用）
  memory-context.py --link-claude <仓库目录>   为已建记忆的项目补齐 Claude Code 软链接
  memory-context.py codex-session-start        从 stdin 读 Codex SessionStart hook JSON
  memory-context.py factory-session-start      从 stdin 读 Factory SessionStart hook JSON
  memory-context.py claude-session-start       从 stdin 读 Claude Code SessionStart hook JSON
  memory-context.py antigravity-session-start  从 stdin 读 Antigravity SessionStart hook JSON
任何异常都放行（退出码 0），绝不阻塞 Agent 启动。
"""
import json
import os
import re
import subprocess
import sys
import time

MEMORY_ROOT = os.path.dirname(os.path.abspath(__file__))
GLOBAL_PROJECT = "_global"
MAX_INDEX_LINES = 200
# 整理与膨胀告警阈值：超过天数、新增条目数、单项目/_global 总条数或单文件字节数上限。
DREAM_MAX_DAYS = 14
DREAM_MAX_NEW_ENTRIES = 15
BLOAT_MAX_ENTRIES = 60
GLOBAL_MAX_ENTRIES = 15
BLOAT_MAX_ENTRY_BYTES = 4096
HERDR_TEAM_NAME_RE = re.compile(r"^(?:i\d+|new|delivery)-")
HERDR_TEAM_PROMPT_PREFIXES = (
    "[GitLab 收件箱]",
    "你是这项需求的 Herdr 调度者",
    "（入口已用登记名 delivery-scheduler-",
)
# 本地目录名和记忆项目名不同的仓库（仅在无 origin remote 时的兜底映射）：目录段 → 项目名
PATH_ALIASES = {".hwf": "team-up"}
# 与记忆库内部结构冲突的保留目录名，自动识别时绝不占用
RESERVED_NAMES = frozenset({"skills", ".git", GLOBAL_PROJECT})
# 不当作自动记忆项目的系统/框架/临时目录前缀
EXCLUDED_ROOTS = tuple(
    os.path.realpath(path)
    for path in (
        MEMORY_ROOT,
        os.path.expanduser("~/.agents"),
        "/tmp",
        "/private/tmp",
        "/var",
        "/private/var",
    )
)
REMOTE_REPO_RE = re.compile(r"[:/]([^/:]+?)(?:\.git)?/?$")


def _is_excluded_path(path):
    real = os.path.realpath(path)
    return any(real == root or real.startswith(root + os.sep) for root in EXCLUDED_ROOTS)


def is_herdr_team_pane(cwd, user=None):
    """判断当前是否运行在 Herdr 团队成员或自动化调度者窗格（与 memory-write-check.py 共用）。

    自动化成员与调度者的汇报面向协议与调度者，不应被交互式整理提醒或回合末尾记忆检查污染。
    """
    if user:
        stripped = user.lstrip()
        if stripped.startswith(HERDR_TEAM_PROMPT_PREFIXES):
            return True
    # 先查 worktree 路径（不依赖 HERDR_ENV 是否透传）
    wt_root = os.path.realpath(os.environ.get("HWF_WORKTREE_ROOT") or os.path.expanduser("~/.herdr/worktrees"))
    if cwd:
        real_cwd = os.path.realpath(cwd)
        if real_cwd == wt_root or real_cwd.startswith(wt_root + os.sep):
            return True
    if os.environ.get("HERDR_ENV") != "1":
        return False
    pane_id = os.environ.get("HERDR_PANE_ID") or ""
    if not pane_id:
        return False
    hwf_home = os.environ.get("HWF_HOME") or os.path.expanduser("~/.hwf")
    state_dir = os.environ.get("HWF_STATE_DIR") or os.path.join(hwf_home, "state")
    members_path = os.path.join(state_dir, "members.json")
    try:
        with open(members_path, encoding="utf-8") as handle:
            members = json.load(handle)
        if isinstance(members, dict) and pane_id in members:
            return True
    except (OSError, ValueError):
        pass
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


def _git_main_repo_root(cwd):
    """通过 git-common-dir 定位主仓库根目录（worktree 自动归到主仓库，避免碎片化建库）。"""
    if not cwd or not os.path.isdir(cwd) or _is_excluded_path(cwd):
        return None
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        ).stdout.strip()
    except Exception:
        return None
    if not out:
        return None
    common_dir = os.path.realpath(out if os.path.isabs(out) else os.path.join(cwd, out))
    repo_root = os.path.dirname(common_dir) if os.path.basename(common_dir) == ".git" else common_dir
    if _is_excluded_path(repo_root):
        return None
    return repo_root


def _git_origin_repo_name(repo_root):
    """从 origin 远端 URL 提取规范仓库名，避免带分支后缀的克隆目录（如 repo-mr225）失联或分裂建库。"""
    try:
        url = subprocess.run(
            ["git", "-C", repo_root, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        ).stdout.strip()
    except Exception:
        return None
    match = REMOTE_REPO_RE.search(url)
    return match.group(1) if match else None


def existing_projects():
    """返回已建库的项目目录名集合（不含 _global）。"""
    return {
        name
        for name in os.listdir(MEMORY_ROOT)
        if name not in RESERVED_NAMES and os.path.isfile(os.path.join(MEMORY_ROOT, name, "MEMORY.md"))
    }


def _normalize_project_name(name):
    if not name:
        return None
    mapped = PATH_ALIASES.get(name, name)
    if not mapped or mapped.startswith(".") or mapped in RESERVED_NAMES:
        return None
    return mapped


def resolve_project(cwd):
    """先按所在 Git 主仓库的 origin 规范仓名识别（防父目录劫持独立子仓、防后缀目录失联），无 Git 时再回退路径段匹配。"""
    if not cwd:
        return None
    real_cwd = os.path.realpath(cwd)
    projects = existing_projects()

    # 1. 优先通过 git-common-dir 定位当前真实所属主仓库，先取 origin 规范名、再回退目录基名。
    repo_root = _git_main_repo_root(real_cwd)
    if repo_root:
        # 若子目录本身已被单独建库（如历史拆分出的子项目），允许最深子目录优先于主仓；但独立 Git 子仓不会被父仓劫持。
        rel_sub = os.path.relpath(real_cwd, repo_root)
        if rel_sub not in (".", ""):
            for segment in reversed(rel_sub.split(os.sep)):
                cand = _normalize_project_name(segment)
                if cand and cand in projects:
                    return cand
        origin_name = _normalize_project_name(_git_origin_repo_name(repo_root))
        if origin_name:
            return origin_name
        return _normalize_project_name(os.path.basename(repo_root))

    # 2. 非 Git 目录：从最深路径段往上匹配已建库项目（含 PATH_ALIASES）。
    for segment in reversed(real_cwd.split(os.sep)):
        cand = _normalize_project_name(segment)
        if cand and cand in projects:
            return cand
    return None


def has_memory_index(project):
    return bool(project) and os.path.isfile(os.path.join(MEMORY_ROOT, project, "MEMORY.md"))


def _claude_memory_dest(path):
    encoded = re.sub(r"[/.]", "-", os.path.realpath(path))
    return os.path.join(os.path.expanduser("~/.claude/projects"), encoded, "memory")


def _claude_already_linked(cwd, project):
    """判断 Claude Code 当前目录的原生 memory 路径是否已软链至本共用记忆库对应项目。"""
    if not cwd or not project:
        return False
    dest = _claude_memory_dest(cwd)
    target = os.path.realpath(os.path.join(MEMORY_ROOT, project))
    return os.path.islink(dest) and os.path.realpath(dest) == target


def ensure_claude_link(repo_path, project=None):
    """按 Claude Code 项目路径编码规则补齐 ~/.claude/projects/<encoded>/memory 软链接。"""
    real_path = os.path.realpath(repo_path)
    resolved = project or resolve_project(real_path)
    if not resolved:
        raise ValueError(f"无法从路径识别项目：{repo_path}")
    target = os.path.join(MEMORY_ROOT, resolved)
    if not os.path.isdir(target):
        raise ValueError(f"记忆目录尚不存在：{target}")
    dest = _claude_memory_dest(real_path)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.islink(dest):
        if os.path.realpath(dest) == os.path.realpath(target):
            return f"已是正确链接：{dest} → {target}"
        os.unlink(dest)
    elif os.path.isdir(dest) and not os.listdir(dest):
        # Claude Code 会为新目录自动建空的 memory/ 目录，空目录可直接替换为软链接。
        os.rmdir(dest)
    elif os.path.exists(dest):
        return f"跳过 {dest}：已有非空真实目录，请人工确认合并后再建软链接"
    os.symlink(target, dest)
    return f"已链接：{dest} → {target}"


def _git_stdout(*args):
    return subprocess.run(
        ["git", "-C", MEMORY_ROOT, *args], capture_output=True, text=True, timeout=3, check=True
    ).stdout


def _bloat_warnings(project):
    """零 git 成本的本地文件健康检查：检测条数超限或单文件过度膨胀。"""
    pdir = os.path.join(MEMORY_ROOT, project)
    if not os.path.isdir(pdir):
        return []
    entries = [
        fn for fn in os.listdir(pdir) if fn.endswith(".md") and fn != "MEMORY.md"
    ]
    notes = []
    prefix = f"{project} " if project == GLOBAL_PROJECT else ""
    max_entries = GLOBAL_MAX_ENTRIES if project == GLOBAL_PROJECT else BLOAT_MAX_ENTRIES
    if len(entries) > max_entries:
        notes.append(f"{prefix}条目数已达 {len(entries)} 条（建议 ≤{max_entries}）")
    oversized = [
        fn for fn in entries if os.path.getsize(os.path.join(pdir, fn)) > BLOAT_MAX_ENTRY_BYTES
    ]
    if oversized:
        notes.append(f"{prefix}{len(oversized)} 条正文超 {BLOAT_MAX_ENTRY_BYTES // 1024}KB（如 {sorted(oversized)[0]}）")
    return notes


DREAM_SUBJECTS = ("dream 整理", "升格清单处理", "按体检报告执行纯记忆清理")


def dream_reminder(project, cwd=None):
    """检查项目记忆（及跨项目 _global）是否到期整理或出现膨胀。

    仅认有实际文件改动的整理提交（忽略历史 --allow-empty 空提交），新增计数仅计真正新增/迁入的存活条目；
    Herdr 自动化团队成员与调度者窗格不注入面向人工对话的整理提醒。
    """
    alerts = _bloat_warnings(project) if project else []
    if project != GLOBAL_PROJECT:
        alerts.extend(_bloat_warnings(GLOBAL_PROJECT))
    if project and project != GLOBAL_PROJECT:
        try:
            # 一次 git log --name-status 同时识别实质整理提交与之后真正新增/迁入的条目（不把修改老条目算成新增）。
            raw = _git_stdout(
                "log",
                "--format=@@%ct %s",
                "--name-status",
                "--",
                project,
            )
            last_dream_ts = None
            first_ts = None
            added_since_dream = set()
            cur_ts = None
            cur_is_dream = False
            blocks = []
            cur_changes = []

            for line in raw.splitlines():
                if line.startswith("@@"):
                    if cur_ts is not None:
                        blocks.append((cur_ts, cur_is_dream, cur_changes))
                    parts = line[2:].split(" ", 1)
                    cur_ts = int(parts[0])
                    subj = parts[1] if len(parts) > 1 else ""
                    cur_is_dream = any(mark in subj for mark in DREAM_SUBJECTS)
                    cur_changes = []
                elif line.strip():
                    fields = line.strip().split("\t")
                    if len(fields) >= 2:
                        status = fields[0]
                        target_path = fields[-1]
                        cur_changes.append((status, target_path))
            if cur_ts is not None:
                blocks.append((cur_ts, cur_is_dream, cur_changes))

            if blocks:
                first_ts = blocks[-1][0]
                for ts, is_dream, changes in blocks:
                    if is_dream and changes:
                        last_dream_ts = ts
                        break
                    for status, f in changes:
                        if status[0] in ("A", "R", "C") and f.endswith(".md") and not f.endswith("/MEMORY.md"):
                            added_since_dream.add(f)

            # 只数当前磁盘仍存活的条目
            pdir = os.path.join(MEMORY_ROOT, project)
            alive = {f"{project}/{fn}" for fn in os.listdir(pdir) if fn.endswith(".md") and fn != "MEMORY.md"}
            new_entries = len(added_since_dream & alive)
            ref_ts = last_dream_ts or first_ts
            days = int((time.time() - ref_ts) // 86400) if ref_ts else 0
            if days > DREAM_MAX_DAYS or new_entries >= DREAM_MAX_NEW_ENTRIES:
                since = f"距上次实质整理 {days} 天" if last_dream_ts else f"从未实质整理，建库已 {days} 天"
                alerts.insert(0, f"{since}，期间新增 {new_entries} 条")
        except Exception:
            pass

    if not alerts:
        return ""
    if is_herdr_team_pane(cwd):
        return ""
    return (
        f"记忆库该整理了（{'；'.join(alerts)}）：本次任务收尾时告诉用户一句"
        "「记忆库该整理了，要整理就说『整理记忆』」，不要自行开始整理。"
    )


def _read_index_lines(project):
    path = os.path.join(MEMORY_ROOT, project, "MEMORY.md")
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [line for line in handle.read().splitlines()[:MAX_INDEX_LINES] if line.strip()]


def build_context(cwd, *, skip_project_index_if_claude_linked=False):
    project = resolve_project(cwd)
    global_lines = _read_index_lines(GLOBAL_PROJECT)
    if not project and not global_lines:
        return ""

    shown_global = os.path.join(MEMORY_ROOT, GLOBAL_PROJECT).replace(os.path.expanduser("~"), "~", 1)
    sections = []

    if not project:
        # 不在具体 Git 仓库内（例如 ~/code 多仓根目录）：只注跨项目 _global/ 记忆。
        sections.extend(
            [
                "# 共用记忆库 · 跨项目全局层（启动时自动注入）",
                f"当前目录未命中单个仓库；跨项目记忆目录：{shown_global}/",
                "以下记录了跨项目通用偏好与工具排障经验，按需打开对应文件阅读：",
                *filter(None, [dream_reminder(GLOBAL_PROJECT, cwd=cwd)]),
                "",
                *global_lines,
            ]
        )
        return "\n".join(sections)

    project_dir = os.path.join(MEMORY_ROOT, project)
    shown_dir = project_dir.replace(os.path.expanduser("~"), "~", 1)
    claude_has_native = skip_project_index_if_claude_linked and _claude_already_linked(cwd, project)

    if not has_memory_index(project):
        repo_root = _git_main_repo_root(os.path.realpath(cwd)) or os.path.realpath(cwd)
        sections.extend(
            [
                "# 共用记忆库（启动时自动识别，按需自动建库）",
                f"当前项目：{project}（尚未建记忆目录）；目标记忆目录：{shown_dir}/",
                "本项目目前还没有专属记忆条目，不要预先建空目录。",
                "以下情况要当场自动新建记忆目录与 MEMORY.md、写入条目并提交推送（格式见 ~/.agents/rules/topics/11-memory.md）："
                "用户纠正了你的做法、说了偏好或习惯、拍板了方案或决策、你踩坑后查清了根因、发现了代码里看不出来但以后还会用到的事实。",
                f"首次建好目录后，可顺手执行 `python3 ~/.agents/memory/memory-context.py --link-claude '{repo_root}'` 补齐 Claude Code 软链接。",
                "不用记：只对本次任务有效的一次性指令；看代码、git、issue 就能知道的现状和进度；已写入规则、AGENTS.md、PROTOCOL 或 skill 的事。"
                "回合结束时有检查，漏记会被拦下一次。",
            ]
        )
    elif claude_has_native:
        # Claude Code 原生已通过软链加载项目 MEMORY.md，这里只补跨项目 _global/ 与整理提醒，避免重复注入。
        reminder = dream_reminder(project, cwd=cwd)
        if not global_lines and not reminder:
            return ""
        sections.append("# 共用记忆库补充（跨项目全局层与健康提醒）")
        if reminder:
            sections.append(reminder)
    else:
        lines = _read_index_lines(project)
        sections.extend(
            [
                "# 共用记忆库（启动时自动注入）",
                f"当前项目：{project}；记忆目录：{shown_dir}/",
                "下面是记忆索引，每行指向目录里的一个条目文件，记录了用户偏好、纠正过的做法、项目决策和已踩过的坑。"
                "开始任何任务（写代码、排查、评审、写 issue、回答问题）前，先对照索引找出和这次任务相关的条目，"
                "打开读完再动手；条目和你的默认做法冲突时，以条目为准。问到用户本人或过往约定时，同样先查索引，不要直接说不知道。",
                "条目里提到具体文件、命令、分支、issue 或 MR 状态时，用之前先花一次查询核对（ls、rg、git log、glab）；"
                "和现状不一致就以核对结果为准，并当场改掉这条记忆。用户的偏好、纠正和决策不用核对，照做。",
                "以下情况要当场写一条记忆（格式见 ~/.agents/rules/topics/11-memory.md，单条精简控制在 2KB 内，写完补索引并提交推送）："
                "用户纠正了你的做法、说了偏好或习惯、拍板了方案或决策、你踩坑后查清了根因、发现了代码里看不出来但以后还会用到的事实。"
                "不用记：只对本次任务有效的一次性指令；看代码、git、issue 就能知道的现状和进度；已写入规则、AGENTS.md、PROTOCOL 或 skill 的事。"
                "回合结束时有检查，漏记会被拦下一次。",
                *filter(None, [dream_reminder(project, cwd=cwd)]),
                "",
                f"## 项目记忆（{shown_dir}/）",
                *lines,
            ]
        )

    if global_lines:
        sections.extend(["", f"## 跨项目通用记忆（{shown_global}/）", *global_lines])

    return "\n".join(sections)


def resolve_antigravity_cwd(payload):
    """Antigravity hook 进程的当前目录是 hooks.json 所在目录，优先从 cwd / workspacePaths 找项目。"""
    candidates = [payload.get("cwd"), *(payload.get("workspacePaths") or [])]
    for path in candidates:
        if path and resolve_project(path):
            return path
    return next((path for path in candidates if path), os.getcwd())


def main(argv):
    is_antigravity = argv[:1] == ["antigravity-session-start"]
    wrote_json = False
    try:
        if "--link-claude" in argv:
            idx = argv.index("--link-claude")
            target_repo = argv[idx + 1] if idx + 1 < len(argv) else os.getcwd()
            sys.stdout.write(ensure_claude_link(target_repo) + "\n")
            return 0
        if argv[:1] in (["codex-session-start"], ["factory-session-start"], ["claude-session-start"]):
            payload = json.load(sys.stdin)
            is_claude = argv[:1] == ["claude-session-start"]
            context = build_context(
                payload.get("cwd") or os.getcwd(),
                skip_project_index_if_claude_linked=is_claude,
            )
            if context:
                json.dump(
                    {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}},
                    sys.stdout,
                    ensure_ascii=False,
                )
            return 0
        if is_antigravity:
            payload = json.load(sys.stdin)
            context = build_context(resolve_antigravity_cwd(payload))
            out = {"injectSteps": [{"systemMessage": {"systemMessage": context}}]} if context else {}
            json.dump(out, sys.stdout, ensure_ascii=False)
            wrote_json = True
            return 0
        cwd = argv[argv.index("--cwd") + 1] if "--cwd" in argv else os.getcwd()
        sys.stdout.write(build_context(cwd))
    except Exception as error:  # 记忆注入失败不能影响 Agent 启动
        if is_antigravity and not wrote_json:
            sys.stdout.write("{}")
        sys.stderr.write(f"memory-context: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
