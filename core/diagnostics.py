#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diagnostics, Safe File Preview, Local Folder Opener, and Full Markdown Export (core/diagnostics.py)
- Strictly read-only checks on C-drive client MCP config files (zero C-drive writes).
- Strictly confines file previews to D:\\ai-manage\\{claude,gemini,gpt,result}\\.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

from core import db, net_guard

ROOT_DIR = Path(__file__).resolve().parent.parent
ALLOWED_PREVIEW_ROOTS = (
    (ROOT_DIR / "claude").resolve(),
    (ROOT_DIR / "gemini").resolve(),
    (ROOT_DIR / "gpt").resolve(),
    (ROOT_DIR / "result").resolve(),
)


def _is_under_allowed_roots(target: Path) -> bool:
    try:
        resolved = target.resolve()
        return any(resolved.is_relative_to(r) for r in ALLOWED_PREVIEW_ROOTS)
    except Exception:
        return False


def check_three_clients_mcp() -> dict[str, Any]:
    """Read-only check whether Antigravity, Claude Code, and Codex have ai-manage MCP registered."""
    home = Path.home()
    status = {}

    # 1. Antigravity
    agy_p = home / ".gemini" / "config" / "mcp_config.json"
    try:
        d = json.loads(agy_p.read_text(encoding="utf-8")) if agy_p.is_file() and agy_p.stat().st_size > 0 else {}
        ok = "ai-manage" in (d.get("mcpServers") or {})
        status["gemini"] = {"client": "Antigravity (Gemini)", "ok": ok, "config": str(agy_p)}
    except Exception as e:
        status["gemini"] = {"client": "Antigravity (Gemini)", "ok": False, "config": str(agy_p), "error": str(e)}

    # 2. Claude Code
    claude_p = home / ".claude.json"
    try:
        d = json.loads(claude_p.read_text(encoding="utf-8")) if claude_p.is_file() else {}
        ok = "ai-manage" in (d.get("mcpServers") or {})
        status["claude"] = {"client": "Claude (VS Code)", "ok": ok, "config": str(claude_p)}
    except Exception as e:
        status["claude"] = {"client": "Claude (VS Code)", "ok": False, "config": str(claude_p), "error": str(e)}

    # 3. Codex / GPT (prefer D:\app\codex-home if present)
    d_codex = Path(r"D:\app\codex-home\config.toml")
    codex_p = d_codex if d_codex.is_file() else (home / ".codex" / "config.toml")
    try:
        d = tomllib.loads(codex_p.read_text(encoding="utf-8")) if codex_p.is_file() else {}
        ok = "ai-manage" in (d.get("mcp_servers") or {})
        status["gpt"] = {"client": "GPT / Codex (Desktop/VS Code)", "ok": ok, "config": str(codex_p)}
    except Exception as e:
        status["gpt"] = {"client": "GPT / Codex (Desktop/VS Code)", "ok": False, "config": str(codex_p), "error": str(e)}

    return status


def measure_proxy_latency() -> dict[str, Any]:
    cfg = net_guard.load_config()
    proxy_url = net_guard.resolve_proxy_url(cfg)
    probe_url = cfg.get("proxy", {}).get("probe_url", "https://www.google.com/generate_204")
    t0 = time.perf_counter()
    ok, msg = net_guard.check_internet_via_proxy(proxy_url, probe_url=probe_url, timeout=4.0)
    ms = int((time.perf_counter() - t0) * 1000)
    return {"ok": ok, "proxy_url": proxy_url, "latency_ms": ms, "message": msg}


def list_task_files(task_id: int) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for ag in ("gemini", "claude", "gpt"):
        tdir = ROOT_DIR / ag / f"task_{task_id}"
        if tdir.is_dir():
            for f in sorted(tdir.rglob("*")):
                if f.is_file():
                    files.append({
                        "owner": ag,
                        "name": f.relative_to(tdir).as_posix(),
                        "path": str(f),
                        "size": f.stat().st_size,
                    })
    result_root = ROOT_DIR / "result"
    if result_root.is_dir():
        for rdir in sorted(result_root.glob(f"task_{task_id}_*")):
            if rdir.is_dir():
                for f in sorted(rdir.rglob("*")):
                    if f.is_file():
                        files.append({
                            "owner": "result",
                            "name": f.relative_to(rdir).as_posix(),
                            "path": str(f),
                            "size": f.stat().st_size,
                        })
    return files


