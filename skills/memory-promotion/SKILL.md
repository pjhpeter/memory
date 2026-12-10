---
name: memory-promotion
description: 给共用记忆库 ~/.agents/memory/ 下 _global 与每个项目出一份「升格清单」请用户拍板：逐条建议保留、改写、删除、迁入 _global 或升格到规则/AGENTS.md/skill，用户答复后只执行同意的条目。每周一定时任务、用户说「出升格清单」「记忆升格」时使用。
---

给 `_global/` 与每个项目的共用记忆出一份「升格清单」，请用户拍板。分两段：先只读出清单，用户答复后才动手。

**只读段的边界**：用户答复前不改记忆、规则、skill 中的任何文件，不建副本，不写锁文件。

## 一、准备（严禁只扫文件名走过场）

1. 读 `~/.agents/rules/topics/11-memory.md` 与 `~/.agents/skills/memory-dream/SKILL.md` 的判定口径。
2. 运行 `git -C ~/.agents/memory pull --rebase` 和 `python3 ~/.agents/memory/memory-lint.py`（把 lint 报出的膨胀、断链、失效锚点直接纳入审查重点）。某个项目目录下有 `.dream.lock` 时跳过并在结果里说明。
3. 遍历 `~/.agents/memory/` 下所有含 `MEMORY.md` 的目录（含 `_global/`），**逐条完整阅读正文**（不得只扫文件名或首行就批量判保留），并对照全局规则 `~/.agents/rules/`、各业务仓 `AGENTS.md` / `.agents/skills/` / `~/.hwf/PROTOCOL.md` 与业务仓近期 `main` 重构提交核查。
4. 首次记录日期用 `git -C ~/.agents/memory log --diff-filter=A --format=%ad --date=short -- <文件>` 取；作者取 frontmatter 的 `created_by`，没有写「未知」。

## 二、逐条给一个建议

- **保留**：仍然成立、不重复、单条精简（≤3KB），且看代码、规则、git、issue 得不到。
- **改写**：有过期、写错、过长复述文档或归属需迁入 `_global/` / 其他项目的内容；写明具体怎么改。提到具体文件、命令、分支、issue 状态的必须低成本查证，查不了标「未核对」。
- **删除**：看代码/git/issue 可知现状；已被后续重构推翻；全局规则、仓库 `AGENTS.md`、`PROTOCOL.md` 或某个 skill 已覆盖（注明精确出处）。
- **升格到规则**：已经稳定、所有任务或某仓所有任务都要遵守。写明目标文件和小节（全局放 `~/.agents/rules/`，单仓放该仓 `AGENTS.md`），并给出拟写入原文。
- **升格到 skill**：已经是某类任务每次都要走的固定流程。写明目标 skill 和拟写入原文。

## 三、输出清单（中文、大白话、简短）

- 每个项目一小节，开头一行写条目总数和各类建议数量；「保留」的只列文件名不展开。
- 其余每类一张表：条目文件、首次记录日期、作者、建议、一句理由；升格的附目标位置和拟写入原文。
- **同时生成纯浅色交互式 HTML 决策页**（脚本会自动读取并附带可展开的原记忆全文，方便用户放心拍板）：
  `python3 ~/.agents/skills/memory-promotion/scripts/render_decision_html.py --input - --out ~/.agents/memory/.promotion-decision.html`
  在会话末尾附上完整绝对路径与 `open ~/.agents/memory/.promotion-decision.html` 命令（若需手机/飞书查看，可顺手用 `upload-html.py` 生成直开链接）。
- 结尾请用户答复「全部照办」、按条目指定或粘贴交互页复制的决策指令。若确实 0 项待处理，只回复「本周记忆无需处理」，不生成 HTML。

## 四、用户答复后执行（只动用户同意的条目）

1. **升格到规则**：按 `~/.agents/rules/topics/10-rule-editing.md` 写入，运行 `sh ~/.agents/rules/check.sh` 看到「全部通过」。写进业务仓 `AGENTS.md` 的按该仓 Git 规则提分支或等待合并确认，未合并前不提前删对应记忆以防空窗。
2. **升格到 skill**：编辑源文件（如 `~/.hwf/skills/` 或记忆库 `skills/`）并按该仓库规则验证提交。
3. 写入生效后，再删掉对应记忆条目和 `MEMORY.md` 索引行。
4. **改写、迁移、删除**：`created_by` 与 `updated_by` 均必填且用规范 Agent 名（`antigravity`/`codex`/`factory`/`omp`/`claude`/`pi`，禁写 `agy`；改写已有条目时保留原 `created_by`、只更新 `updated_by`），删除用 `git rm`，然后运行 `python3 ~/.agents/memory/memory-sync.py -m "memory(<项目>): 升格清单处理"`（多项目用 `memory(all): 升格清单处理`，也可加 `--path <项目>` 限定范围；脚本会自动加锁跑 `memory-lint.py`、提交并 `pull --rebase` 后推送）。
5. 最后汇报实际改了哪些文件、lint 结果和提交 SHA。
