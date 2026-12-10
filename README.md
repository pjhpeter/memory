# memory：所有编码 Agent 共用的长期记忆库

**遇到的问题**：Claude Code、Codex、omp、Pi、Factory Droid、Antigravity 等 Agent 每开一个新会话就把之前的事全忘了。用户纠正过的做法、踩过的坑、拍板过的决定，换个会话或换个 Agent 又要再说一遍，就像每天来一个新实习生。

**怎么解决**：把这些经验分成「跨项目全局层 `_global/`」和「按项目目录 `<repo>/`」两条线，以纯文本 Markdown 存在同一个 Git 仓库里。每次 Agent 启动时，自动注入 `_global/` + 当前项目的笔记目录；回合结束时检查有没有漏记；平时用零 Token 静态体检与每周深度巡检保持精简高信噪比。

**为什么这样做**：所有 Agent 读写同一份笔记，用户只需要纠正一次；纯文本 + Git 管理透明可控、无黑盒幻觉、多机可同步、改错可回滚。

本机位置是 `~/.agents/memory/`。

## 里面有什么

| 位置 | 作用 |
| --- | --- |
| `_global/MEMORY.md` | 跨项目通用层（用户画像、跨仓库工具坑等），所有项目（含多仓父目录）启动时自动叠加载入 |
| `<项目>/MEMORY.md` | 该项目的笔记目录：每行一条（摘要建议 ≤80 字，`memory-lint.py` 对整行含链接超 160 字告警），指向一个笔记文件。只放目录，不放正文 |
| `<项目>/<名字>.md` | 一条笔记：一件事一个文件，正文建议控制在 2KB 内（`memory-lint.py` >3KB 告警、>6KB 报错；启动膨胀提醒 >4KB 触发） |
| `memory-context.py` | 启动时运行：优先按 `git-common-dir` + `origin` 规范仓名识别项目，叠加输出 `_global` + 项目索引，附带实质整理超期（>14 天或新增 ≥15 条）与膨胀提醒（项目 >60 条、`_global` >15 条、单条 >4KB；静默会话不附带，见「自动化会话静默」）；另提供 `--link-claude <仓库目录>` 补齐 Claude Code 原生软链 |
| `memory-write-check.py` | 回合结束时运行：按当前项目与 `_global` 隔离检查（多仓父目录回退检查 `_global`），用户刚说的话像纠正/偏好/决策且无新改动时拦一次（已进规则/文档则回「无需记忆」）；已声明静默的自动化会话不检查 |
| `memory-lint.py` | 零 Token 静态体检脚本：查索引 1:1 一致性、跨条目 `[[wikilink]]` 断链、frontmatter 与 `created_by`/`updated_by` 作者名规范、`_global` ≤15 条与体积上限、可选 `anchors` 代码锚点是否存在（支持 `--project` / `--strict` / `--json`） |
| `memory-sync.py` | 并发安全提交与推送脚本：加文件排他锁，依次跑 `memory-lint.py`、提交、`git pull --rebase --autostash` 与 `git push`（遇并发拒绝自动再 rebase 重试一次；支持 `--path` 限定提交范围、`--push-only` 仅同步推送） |
| `skills/memory-dream/` | 深度整理记忆的 skill（跑 `memory-lint.py`、核对业务仓重构、合并瘦身删除、禁止打空提交） |
| `skills/memory-promotion/` | 出「升格清单」与纯浅色交互决策页（支持展开原记忆全文）的 skill |
| `install.sh` | 把 `skills/` 下的 skill 链接到 `~/.agents/skills/`、`~/.claude/skills/`、`~/.codex/skills/`（兼供 Pi）、`~/.qwen/skills/` 与 `~/.factory/skills/` |
| `sync-github.sh` | 把白名单框架文件同步到公开 GitHub 镜像（自动清 `__pycache__` 并拦截任何 `MEMORY.md` 与内网敏感词） |

### 项目识别与惰性建库

`memory-context.py` 与 `memory-write-check.py` 优先用 `git rev-parse --git-common-dir` 定位真实主仓库（若当前子目录本身已单独建库则最深子目录优先），再从 `origin` 远端 URL 提取规范仓库名，无 `origin` 时回退主仓目录名，且全程应用 `PATH_ALIASES` 映射（因此 worktree 与带后缀克隆目录如 `repo-mr225` 都会自动归到同一主项目，且嵌套的独立 Git 子仓不会被父仓目录名劫持）；非 Git 目录再回退路径段与 `PATH_ALIASES` 匹配，不在任何仓库时只注入 `_global/`。

新项目采用**惰性建库**：进入时不建空目录，首次写入记忆时再建 `<项目>/MEMORY.md` 并提交推送。

## 一条笔记长什么样

```markdown
---
name: run-commands-yourself
description: 一句话说清这条笔记的核心结论或适用场景
metadata:
  type: feedback            # user / feedback / project / reference
  created_by: factory       # 规范 Agent 名（antigravity / codex / factory / omp / claude / pi），建好不改
  updated_by: antigravity   # 每次修改换成自己
  anchors:                  # 可选：绑定的仓库相对路径，代码删除时 memory-lint.py 自动标红
    - src/example/core.ts
---

核心事实写在这里，日期一律写绝对日期，单条尽量精简在 2KB 以内。

**Why:** 为什么要记（用户原话、业务取舍或踩坑经过）。
**How to apply:** 以后遇到什么情况、该怎么做。
```