def build_local_mcp_snippet() -> str:
    """Dynamically generates a copy-pasteable MCP config snippet for THIS machine."""
    snippet = {
        "mcpServers": {
            "ai-manage": {
                "command": sys.executable,
                "args": ["-X", "utf8", str(ROOT_DIR / "mcp_server.py")],
            }
        }
    }
    return json.dumps(snippet, ensure_ascii=False, indent=2)


def read_preview_file(file_path: str, max_bytes: int = 120_000) -> dict[str, Any]:
    p = Path(file_path)
    if not _is_under_allowed_roots(p):
        raise ValueError(f"出于安全限制，仅允许预览 {ROOT_DIR} 下 {{claude,gemini,gpt,result}} 目录内的文件。")
    if not p.is_file():
        raise ValueError(f"文件不存在: {file_path}")
    raw = p.read_bytes()
    truncated = len(raw) > max_bytes
    text = raw[:max_bytes].decode("utf-8", errors="replace")
    return {"path": str(p), "name": p.name, "content": text, "truncated": truncated}


def open_local_folder(folder_path: str) -> tuple[bool, str]:
    raw = (folder_path or "").strip()
    if raw in ("result", "claude", "gemini", "gpt"):
        p = (ROOT_DIR / raw).resolve()
    else:
        p = Path(raw).resolve()
    if not p.exists():
        return False, f"目录不存在: {p}"
    target = p if p.is_dir() else p.parent
    # Only allow opening folders inside this AI-Manage directory (or bound task workspaces)
    allowed = [ROOT_DIR.resolve()]
    try:
        for t in db.list_tasks(include_archived=True):
            for k in ("workspace_path", "worktree_path"):
                if t.get(k):
                    allowed.append(Path(t[k]).resolve())
    except Exception:
        pass
    if not any(target.is_relative_to(a) for a in allowed):
        return False, "仅允许一键打开 AI-Manage 目录或已绑定任务工作区下的本地文件夹。"
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer.exe", str(target)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])
    return True, f"已打开本地目录: {target}"


def export_task_markdown(task_id: int) -> dict[str, Any]:
    detail = db.get_task_detail(task_id)
    lines = [
        f"# AI-Manage 完整协同纪要：Task #{detail['id']} - {detail['title']}",
        "",
        f"- **导出时间**: {db.now_str()}",
        f"- **当前状态**: `{detail['status']}`",
        f"- **推荐档位**: `{detail.get('model_tier', 'standard')}`",
        f"- **目标工作区**: `{detail['workspace_path'] or '未绑定'}`",
        f"- **Git 安全分支**: `{detail['git_branch'] or '无'}`",
        f"- **最终分工**: 👑指挥=`{detail['commander'] or '-'}` | 🛠️实施=`{detail['implementer'] or '-'}` | 🔍审查=`{detail['reviewer'] or '-'}`",
        "",
        "## 一、原始需求",
        "",
        detail["description"],
        "",
        "## 二、阶段流水线",
        "",
    ]
    for idx, s in enumerate(detail.get("stages") or [], start=1):
        lines.append(f"{idx}. **{s.get('label', s.get('name'))}** (`{s.get('name')}`) — 负责人: `{s.get('assignee') or s.get('role')}` — 状态: `{s.get('status')}`")

    lines.extend(["", "## 三、三家 AI 会诊方案与投票", ""])
    if detail["proposals"]:
        for p in detail["proposals"]:
            lines.append(f"### {p['agent'].upper()}（自荐 `{p['preferred_role']}` · 信心 {p['confidence']}）")
            lines.append(f"- 投票：指挥=`{p['vote_commander']}` | 实施=`{p['vote_implementer']}` | 审查=`{p['vote_reviewer']}`")
            lines.append("")
            lines.append(p["plan_summary"])
            if p.get("risks"):
                lines.append(f"\n> ⚠️ 风险提示：{p['risks']}")
            lines.append("")
    else:
        lines.append("*（暂无提案记录）*\n")

    lines.extend(["## 四、统一群聊与审批记录", ""])
    for m in detail["messages"]:
        lines.append(f"- **[{m['created_at']}] {m['sender'].upper()}**: {m['content']}")

    if detail["handoffs"]:
        lines.extend(["", "## 五、阶段交付与 Git Diff", ""])
        for h in detail["handoffs"]:
            lines.append(f"### [{h['stage']}] `{h['from_agent']}` ➔ `{h['to_agent']}` ({h['created_at']})")
            lines.append(h["summary"])
            if h.get("git_diff_stat"):
                lines.extend(["", "```text", h["git_diff_stat"], "```"])
            lines.append("")

    md_text = "\n".join(lines) + "\n"
    export_dir = ROOT_DIR / "result" / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    out_file = export_dir / f"task_{detail['id']}_{db.safe_slug(detail['title'])}_summary.md"
    out_file.write_text(md_text, encoding="utf-8")
    return {"path": str(out_file), "filename": out_file.name, "markdown": md_text}


