<div align="center">

# ⚡ AI-Manage v4.7

**Zero-Dependency Local Multi-AI Coding Orchestrator for Gemini, Claude & GPT/Codex**  
**纯 Python 零依赖 · 本地多 AI 自主协商、协同编码与可视化指挥中枢**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-22c55e)](#)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-5e6ad2)](#)
[![MCP Ready](https://img.shields.io/badge/MCP-Stdio%20Server-f97316)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

*Orchestrate your own **official Gemini (`agy`/`gemini`), Claude (`claude`), and GPT (`codex`) CLIs** in one Linear-style desktop command center — with **0 extra API fees**, **auto Git Worktree isolation**, **AST Repo-Map**, **native `--resume` sessions**, **colored Diff review**, and **human-in-the-loop approval gates**.*

[核心亮点](#-核心亮点) · [界面预览](#-界面预览) · [3分钟上手](#-3-分钟快速上手) · [横向对比](#-为什么做-ai-manage横向客观对比) · [English Quick Start](#-english-quick-start)

</div>

---

## 📸 界面预览

### 1. 联合指挥室（三家官方 CLI 并发 + 实时活动卡片 + 一键指令填入）
![AI-Manage Command Center](docs/screenshots/command-center.jpg)

### 2. 大白话「📊 任务汇报」（三家分工进展一目了然 + 里程碑时间线）
![AI-Manage Task Report](docs/screenshots/task-report.jpg)

### 3. 多任务 5 列看板（协商中 / 待批准 / 实施中 / 审查中 / 已完成）
![AI-Manage Kanban Board](docs/screenshots/kanban.jpg)

---

## ✨ 核心亮点

- **零额外 API 费用 · 0 封号风险**：不抓包、不窃取 Cookie、不逆向协议；直接调用你本机已登录的官方 CLI（`claude`、`codex`、`agy`/`gemini`），完全复用个人已有订阅。
- **零外部依赖 · 开箱即用**：纯 Python 3.10+ 标准库 + SQLite WAL + 原生 HTML/JS，**不需要 Docker、不需要 Node.js、不需要 `pip install`**。
- **三 AI 同群互评 + 角色投票（Council Voting）**：自动两轮研讨（独立发言 ➔ 互相点评挑刺），投票推选 👑指挥官 / 🛠️实施者 / 🔍审查者；决策位发言自动给出以 `@目标AI` 开头的可执行指令，支持前端 **「🚀 填入输入框」** 一键转发。
- **任务级自动 Git Worktree 强绑定**：批准任务或点「🌳 绑定任务Worktree」后，三家 AI 自动共享同一 `.ai-worktrees/t<id>-task` 隔离目录，零主分支污染；支持红删绿增彩色 Diff 审阅、打回修改、一键合并与一键回滚。
- **轻量 AST 仓库地图（Repo-Map）+ 原生会话续接（`--resume`）**：首轮自动注入项目类/函数符号地图减少重复读文件，后续轮次自动续接三家 CLI 原生会话 ID（过期自动无感回退新会话）。
- **测试失败自动回灌闭环（最多 2 轮防烧额度）**：一键运行测试，失败自动将尾部报错喂给实施者定向修复并重测，严格封顶 2 轮防死循环。
- **Linear / Raycast 风格多级极简工作台**：左侧 60px 一级图标导航栏（指挥室 / 看板 / 代码 / 汇报 / 🧭 智能选型推荐 / 引擎 / 自检）+ `Ctrl+K` 跨任务全文搜索与快捷命令面板 + **暗黑/护眼/浅色三套主题** + 字号调节 + 左右栏自由拖拽调宽 + 完整 Markdown 表格/复选框渲染。
- **截图附件 + 提示词模板 + 三列同屏流式对比**：支持 `Ctrl+V` 直接粘贴截图（Codex 原生 `-i` 传图、Claude/Gemini 自动读取）、自定义提示词模板库，以及 ChatHub 风格左中右三列实时流式对比视图。
- **四层防卡死与容错保护**：
  1. 全阶段默认 **600 秒（10 分钟）**单轮硬超时自动中止，**绝不自动重试**；
  2. 运行中的实时活动卡片支持 **「🔀 中途纠偏」**，顶栏支持 **「⏹️ 急停」** 瞬间终止子进程树；
  3. 任务静默 **10 分钟**顶栏温和提醒（0 Token 消耗）+ 文件锁 TTL 自动过期；
  4. 可选**代理断网防直连熔断** + 顶栏 **「🔄 重启」** 0.3 秒热重启。
- **GitHub Issue / PR 联动 + 质量回溯评测**：粘贴公开 GitHub Issue 链接一键建任务，验收后一键生成结构化 PR Markdown 草稿；基于真实历史任务统计三家一次通过率、交付数与本地 5h/7d Token 预算余量。

---

## 🏗️ 协同架构

```mermaid
flowchart LR
    U["用户（人类审批与拍板）"] --> UI["Linear 风格多级 Web 指挥台 (127.0.0.1:8765)"]
    UI --> API["web_server.py (纯 Python 标准库)"]
    API --> DB["SQLite WAL 状态引擎 & 文件锁"]
    API --> WT["Git Worktree 隔离层 (.ai-worktrees/)"]
    API --> RM["AST Repo-Map 符号索引"]
    API --> CLI["cli_runner.py 流式调度 + --resume"]
    CLI --> G["🔵 Gemini (agy/gemini CLI)"]
    CLI --> C["🟠 Claude (claude CLI)"]
    CLI --> P["🟢 GPT (codex CLI)"]
    G & C & P <--> MCP["mcp_server.py (本地 stdio MCP)"]
    MCP <--> DB
```

---

## 🚀 3 分钟快速上手

### 1. 环境准备
- **Python 3.10+**（Windows 安装时请勾选 `Add Python to PATH`）和 **Git**；
- 在本机安装并登录你拥有的官方 CLI（**不必三家都装齐，装了哪几家就自动启用哪几家**）：
  - Claude Code CLI（`claude`）
  - Codex CLI / VS Code Codex（`codex`）
  - Antigravity CLI（`agy`）或 Gemini CLI（`gemini`），或在「⚙️ 引擎」填入 Gemini API Key

### 2. 克隆与一键注册 MCP
```bash
git clone https://github.com/xhxjiushu-web/ai-manage.git
cd ai-manage

# 可选（推荐）：自动探测本机 Python 与目录，无损注册 MCP 到 Antigravity / Claude / Codex
python setup_mcp.py
```

### 3. 启动指挥部
- **Windows**：直接双击根目录的 **`启动AI协同中枢.bat`**（自动弹出独立无地址栏桌面窗口）。
- **macOS / Linux**：
  ```bash
  python3 -X utf8 web_server.py
  ```
  浏览器自动打开 `http://127.0.0.1:8765`。

### 4. 代理与安全配置（按需）
首次启动会自动从 `config/config.example.json` 生成本机私有 `config/config.json`（已 `.gitignore`，不泄露个人配置）：
- 默认 `auto_detect_system_proxy: true` 且 `enforce_proxy_only: false`，无论直连还是代理用户均可直接启动；
- 如需开启**强制代理 + 断网熔断退出**，在 `config/config.json` 中设置：
  ```json
  "proxy": {
    "enforce_proxy_only": true,
    "auto_detect_system_proxy": true,
    "manual_proxy_url": "http://127.0.0.1:7890"
  }
  ```

---

## ⚖️ 为什么做 AI-Manage？（横向客观对比）

| 维度 | **AI-Manage v4.5** | **Cursor / Windsurf** | **OpenHands / Devin** | **Vibe Kanban / Conductor** |
| :--- | :---: | :---: | :---: | :---: |
| **复用三家个人订阅（0 额外 API 费）** | ✅ 原生官方 CLI | ❌ 订阅+超额按量 | ❌ API Key / 高价云费 | ✅ 支持官方 CLI |
| **三家异构 AI 同群互评 + 角色投票** | ✅ 独创核心 | ❌ 单 AI 对话 | ❌ 单 Agent 架构 | ❌ 单卡单 AI |
| **零依赖部署（无 Docker / Node.js）** | ✅ 纯 Python 标准库 | ✅ 桌面安装包 | ❌ 强依赖 Docker/云端 | ❌ 需 Node/Mac 环境 |
| **自动 Git Worktree 隔离 + 彩色 Diff** | ✅ 内置 | ⚠️ 需手动管理分支 | ✅ 容器隔离 | ✅ 内置 |
| **逐行 Tab 补全 / 断点交互微调** | ⚠️ 非强项（建议配合 IDE） | ✅ 行业顶尖 | ❌ 非强项 | ⚠️ 需切回 IDE |

> **客观定位**：AI-Manage 不是要替代 Cursor / VS Code，而是你的 **“多 AI 架构评审委员会 + 独立模块并行交付中枢”**。内置的 **「🧭 选型」** 窗口甚至会在任务超出本地 CLI 舒适区（如百万行 Monorepo、云端一键 MVP 等）时，诚实推荐你切到更合适的专业软件。

---

## 🌍 English Quick Start

**AI-Manage** is a zero-dependency Python (3.10+) local command center that orchestrates **Gemini**, **Claude**, and **GPT/Codex** official CLIs together with Council Voting, automatic Git Worktree isolation, AST Repo-Map, native `--resume` session continuity, colored Diff review, and a Linear-style multi-level UI.

```bash
git clone https://github.com/xhxjiushu-web/ai-manage.git
cd ai-manage
python3 setup_mcp.py          # Optional: auto-register local stdio MCP server
python3 -X utf8 web_server.py # Opens http://127.0.0.1:8765 (Windows: double-click 启动AI协同中枢.bat)
```

---

## 📁 目录结构

```text
ai-manage/
├── claude/              # Claude 专属任务产出目录 (task_<id>/)
├── gemini/              # Gemini 专属任务产出目录 (task_<id>/)
├── gpt/                 # GPT / Codex 专属任务产出目录 (task_<id>/)
├── result/              # 最终验收通过的汇总报告与归档
├── core/                # 核心引擎 (db / cli_runner / git_ops / repo_map / net_guard / token_monitor / diagnostics)
├── static/              # Linear 风格多级极简前端 (index.html)
├── docs/screenshots/    # 项目展示截图
├── config/              # 配置模板 (config.example.json) 与本机私有配置 (config.json)
├── skills/              # 三端协作规范技能 (ai-manage-coordinator/SKILL.md)
├── mcp_server.py        # 标准 stdio JSON-RPC 2.0 本地 MCP 服务器
├── web_server.py        # 本地 Web 指挥部服务器 (127.0.0.1:8765)
├── setup_mcp.py         # 跨平台一键 MCP 自动注册脚本
└── 启动AI协同中枢.bat    # Windows 一键启动脚本
```

## 📄 License
[MIT](LICENSE)
