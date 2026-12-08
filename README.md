# AI-Manage v4.5：零依赖多 AI 自主协商与协同指挥中枢

面向 **Gemini (Antigravity / Gemini CLI)**、**Claude (Claude Code)**、**GPT / Codex (Codex CLI)** 的本地多智能体协同工作台。
纯 **Python 3.10+ 标准库**实现（无需 `pip install`、无需 Node.js、无需 Docker，直接复用你本机已登录的三家官方 CLI，**0 封号风险、0 额外 API 费用**）。

---

## 核心特性

1. **三 AI 自协商分工（Council Voting）**：发布任务后，三家 AI 独立分析并互相点评收敛，投票推选 👑指挥官 / 🛠️实施者 / 🔍审查者，支持面板三列并排对比与决策位一键「🚀 填入输入框」指令。
2. **任务级自动 Git Worktree 强绑定**：批准任务或点击「🌳 绑定任务Worktree」后，三家 AI 自动共享同一 `.ai-worktrees/t<id>-task` 隔离目录，零主分支污染；支持彩色 Diff 审阅、打回修改、一键合并与一键回滚。
3. **三家 CLI 原生会话续接（`--resume`）**：自动持久化 Claude / Codex / Gemini 原生会话 ID，后续轮次直接续接上下文提速，旧会话过期自动无感回退新会话。
4. **测试失败自动回灌闭环（最多 2 轮防烧额度）**：一键运行测试命令，失败自动将尾部报错日志喂给实施者定向修复并重测，封顶 2 轮防死循环。
5. **Linear / Raycast 风格多级极简界面**：
   - 左侧 60px 一级图标导航栏：**💬 指挥室 / 📋 看板 / 🎨 代码 / 📊 大白话任务汇报 / 🧭 智能选型推荐 / ⚙️ 引擎 / 🩺 自检**；
   - 按 `Ctrl+K` 打开快捷命令面板，直达任意视图与操作；
   - **🧭 智能任务评估与分流推荐**：输入任意任务即可客观评估是否适合在 AI-Manage 里做，若超出本地 CLI 舒适区（如百万行 Monorepo、云端一键上线 MVP、AWS 云架构等），诚实推荐转去对应的专业软件与模型。
6. **四层防卡死、安全护栏与中途纠偏**：
   - 全阶段默认 **600 秒（10 分钟）**单轮硬超时自动中止，**绝不自动重试**；
   - 运行中的实时活动卡片支持 **「🔀 中途纠偏」**（立即终止当前思路并按新方向转向），配合危险命令红线护栏；
   - 任务静默 **10 分钟**顶栏温和提醒（0 Token 消耗）；
   - 文件锁 TTL 自动过期 + 一键强制解锁 + 顶栏 **「⏹️ 急停」** + 可选代理断网熔断 + **「🔄 重启」** 0.3 秒热重启。
7. **v4.5 工程级增强**：
   - **轻量 AST 仓库地图（Repo-Map）**：首轮自动注入项目类/函数符号索引（纯标准库 `ast` + 正则），显著省 Token 降幻觉；
   - **GitHub Issue 导入 & PR 草稿生成**：贴链接一键建任务，代码 Diff 页一键生成结构化 PR Markdown 草稿；
   - **AI 质量与效率回溯评测**：统计三家各自最常胜任角色、阶段交付数、审查一次通过率与限流次数。

---

## 任何人 3 分钟配置到自己电脑（Windows / macOS / Linux）

### 第一步：准备基础环境
1. 安装 **Python 3.10+**（Windows 安装时请勾选 `Add Python to PATH`）和 **Git**。
2. 在你本机安装并登录你拥有的官方 CLI（**不必三家都装齐，装了哪几家就自动启用哪几家**）：
   - **Claude**：安装官方 Claude Code CLI（`claude` 命令可用并已登录）
   - **GPT / Codex**：安装官方 Codex CLI 或 VS Code Codex 插件（`codex` 命令可用并已登录）
   - **Gemini**：安装 Antigravity CLI（`agy`）或 Gemini CLI（`gemini`），或在界面「⚙️ 引擎」填入 Gemini API Key

### 第二步：克隆项目到本地
```bash
git clone https://github.com/xhxjiushu-web/ai-manage.git
cd ai-manage
```

### 第三步：一键自动配置 MCP（可选，推荐）
运行根目录自带的通用安装脚本，会自动探测你本机的 Python 路径和当前目录，把 `ai-manage` MCP 注册到 Antigravity / Claude Code / Codex（无损保留你原有配置）：
```bash
python setup_mcp.py
```
> 也可以启动后点左侧 **「🩺 自检」**，直接复制系统为你本机动态生成的 MCP JSON 配置片段手动粘贴。

### 第四步：启动指挥部
- **Windows 用户**：直接双击根目录的 **`启动AI协同中枢.bat`**（会自动查找本机 Python 并弹出独立桌面应用窗口）。
- **macOS / Linux 用户**：在终端运行：
  ```bash
  python3 -X utf8 web_server.py
  ```
  浏览器自动打开 `http://127.0.0.1:8765`。

### 第五步：代理配置（按需）
首次启动会自动从 `config/config.example.json` 生成本机专属的 `config/config.json`（已被 `.gitignore` 忽略，不会泄露个人配置）：
- 默认开启 `auto_detect_system_proxy: true`（自动跟随系统代理），且 `enforce_proxy_only: false`（无代理直连环境也能开箱即用）。
- 如果你使用特定本地代理端口（如 Clash `7890` 或 v2ray `10808`）并希望开启**断网防直连熔断**，编辑 `config/config.json`：
  ```json
  "proxy": {
    "enforce_proxy_only": true,
    "auto_detect_system_proxy": true,
    "manual_proxy_url": "http://127.0.0.1:7890"
  }
  ```

---

## 目录结构

```text
ai-manage/
├── claude/              # Claude 专属任务产出目录 (task_<id>/)
├── gemini/              # Gemini 专属任务产出目录 (task_<id>/)
├── gpt/                 # GPT / Codex 专属任务产出目录 (task_<id>/)
├── result/              # 最终验收通过的汇总报告与归档
├── core/                # 核心引擎 (db / cli_runner / git_ops / net_guard / token_monitor / diagnostics)
├── static/              # 多级极简 Web 指挥台前端 (index.html)
├── config/              # 配置模板 (config.example.json) 与本机私有配置 (config.json)
├── skills/              # 三端协作规范技能 (ai-manage-coordinator/SKILL.md)
├── mcp_server.py        # 标准 stdio JSON-RPC 2.0 本地 MCP 服务器
├── web_server.py        # 本地 Web 指挥部服务器 (127.0.0.1:8765)
├── setup_mcp.py         # 跨平台一键 MCP 自动注册脚本
└── 启动AI协同中枢.bat    # Windows 一键启动脚本（自动探测 Python 与路径）
```

## 常见问题排查
- **提示“未找到某家 CLI”**：确认对应 CLI 已加入系统 `PATH`（命令行输入 `claude --version` / `codex --version` / `agy --version` 能正常输出），或重启终端后再启动。
- **想看三家 Token 消耗**：点顶栏「5h余量估算」胶囊即可打开本地原生日志统计与可校准预算条（纯本地解析日志，不抓包、不窃取 Cookie）。
- **想撤回 AI 的代码改动**：在右侧栏点红色 **「一键回滚」**，即可丢弃隔离 Worktree 分支改动并完好切回主分支。