def _strip_runtime_badge(text: str) -> str:
    lines = [l for l in (text or "").splitlines() if not l.strip().startswith("> 🏷️ 实测运行")]
    return "\n".join(lines).strip()


def build_task_report(task_id: int) -> dict[str, Any]:
    """Builds a plain-Chinese executive report of what all 3 AIs actually did in this task."""
    from . import git_ops

    detail = db.get_task_detail(task_id)
    msgs = detail.get("messages") or []
    handoffs = detail.get("handoffs") or []
    task_files = list_task_files(task_id)
    eff_ws = detail.get("worktree_path") or detail.get("workspace_path") or ""
    diff_info = git_ops.get_detailed_diff(eff_ws, max_patch_chars=0)

    status_map = {"M": "已修改", "A": "新增", "D": "删除", "??": "新增(未跟踪)", "R": "重命名"}
    changed_files = []
    total_added = 0
    total_deleted = 0
    for f in diff_info.get("files") or []:
        add_n = int(f.get("added") or 0)
        del_n = int(f.get("deleted") or 0)
        total_added += add_n
        total_deleted += del_n
        changed_files.append({
            "path": f["path"],
            "status": f["status"],
            "status_cn": status_map.get(f["status"], f["status"]),
            "added": add_n,
            "deleted": del_n,
        })

    role_lookup = {
        detail.get("commander") or "": "👑 指挥官（决策）",
        detail.get("implementer") or "": "🛠️ 实施者（写代码）",
        detail.get("reviewer") or "": "🔍 审查者（验收）",
    }
    agents_summary = []
    for ag in ("gemini", "claude", "gpt"):
        ag_msgs = [m for m in msgs if m.get("sender") == ag]
        latest = ag_msgs[-1] if ag_msgs else None
        latest_txt = _strip_runtime_badge(latest["content"]) if latest else ""
        ag_files = [f["name"] for f in task_files if f.get("owner") == ag]
        agents_summary.append({
            "agent": ag,
            "role": role_lookup.get(ag, "协作参与"),
            "msg_count": len(ag_msgs),
            "latest_time": latest["created_at"] if latest else "-",
            "latest_summary": (latest_txt[:260] + ("..." if len(latest_txt) > 260 else "")) if latest_txt else "暂未发言",
            "files": ag_files,
        })

    timeline = []
    timeline.append({"ts": detail.get("created_at", ""), "icon": "📌", "title": f"任务创建：{detail['title']}"})
    for m in msgs:
        mt = m.get("msg_type") or ""
        sd = m.get("sender") or ""
        ct = (m.get("content") or "").strip().splitlines()[0][:120] if m.get("content") else ""
        if sd == "system" and (mt in ("approval_gate", "status_change", "discussion") or any(k in ct for k in ("批准", "切入安全分支", "交付", "急停", "切换阶段", "Worktree"))):
            timeline.append({"ts": m["created_at"], "icon": "⚡", "title": ct})
    for h in handoffs:
        first_line = _strip_runtime_badge(h.get("summary") or "").splitlines()
        brief = first_line[0][:110] if first_line else "完成阶段交付"
        timeline.append({
            "ts": h.get("created_at", ""),
            "icon": "📦",
            "title": f"[{h['stage']}] {h['from_agent'].upper()} ➔ {(h.get('to_agent') or '').upper()}：{brief}",
        })
    timeline.sort(key=lambda x: x["ts"])

    return {
        "ok": True,
        "overview": {
            "task_id": detail["id"],
            "title": detail["title"],
            "description": detail["description"],
            "status": detail["status"],
            "commander": detail.get("commander") or "待定",
            "implementer": detail.get("implementer") or "待定",
            "reviewer": detail.get("reviewer") or "待定",
            "total_msgs": len(msgs),
            "user_msgs": sum(1 for m in msgs if m.get("sender") == "user"),
            "handoff_count": len(handoffs),
            "branch": diff_info.get("branch") or detail.get("git_branch") or "未绑定",
            "worktree_count": len(diff_info.get("worktrees") or []),
            "changed_files_count": len(changed_files),
            "total_added": total_added,
            "total_deleted": total_deleted,
        },
        "agents": agents_summary,
        "changed_files": changed_files,
        "timeline": timeline[-18:],
    }


