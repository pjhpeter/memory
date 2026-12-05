---
name: memory-dream
description: 整理共用记忆库 ~/.agents/memory/ 下的 _global 与各项目目录：先跑静态体检 memory-lint.py，再逐条核对业务仓近 7 天重构与规则演进，合并重复、删过时与被推翻条目、把稳定经验提议升格、保持单条 ≤2-3KB 与 MEMORY.md ≤60 行。用户说「整理记忆」「dream」「consolidate memory」，或每周日定时执行时使用。
---

整理共用记忆库（含 `_global/` 与所有带 `MEMORY.md` 的项目目录）。规则以 `~/.agents/rules/topics/11-memory.md` 为准，先读它。

原则：**副本上整理，核对通过后直接替换原件、提交并推送，无需逐次确认**（用户授权覆盖记忆库常规整理；修改全局规则、仓库 `AGENTS.md` 或 skill 仍需单独确认）。回滚靠 git，不再复制备份目录。

## 严禁偷懒红线

1. **禁止只看记忆库 `git diff` 走过场**：老记忆过期往往是因为**业务仓重构或规则改版**，记忆库本身没有改动。必须全量通读目标项目的全部条目并核对现状，不得只读近一天新增的 1–2 个文件就宣布整理完成。
2. **禁止无改动也打 `--allow-empty` 空提交**：无实质改动时直接解锁退出并如实汇报「无改动」，不得打空提交（空提交会污染历史并清零到期提醒）。

## 步骤

1. **先跑零成本静态体检**：运行 `python3 ~/.agents/memory/memory-lint.py`，先把全部错误（索引错配、超 6KB、非标作者如 `agy`）和提醒（跨条目断链 `[[...]]`、超 3KB、失效 `anchors` 路径）收入待修清单。
2. **上锁与建副本**：先 `git -C ~/.agents/memory pull --rebase`，确认目标项目工作区干净。写入 `$M/.dream.lock`（Agent 名 + 时间 + `HEAD` SHA），建临时副本 `$S`（删副本内锁文件），后续改动只在 `$S` 进行。
3. **全量摸底 + 对照真源演进**：
   - 读 `$S/MEMORY.md` 和**每一个条目文件**（不得只扫文件名）。
   - 对照以下真源核查（特别关注过去 7–14 天合入 `main` 的大重构与规则变更）：
     - 全局规则 `~/.agents/rules/AGENTS.md` 与 `topics/*.md`；
     - 对应业务仓 `AGENTS.md`、子目录 `AGENTS.md`、`docs/agents/`、`.agents/skills/`（如 `team-up` 看 `~/.hwf/PROTOCOL.md`、`README.md`、`skills/`）；
     - 业务仓近期 `git log --since="14 days ago" --oneline -n 30` 与低成本 `ls`/`rg`/`glab issue view` 核对条目提到的文件、符号、开关与 issue 状态；
     - 跨项目核查：若某条改动涉及跨仓（如停用登记池、跨项目重复坑），同步 `rg` 扫描所有项目目录防漏网。
4. **逐条判定**（只改 `$S`）：
   - **保留**：仍然成立、不重复、且看代码/规则/git 得不到；控制单条正文精简在 2KB 左右（原则不超 3KB）。
   - **合并**：讲同一件事 → 并进较完整的那条，删另一条，同步修正所有 `[[name]]` 引用。
   - **改写/瘦身**：相对日期改绝对日期；删掉已写入 `AGENTS.md`/`PROTOCOL.md`/`README.md` 的说明书复述与进度流水账，只留代码外真值、暗坑和决策 Why。
   - **迁移归属**：跨项目通用经验迁入 `_global/`；放错仓库的条目迁往正确项目目录。
   - **删除**：被新代码或新决策推翻的、对应模块/旧架构已整链删除的、仅剩空套话的空心存根、以及全局规则/仓库 `AGENTS.md`/`PROTOCOL.md`/skill 已完整覆盖的。
     - *关于 `feedback` 条目*：仍有效的带决策依据用户偏好不随便删；但若其所约束的旧功能/旧流程已整体废弃，或已正式升格写入全局规则/仓库 `AGENTS.md`/skill，**允许直接删除**（在简报里写明替代出处）。
   - **提议升格**：稳定、多次用到的通用/仓库规范 → 副本先保留，简报单独列出拟写目标与原文，不擅自改规则或 skill。
   - 所有动过的条目更新 `updated_by` 为规范 Agent 名（如 `codex`/`antigravity`/`factory`/`omp`/`claude`，禁写 `agy`），`created_by` 不动。
5. **重建索引与复跑静态体检**：`$S/MEMORY.md` 每个存活条目一行（精简 ≤80 字，严禁塞长段正文）、不超过 200 行（建议 ≤60 行）。对副本结构与链接做完整核对。
6. **并发校验、替换并推送**：
   - 若 `diff -ru` 排除 `.dream.lock` 后**没有任何差异**：直接删除 `$M/.dream.lock` 和 `$S`，**不打空提交**，简报「已全量核对 N 条，无实质改动」。
   - 若有实质改动：确认原件在整理期间无并发变化（`status` 为空且 `<锁 SHA>..HEAD -- <项目>` 为空）→ `rsync -a --delete --exclude .dream.lock "$S/" "$M/"` → 运行 `python3 ~/.agents/memory/memory-lint.py --project <项目>` 确认 0 错误 → 提交并推送：`cd ~/.agents/memory && git add -A -- <项目> && git commit -m "memory(<项目>): dream 整理" && git pull --rebase && git push`。
7. **解锁并简报**：删除自己持有的 `.dream.lock` 和副本 `$S`，用中文简报增删改迁移统计、未核对项、升格提议及提交 SHA。
