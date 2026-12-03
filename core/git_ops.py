#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Git Safe Branch & Diff helper (core/git_ops.py)
Provides automatic git init, task safety branch creation, diff stats, merge, and rollback.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path


def _run_git(ws: Path, args: list[str], timeout: int = 10) -> tuple[int, str, str]:
    res = subprocess.run(
        ["git", *args],
        cwd=str(ws),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return res.returncode, res.stdout.strip(), res.stderr.strip()


def slugify(text: str, max_len: int = 24) -> str:
    s = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", text).strip("-")
    return (s[:max_len] or "task").strip("-")


def ensure_git_repo(workspace_path: str) -> tuple[bool, str]:
    ws = Path(workspace_path)
    ws.mkdir(parents=True, exist_ok=True)
    code, _, _ = _run_git(ws, ["rev-parse", "--is-inside-work-tree"])
    if code == 0:
        return True, "已是 Git 仓库"
    c1, _, err1 = _run_git(ws, ["init"])
    if c1 != 0:
        return False, f"git init 失败: {err1}"
    # Ensure initial commit exists so branches can be created cleanly
    _run_git(ws, ["add", "-A"])
    _run_git(ws, ["commit", "--allow-empty", "-m", "chore: initial snapshot by ai-manage"])
    return True, "已自动初始化 Git 仓库并建立初始存档"


def create_task_branch(workspace_path: str, task_id: int, title: str, prefix: str = "ai-task/") -> tuple[bool, str, str]:
    ws = Path(workspace_path)
    ok, msg = ensure_git_repo(workspace_path)
    if not ok:
        return False, "", msg

    # Ensure HEAD exists
    code_head, _, _ = _run_git(ws, ["rev-parse", "--verify", "HEAD"])
    if code_head != 0:
        _run_git(ws, ["commit", "--allow-empty", "-m", "chore: base snapshot"])

    branch_name = f"{prefix}t{task_id}-{slugify(title)}"
    code_chk, _, _ = _run_git(ws, ["rev-parse", "--verify", branch_name])
    if code_chk == 0:
        c, _, err = _run_git(ws, ["checkout", branch_name])
    else:
        c, _, err = _run_git(ws, ["checkout", "-b", branch_name])
    if c != 0:
        return False, "", f"切换分支失败: {err}"
    return True, branch_name, f"已切入安全分支 `{branch_name}`"


def capture_diff_summary(workspace_path: str) -> str:
    if not (workspace_path or "").strip():
        return ""
    ws = Path(workspace_path)
    if not ws.is_dir():
        return ""
    c1, st, _ = _run_git(ws, ["status", "--short"])
    if c1 != 0:
        return ""
    _, df, _ = _run_git(ws, ["diff", "--stat"])
    parts = []
    if st:
        parts.append("【变更文件】\n" + st[:2000])
    if df:
        parts.append("【改动统计】\n" + df[:2000])
    return "\n\n".join(parts)


def get_current_branch(workspace_path: str) -> str:
    ws = Path(workspace_path)
    if not ws.is_dir():
        return ""
    c, out, _ = _run_git(ws, ["rev-parse", "--abbrev-ref", "HEAD"])
    return out if c == 0 else ""


def rollback_task_branch(workspace_path: str, branch_name: str) -> tuple[bool, str]:
    ws = Path(workspace_path)
    if not ws.is_dir():
        return False, "工作区目录不存在"
    # Determine default base branch (main or master)
    base = "main"
    c_main, _, _ = _run_git(ws, ["rev-parse", "--verify", "main"])
    if c_main != 0:
        c_master, _, _ = _run_git(ws, ["rev-parse", "--verify", "master"])
        if c_master == 0:
            base = "master"
        else:
            return False, "未找到 main 或 master 主分支，请手动切换回滚"
    _run_git(ws, ["reset", "--hard"])
    c_co, _, err = _run_git(ws, ["checkout", base])
    if c_co != 0:
        return False, f"切回主分支 {base} 失败: {err}"
    if branch_name and branch_name != base:
        _run_git(ws, ["branch", "-D", branch_name])
    return True, f"已回滚至 `{base}` 并清理安全分支 `{branch_name}`"


def merge_task_branch(workspace_path: str, branch_name: str, task_id: int) -> tuple[bool, str]:
    ws = Path(workspace_path)
    if not ws.is_dir():
        return False, "工作区目录不存在"
    _run_git(ws, ["add", "-A"])
    _run_git(ws, ["commit", "-m", f"feat(ai-manage): complete task #{task_id}"])

    base = "main"
    c_main, _, _ = _run_git(ws, ["rev-parse", "--verify", "main"])
    if c_main != 0:
        c_master, _, _ = _run_git(ws, ["rev-parse", "--verify", "master"])
        if c_master == 0:
            base = "master"
        else:
            return True, f"已在分支 `{branch_name}` 提交完成（未检测到独立主分支）"

    if branch_name == base:
        return True, f"已在 `{base}` 提交改动"
    c_co, _, err = _run_git(ws, ["checkout", base])
    if c_co != 0:
        return False, f"切回 `{base}` 失败: {err}"
    c_mg, _, err_mg = _run_git(ws, ["merge", "--no-ff", branch_name, "-m", f"merge: task #{task_id} ({branch_name})"])
    if c_mg != 0:
        return False, f"合并冲突，请在编辑器处理: {err_mg}"
    return True, f"已将 `{branch_name}` 成功合并至 `{base}`"