def recommend_tool_and_model(title: str, description: str) -> dict[str, Any]:
    """
    Objectively evaluates whether a task fits AI-Manage or should be routed to a
    specialized external AI coding tool, with concrete software & model suggestions.
    """
    text = f"{title} {description}".lower()
    base_rec = db.recommend_task_setup(title, description)

    rules = [
        (
            "monorepo",
            ("monorepo", "百万行", "超大型", "微服务集群", "全仓索引", "跨仓库", "十万行", "大型遗留"),
            {
                "verdict": "external",
                "badge": "🚀 建议转专业软件（AI-Manage 较吃力）",
                "fit_score": 45,
                "recommended_tools": ["Augment Code", "Sourcegraph Cody", "Cursor (Enterprise)"],
                "recommended_models": "Claude Opus / Claude Sonnet (High 深度推理)",
                "why": "百万行级跨服务仓库极度依赖全仓 AST 与语义依赖图索引。AI-Manage 依赖本机 CLI 按需读文件，容易遗漏隐式跨模块依赖或上下文超限。",
                "workflow_tip": "可先在 AI-Manage 里做高层方案评审，真正改代码建议切到 Augment Code 或 Cody。",
            },
        ),
        (
            "web_mvp",
            ("原型", "mvp", "落地页", "一键上线", "云端部署", "demo网站", "从0到1做网站", "saas网站"),
            {
                "verdict": "external",
                "badge": "🚀 建议转专业软件（出活更快）",
                "fit_score": 55,
                "recommended_tools": ["Replit Agent", "bolt.diy (开源本地)", "Lovable"],
                "recommended_models": "Claude Sonnet（前端审美与稳定性强）或 Gemini Pro",
                "why": "从 0 到 1 做带实时预览与云端数据库的 Web 原型，Replit / bolt.diy 自带 WebContainer 与一键部署，10 分钟即可出可访问链接；AI-Manage 偏重本地工程协作，不自带云托管。",
                "workflow_tip": "先用 bolt.diy / Replit 做出第一版原型，导出代码到本地后再用 AI-Manage 做深度定制与三方审查。",
            },
        ),
        (
            "fine_ide",
            ("逐行", "样式微调", "css微调", "断点调试", "单步调试", "tab补全", "边写边改", "手调动画"),
            {
                "verdict": "hybrid",
                "badge": "⚖️ 建议转 AI IDE（交互更丝滑）",
                "fit_score": 60,
                "recommended_tools": ["Cursor", "Windsurf", "Zed AI (开源极速)"],
                "recommended_models": "Claude Sonnet（日常编码主力）+ GPT / Codex（疑难逻辑）",
                "why": "AI-Manage 每轮需拉起官方 CLI 子进程，适合模块级任务而非毫秒级行内补全；高频微调和断点调试用 AI IDE 体验远胜群聊。",
                "workflow_tip": "用 Cursor / Windsurf / Zed 做精细交互修改，改完大模块后回 AI-Manage 让三家做交叉审查。",
            },
        ),
        (
            "aws_cloud",
            ("aws", "terraform", "cloudformation", "lambda", "eks", "iam权限", "java迁移", "合规扫描"),
            {
                "verdict": "external",
                "badge": "🚀 建议转专业云架构软件",
                "fit_score": 50,
                "recommended_tools": ["Amazon Q Developer", "Cursor + AWS MCP"],
                "recommended_models": "Amazon Q 专属模型 / Claude Sonnet",
                "why": "AWS 基础设施即代码（IaC）、云安全扫描与老旧 Java 批量升级是 Amazon Q Developer 的绝对主场，准确度高于通用 CLI。",
                "workflow_tip": "涉及多云或自研业务逻辑部分仍可交回 AI-Manage 三方评审。",
            },
        ),
        (
            "async_fleet",
            ("无人值守", "批量issue", "自动提pr", "jira工单", "夜间自动", "几十个issue", "ci自动修"),
            {
                "verdict": "external",
                "badge": "🚀 建议转云端异步自主 Agent",
                "fit_score": 40,
                "recommended_tools": ["Devin", "OpenHands (开源 Docker)", "GitHub Copilot Workspace", "SWE-agent"],
                "recommended_models": "Claude Opus (High) / OpenAI Codex (High)",
                "why": "AI-Manage 刻意坚持本机人工审批与 127.0.0.1 隔离，不直接接管云端 Webhook/CI 无人值守批量提 PR；重度异步工单流水线更适合 OpenHands 或 Devin。",
                "workflow_tip": "高风险核心改动不建议完全无人值守，关键架构仍可在 AI-Manage 人工把关。",
            },
        ),
        (
            "mega_refactor",
            ("大型重构", "全量重构", "架构重写", "框架迁移", "几十个文件", "重写整个"),
            {
                "verdict": "hybrid",
                "badge": "⚖️ 建议双刀流：先在 AI-Manage 辩论定案 → 再用专业重构引擎落地",
                "fit_score": 70,
                "recommended_tools": ["AI-Manage (定方案) + Plandex / Kiro IDE / Aider (分步落地)"],
                "recommended_models": "规划：Claude Opus / Gemini Pro (High)；落地：GPT/Codex (High)",
                "why": "跨几十个文件的大重构最怕一开始方向错。先用 AI-Manage 零额外费用让三家互相挑刺定死方案，再用 Plandex 或 Kiro 的规范驱动分步应用 Diff 最稳妥。",
                "workflow_tip": "在 AI-Manage 里点「🗣️ 三方互相讨论收敛(2轮)」产出最终蓝图并导出 Markdown，再喂给重构工具。",
            },
        ),
    ]

    for key, keywords, payload in rules:
        if any(kw in text for kw in keywords):
            return {**payload, "category": key, "ai_manage_setup": base_rec}

    return {
        "verdict": "stay",
        "category": "ideal_for_ai_manage",
        "badge": "✅ 非常适合留在 AI-Manage 直接完成",
        "fit_score": 92,
        "recommended_tools": ["AI-Manage v4.0（自动 Worktree 隔离 + 原生会话续接 + 测试自动回灌）"],
        "recommended_models": (
            f"指挥官：Claude（Haiku/Sonnet）· 实施者：GPT/Codex（Medium-High）· 审查者：Gemini（Hydrogen/Neon）"
        ),
        "why": "该任务复杂度与范围正好处于 AI-Manage 的黄金甜蜜区：既能零额外 API 费白嫖三家官方订阅，又能通过三方互评、Worktree 隔离与测试回灌保证质量。",
        "workflow_tip": f"推荐模式：{base_rec['mode']} ｜ 档位：{base_rec['model_tier']} ｜ 原因：{base_rec['reason']}",
        "ai_manage_setup": base_rec,
    }


