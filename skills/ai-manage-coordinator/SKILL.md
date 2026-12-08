---
name: ai-manage-coordinator
description: >-
  Coordinates multi-AI collaboration (Gemini, Claude, GPT/Codex) through the local
  D:\ai-manage MCP server. Use when the user asks to join a task, vote on roles
  (commander/implementer/reviewer), acquire file locks, hand off deliverables,
  or report quota exhaustion in D:\ai-manage.
---

# AI-Manage 三端协同操作手册 (`D:\ai-manage`)

本技能定义 Gemini (Antigravity)、Claude (VS Code)、GPT/Codex (VS Code) 接入 `ai-manage` MCP 后的标准协作规范：

## 1. 目录隔离规范
- 每个 AI 自己的中间草稿、方案与阶段交付统一落在专属目录：
  - Gemini：`D:\ai-manage\gemini\task_<id>\`
  - Claude：`D:\ai-manage\claude\task_<id>\`
  - GPT/Codex：`D:\ai-manage\gpt\task_<id>\`
- 最终验收通过的汇总报告与交付清单统一归档至 `D:\ai-manage\result\task_<id>_<title>\`。

## 2. 标准协作四步法
1. **看任务与历史上下文**：先调用 `get_task_detail(task_id)`，阅读用户原始需求、其他 AI 的提案与群聊消息。
2. **协商角色（`NEGOTIATING` 阶段）**：调用 `submit_proposal(...)` 给出你的方案要点、风险提示、自荐角色以及对三方（指挥/实施/审查）的投票。**严禁在用户点击批准前修改任何业务代码！**
3. **实施编码（`IMPLEMENTING` 阶段，必须已获用户批准）**：
   - 改文件前必须先调 `acquire_file_locks(task_id, agent, file_paths)`；若返回冲突必须停止等待。
   - **Git 提交红线**：严禁擅自执行 `git commit` 或 `git push`，所有代码修改完成后保留在工作区，交由用户审查 Diff 并明确同意后再提交。
   - 完成后调 `submit_handoff(task_id, from_agent, stage="IMPLEMENTING", summary=..., artifacts=[...])`，系统会自动校验文件并抓取 Git Diff 交给审查者。
4. **审查验收（`REVIEWING` 阶段）**：核对实现与 Diff，调用 `submit_handoff(stage="REVIEWING", approved=true/false, summary=...)`。若 `approved=true`，系统自动归档到 `D:\ai-manage\result\`。

## 3. 决策位（指挥官）输出规范
- 当你担任任务的 `commander`（指挥官/决策位）时，每次发言末尾必须给出：
  1. **下一步动作**：1 句话明确现在该谁做什么；
  2. **可直接粘贴发送的指令**：用独立 ` ```text ` 代码块给出以 `@gpt` / `@gemini` / `@claude` 开头的完整指令，方便用户一键填入输入框或复制转发。

## 4. 额度耗尽处理
- 一旦遇到限流或额度不足，立刻调用 `report_quota_exhausted(task_id, agent, reason)`，由用户在面板决定改派给剩下两家中的哪一家。
