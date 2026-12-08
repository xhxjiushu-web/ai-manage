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


def read_preview_file(file_path: str, max_bytes: int = 120_000) -> dict[str, Any]:
    p = Path(file_path)
    if not _is_under_allowed_roots(p):
        raise ValueError("出于安全限制，仅允许预览 D:\\ai-manage\\{claude,gemini,gpt,result}\\ 内的文件。")
    if not p.is_file():
        raise ValueError(f"文件不存在: {file_path}")
    raw = p.read_bytes()
    truncated = len(raw) > max_bytes
    text = raw[:max_bytes].decode("utf-8", errors="replace")
    return {"path": str(p), "name": p.name, "content": text, "truncated": truncated}


def open_local_folder(folder_path: str) -> tuple[bool, str]:
    p = Path(folder_path).resolve()
    if not p.exists():
        return False, f"目录不存在: {p}"
    target = p if p.is_dir() else p.parent
    # Only allow opening folders inside D:\ai-manage or D:\gravity
    allowed = (ROOT_DIR.resolve(), Path(r"D:\gravity").resolve())
    if not any(target.is_relative_to(a) for a in allowed):
        return False, "仅允许一键打开 D:\\ai-manage 或 D:\\gravity 下的本地目录。"
    subprocess.Popen(["explorer.exe", str(target)])
    return True, f"已在资源管理器中打开: {target}"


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