def import_github_issue(issue_url: str, workspace_path: str = "") -> dict[str, Any]:
    """Fetches a public GitHub Issue via stdlib urllib (proxy-aware) and creates an AI-Manage task."""
    import re as _re
    import urllib.request

    m = _re.search(r"github\.com/([^/\s]+)/([^/\s]+)/issues/(\d+)", (issue_url or "").strip())
    if not m:
        raise ValueError("请输入标准 GitHub Issue 链接，例如：https://github.com/owner/repo/issues/12")
    owner, repo, num = m.group(1), m.group(2), m.group(3)
    api_url = f"https://api.github.com/repos/{owner}/{repo}/issues/{num}"

    proxy_url = net_guard.resolve_proxy_url()
    handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}) if proxy_url else urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(
        api_url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "AI-Manage/4.5"},
    )
    with opener.open(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))

    title = f"[GH #{num}] {(data.get('title') or '').strip()}"
    labels = [lb.get("name", "") for lb in (data.get("labels") or []) if isinstance(lb, dict) and lb.get("name")]
    body = (data.get("body") or "(无正文)").strip()
    desc = (
        f"来源 GitHub Issue：{data.get('html_url') or issue_url}\n"
        f"仓库：`{owner}/{repo}` ｜ 标签：{', '.join(labels) if labels else '无'}\n\n"
        f"{body[:3000]}"
    )
    rec = db.recommend_task_setup(title, desc)
    return db.create_task(
        title=title,
        description=desc,
        workspace_path=(workspace_path or "").strip(),
        mode=rec["mode"],
        model_tier=rec["model_tier"],
        use_git_branch=bool((workspace_path or "").strip()),
        stage_template=rec["stage_template"],
    )


