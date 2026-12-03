# AI-Manage：零依赖多 AI 自主协商与协同指挥中枢

面向 **Gemini (Antigravity)**、**Claude (VS Code)**、**GPT / Codex (VS Code)** 的本地多智能体协同平台。纯 Python 3.14 标准库实现（零外部依赖、零 C 盘写入、0 封号风险）。

## 核心特性

1. **三 AI 自协商分工（Council Voting）**：用户发布任务后，三家 AI 各自提交方案要点、风险评估与角色投票（👑指挥官 / 🛠️实施者 / 🔍审查者），自动裁决推荐分工并在面板三列并排对比。
2. **强制人工审批门（Human-in-the-Loop）**：协商完成后自动停在 `AWAITING_APPROVAL`，**必须等用户在面板确认分工并点击「批准」后**才允许进入编码阶段；未批准前 MCP 层硬拦截代码交付。
3. **统一群聊面板 + 目录物理隔离**：
   - 浏览器打开 `http://127.0.0.1:8765` 统一查看三家回复与进度；
   - 过程文档严格隔离存放于 `D:\ai-manage\claude\`、`D:\ai-manage\gemini\`、`D:\ai-manage\gpt\`；
   - 审查验收通过后自动生成最终交付报告归档至 `D:\ai-manage\result\`。
4. **防冲突文件锁 + Git 安全分支**：改代码前必须通过 MCP 申请文件锁（带 TTL 过期与冲突拦截）；批准任务时自动在目标项目切出独立 Git 安全分支，支持一键合并与一键回滚。
5. **额度耗尽暂停与人类换人决策**：触发额度耗尽时立刻冻结任务并释放文件锁，在面板弹出剩下两家的选择按钮，完全由用户决定谁顶上，无缝继承全部上下文。
6. **强制代理 + 断网熔断退出（Fail-Closed Proxy Watchdog）**：仅监听本机 `127.0.0.1`，所有外网探测强制经由本地代理；一旦代理关闭或断网，自动冻结所有进行中任务、释放文件锁并彻底退出后台服务。

## 目录结构

```text
D:\ai-manage\
├── claude\              # Claude 专属任务产出目录 (task_<id>\)
├── gemini\              # Gemini 专属任务产出目录 (task_<id>\)
├── gpt\                 # GPT / Codex 专属任务产出目录 (task_<id>\)
├── result\              # 最终验收通过的汇总结果与交付报告
├── core\                # 核心引擎 (db.py / net_guard.py / git_ops.py)
├── static\              # 统一群聊与会诊对比 Web 前端 (index.html)
├── config\              # 代理配置 (config.json) 与三端 MCP 模板 (mcp_snippets.json)
├── skills\              # 协作规范技能 (ai-manage-coordinator/SKILL.md)
├── data\                # 本地 SQLite WAL 数据库与运行日志 (.gitignore 排除)
├── mcp_server.py        # 标准 stdio JSON-RPC 2.0 本地 MCP 服务器
├── web_server.py        # 本地 Web 指挥部服务器
└── 启动AI协同中枢.bat    # Windows 一键启动脚本
```

## 快速上手

1. 确保本地代理已开启（默认自动读取 Windows 系统代理，可在 `config/config.json` 修改）。
2. 双击 **`启动AI协同中枢.bat`**，浏览器自动打开 `http://127.0.0.1:8765`。
3. 点击右上角 **「🔌 MCP 接入配置」**，将配置片段粘贴到 Antigravity、VS Code Claude 插件、VS Code Codex 插件的 MCP 设置中即可零风险三端联动。