写完在同目录 `MEMORY.md` 加一行：`- [标题](文件.md) — 一句话说明`，然后运行 `python3 ~/.agents/memory/memory-sync.py -m "<提交说明>"`（内部自动加并发锁、跑 `memory-lint.py` 确认 0 错误、提交并 `pull --rebase` 后推送；手工用 `git` 时也请先 `git -C ~/.agents/memory pull --rebase` 再推送）。

**记什么**：用户偏好与纠正、反复试错查清的根因、防返祖的方案取舍原因、代码/文档里看不出来的外部环境真值。
**不记什么**：看代码、`git log`、issue 就能知道的现状和进度；已经写入全局规则、仓库 `AGENTS.md`、`PROTOCOL.md` 或 skill 的规范（升格落地后应立刻删掉对应记忆，避免多源漂移）。

## 怎么接到各个 Agent

| Agent | 启动时注入 | 回合结束检查 |
| --- | --- | --- |
| Antigravity | `~/.gemini/config/hooks.json` SessionStart：`memory-context.py antigravity-session-start` | Stop：`memory-write-check.py antigravity-stop` |
| Factory Droid | `~/.factory/settings.json` SessionStart：`memory-context.py factory-session-start` | Stop：`memory-write-check.py factory-stop` |
| Codex | `~/.codex/hooks.json` SessionStart：`memory-context.py codex-session-start`（需在 Codex `/hooks` 信任） | Stop：`memory-write-check.py codex-stop` |
| Claude Code | `~/.claude/settings.json` SessionStart：`memory-context.py claude-session-start`（已建原生软链的主仓仅补 `_global` 去重；所有 worktree 与未链接目录自动注入全量索引） | Stop：`memory-write-check.py claude-stop` |
| omp | 扩展 `~/.omp/agent/extensions/shared-memory-context.ts`（会话级按 cwd 缓存一次注入，防击穿 Prompt Cache；切会话/`/new` 时自动失效刷新） | 同扩展 `session_stop` 调 `memory-write-check.py omp` |
| Pi | 扩展 `~/.pi/agent/extensions/shared-memory-context.ts`（会话级按 cwd 缓存一次注入，切会话/`/new` 时自动失效刷新） | 同扩展 `agent_before_settle` 调 `memory-write-check.py pi` |

所有脚本出错均静默放行、退出码 0，绝不卡住 Agent 启动。

### 自动化会话静默

整理提醒和回合末检查是给「人在对话」的会话准备的。由调度流程、CI 或定时任务启动的 Agent，收到的「用户消息」来自程序而不是真人，这两样只会打扰它们的汇报。

约定：**调用方启动 Agent 时设置环境变量 `AGENTS_MEMORY_QUIET=1`**。设了之后记忆索引照常注入、照常可以读写记忆，只是不附带整理提醒、不做回合末检查。

记忆库只认这一个约定，不识别任何具体的调度工具、终端环境或目录布局；哪些会话算自动化会话，由启动它们的一方自己声明。接入时要确认 Agent 的钩子进程能继承到这个环境变量（例如 Codex 要带 `--no-daemon` 启动，否则钩子由共享后台服务执行，拿不到）。

## 定时维护与治理闭环

**思路**：高频机械检查交给零成本脚本 `memory-lint.py`；深度语义清理与升格按周进行，不每天走过场打空提交：

| 任务 | 建议频率 | 做什么 |
| --- | --- | --- |
| 静态体检 `memory-lint.py` | 每次写记忆后 / 随时 1 秒跑 | 查索引一致性、断链、超 3KB/6KB 膨胀、非标作者名与失效 `anchors` |
| 深度整理 `memory-dream` | 每周日 13:00（需全量核对业务仓近 7 天 `main` 重构与规则演进） | 合并瘦身、删过时与被推翻条目；**无改动不打空提交** |
| 升格清单 `memory-promotion` | 每周一 13:00（只读出清单 + 纯浅色交互页） | 提炼可升格到规则/`AGENTS.md`/skill 的条目，用户拍板后才执行 |

## 装到一台新电脑

```sh
git clone <你的私有记忆仓库地址> ~/.agents/memory
sh ~/.agents/memory/install.sh   # 把 memory-dream / memory-promotion 链接到各 Agent
```

再按上表给要用的 Agent 配好 hook 或扩展（使用 Claude Code 的已有项目主仓可运行 `python3 ~/.agents/memory/memory-context.py --link-claude <仓库目录>` 补齐原生软链），并在提交后用 `python3 ~/.agents/memory/memory-lint.py` 自检。

## GitHub 镜像只放框架

公开仓库 https://github.com/pjhpeter/memory 只放框架文件（`README.md`、`.gitignore`、`memory-context.py`、`memory-write-check.py`、`memory-lint.py`、`memory-sync.py`、`install.sh`、`sync-github.sh`、`skills/`），**不含任何项目记忆、个人标识、内网地址或本仓库历史**。

修改框架文件并推送私有仓库后运行：

```sh
sh ~/.agents/memory/sync-github.sh
```

脚本会清理临时缓存、执行 `MEMORY.md` 与内网敏感词门禁校验，通过后再推送到 GitHub。