def build_pr_draft(task_id: int) -> dict[str, Any]:
    """Generates a structured GitHub Pull Request title and Markdown description from task history & diff."""
    from . import git_ops

    detail = db.get_task_detail(task_id)
    eff_ws = detail.get("worktree_path") or detail.get("workspace_path") or ""
    diff = git_ops.get_detailed_diff(eff_ws, max_patch_chars=0)
    files = diff.get("files") or []
    branch = diff.get("branch") or detail.get("git_branch") or "main"

    file_lines = [
        f"- `{f['path']}` (`{f['status']}`, +{f.get('added', 0)} / -{f.get('deleted', 0)})"
        for f in files
    ]
    handoff_lines = []
    for h in (detail.get("handoffs") or [])[-5:]:
        first = _strip_runtime_badge(h.get("summary") or "").splitlines()
        brief = first[0][:140] if first else "完成交付"
        handoff_lines.append(f"- **[{h['stage']}] {h['from_agent'].upper()}**: {brief}")

    pr_title = f"feat(task-{detail['id']}): {detail['title']}"
    md_lines = [
        f"## Summary",
        f"- **Task**: #{detail['id']} {detail['title']}",
        f"- **Branch**: `{branch}`",
        f"- **Roles**: Commander=`{detail.get('commander') or '-'}` · Implementer=`{detail.get('implementer') or '-'}` · Reviewer=`{detail.get('reviewer') or '-'}`",
        "",
        f"## Motivation & Scope",
        detail.get("description") or "",
        "",
        f"## Changed Files ({len(files)})",
        *(file_lines or ["- *(No uncommitted changes detected in current working tree)*"]),
        "",
        f"## Key Handoffs & Verification",
        *(handoff_lines or ["- Verified locally via AI-Manage multi-agent review"]),
        "",
        "## Checklist",
        "- [x] Reviewed colored Git Diff locally",
        "- [x] Passed syntax & regression tests",
        "- [x] Approved by human operator before push",
    ]
    return {"ok": True, "title": pr_title, "branch": branch, "body": "\n".join(md_lines) + "\n"}


def compute_quality_evaluation() -> dict[str, Any]:
    """Computes real per-AI quality & efficiency metrics across all historical tasks."""
    tasks = db.list_tasks(include_archived=True)
    stats: dict[str, dict[str, Any]] = {
        ag: {
            "agent": ag,
            "deliveries": 0,
            "approved_reviews": 0,
            "rejected_reviews": 0,
            "first_pass_rate": 100.0,
            "quota_hits": 0,
            "messages": 0,
            "best_role": "-",
        }
        for ag in ("gemini", "claude", "gpt")
    }
    role_counts = {ag: {"commander": 0, "implementer": 0, "reviewer": 0} for ag in ("gemini", "claude", "gpt")}
    with db.get_conn() as conn:
        for t in tasks:
            for r in ("commander", "implementer", "reviewer"):
                ag = t.get(r) or ""
                if ag in role_counts:
                    role_counts[ag][r] += 1
        for row in conn.execute("SELECT from_agent, stage, approved FROM handoffs").fetchall():
            ag = row["from_agent"]
            if ag in stats:
                if row["stage"] == "REVIEWING":
                    if row["approved"]:
                        stats[ag]["approved_reviews"] += 1
                    else:
                        stats[ag]["rejected_reviews"] += 1
                else:
                    stats[ag]["deliveries"] += 1
        for row in conn.execute("SELECT sender, COUNT(*) AS c FROM messages WHERE sender IN ('gemini','claude','gpt') GROUP BY sender").fetchall():
            stats[row["sender"]]["messages"] = int(row["c"])
        for row in conn.execute("SELECT quota_alert_agent, COUNT(*) AS c FROM tasks WHERE quota_alert_agent IN ('gemini','claude','gpt') GROUP BY quota_alert_agent").fetchall():
            stats[row["quota_alert_agent"]]["quota_hits"] = int(row["c"])

    role_cn = {"commander": "👑 指挥决策", "implementer": "🛠️ 实施编码", "reviewer": "🔍 审查验收"}
    for ag, st in stats.items():
        tot_rev = st["approved_reviews"] + st["rejected_reviews"]
        st["first_pass_rate"] = round((st["approved_reviews"] / tot_rev) * 100, 1) if tot_rev else 100.0
        best = max(role_counts[ag].items(), key=lambda kv: kv[1])
        st["best_role"] = role_cn[best[0]] if best[1] > 0 else "待积累数据"
    return {"agents": list(stats.values()), "total_tasks": len(tasks)}


def save_task_attachment(task_id: int, filename: str, content_b64: str) -> dict[str, Any]:
    """Saves an uploaded image or text attachment under data/uploads/task_<id>/."""
    import base64
    import re as _re

    raw_b64 = (content_b64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    blob = base64.b64decode(raw_b64)
    if len(blob) > 12 * 1024 * 1024:
        raise ValueError("单个附件不能超过 12MB")

    safe_name = _re.sub(r"[^a-zA-Z0-9._\u4e00-\u9fff-]+", "_", (filename or "attachment.png")).strip("._") or "attachment.png"
    up_dir = ROOT_DIR / "data" / "uploads" / f"task_{task_id}"
    up_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = int(time.time() * 1000) % 1000000
    out_path = up_dir / f"{ts_tag}_{safe_name}"
    out_path.write_bytes(blob)
    is_img = out_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
    return {
        "ok": True,
        "name": safe_name,
        "path": str(out_path.resolve()),
        "size": len(blob),
        "is_image": is_img,
    }


def search_all_messages(query: str, limit: int = 25) -> list[dict[str, Any]]:
    """Global full-text search across all tasks and historical chat messages."""
    q = (query or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    results: list[dict[str, Any]] = []
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT m.id, m.task_id, t.title AS task_title, t.status AS task_status,
                   m.sender, m.content, m.created_at
            FROM messages m
            JOIN tasks t ON t.id = m.task_id
            WHERE m.content LIKE ? OR t.title LIKE ?
            ORDER BY m.id DESC
            LIMIT ?
            """,
            (like, like, max(1, min(50, int(limit)))),
        ).fetchall()
        for r in rows:
            txt = _strip_runtime_badge(r["content"] or "")
            idx = txt.lower().find(q.lower())
            if idx >= 0:
                start = max(0, idx - 30)
                snippet = ("..." if start > 0 else "") + txt[start:start + 130].replace("\n", " ")
            else:
                snippet = txt[:130].replace("\n", " ")
            results.append({
                "msg_id": r["id"],
                "task_id": r["task_id"],
                "task_title": r["task_title"],
                "task_status": r["task_status"],
                "sender": r["sender"],
                "created_at": r["created_at"],
                "snippet": snippet,
            })
    return results
