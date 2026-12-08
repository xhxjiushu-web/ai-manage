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


def rollback_task_branch(workspace_path: str, branch_name: str, worktree_path: str = "") -> tuple[bool, str]:
    ws = Path(workspace_path)
    if not ws.is_dir():
        return False, "工作区目录不存在"
    if worktree_path and Path(worktree_path).is_dir():
        _run_git(ws, ["worktree", "remove", "--force", worktree_path], timeout=20)
        _run_git(ws, ["worktree", "prune"])
        if branch_name and branch_name not in ("main", "master"):
            _run_git(ws, ["branch", "-D", branch_name])
        return True, f"已移除隔离 Worktree 并清理分支 `{branch_name}`（主分支毫发无损）"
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


def merge_task_branch(workspace_path: str, branch_name: str, task_id: int, worktree_path: str = "") -> tuple[bool, str]:
    ws = Path(workspace_path)
    if not ws.is_dir():
        return False, "工作区目录不存在"
    commit_dir = Path(worktree_path) if (worktree_path and Path(worktree_path).is_dir()) else ws
    _run_git(commit_dir, ["add", "-A"])
    _run_git(commit_dir, ["commit", "-m", f"feat(ai-manage): complete task #{task_id}"])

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
    if worktree_path and Path(worktree_path).is_dir():
        _run_git(ws, ["worktree", "remove", "--force", worktree_path], timeout=20)
        _run_git(ws, ["worktree", "prune"])
        _run_git(ws, ["branch", "-d", branch_name])
        return True, f"已将隔离 Worktree 分支 `{branch_name}` 合并至 `{base}` 并自动清理目录"
    return True, f"已将 `{branch_name}` 成功合并至 `{base}`"


def list_worktrees(workspace_path: str) -> list[dict[str, str]]:
    ws = Path(workspace_path)
    if not ws.is_dir():
        return []
    c, out, _ = _run_git(ws, ["worktree", "list", "--porcelain"])
    if c != 0 or not out:
        return []
    items: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for line in out.splitlines():
        if not line.strip():
            if cur:
                items.append(cur)
                cur = {}
            continue
        if line.startswith("worktree "):
            cur["path"] = line[9:].strip()
        elif line.startswith("HEAD "):
            cur["head"] = line[5:].strip()[:10]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].strip().replace("refs/heads/", "")
        elif line.strip() == "detached":
            cur["branch"] = "(detached)"
    if cur:
        items.append(cur)
    return items


def create_task_worktree(workspace_path: str, task_id: int, agent: str = "shared") -> tuple[bool, str, str]:
    ws = Path(workspace_path)
    ok, msg = ensure_git_repo(workspace_path)
    if not ok:
        return False, "", msg
    safe_ag = re.sub(r"[^a-zA-Z0-9_-]+", "", (agent or "shared").lower()) or "shared"
    wt_root = ws / ".ai-worktrees"
    wt_root.mkdir(parents=True, exist_ok=True)
    # Keep .ai-worktrees locally ignored without dirtying .gitignore
    exclude_file = ws / ".git" / "info" / "exclude"
    if exclude_file.parent.is_dir():
        existing = exclude_file.read_text(encoding="utf-8", errors="replace") if exclude_file.is_file() else ""
        if ".ai-worktrees/" not in existing:
            exclude_file.write_text(existing.rstrip() + "\n.ai-worktrees/\n", encoding="utf-8")

    wt_dir = wt_root / f"t{task_id}-{safe_ag}"
    branch_name = f"ai-wt/t{task_id}-{safe_ag}"
    if wt_dir.is_dir():
        return True, str(wt_dir), f"复用已有隔离 Worktree：`{wt_dir}` ({branch_name})"

    c_chk, _, _ = _run_git(ws, ["rev-parse", "--verify", branch_name])
    if c_chk == 0:
        c, _, err = _run_git(ws, ["worktree", "add", str(wt_dir), branch_name], timeout=25)
    else:
        c, _, err = _run_git(ws, ["worktree", "add", "-b", branch_name, str(wt_dir)], timeout=25)
    if c != 0:
        return False, "", f"创建 Worktree 失败: {err}"
    return True, str(wt_dir), f"已为 `{safe_ag}` 创建隔离 Worktree：`{wt_dir}` (分支 `{branch_name}`)"


def remove_worktree(workspace_path: str, wt_path: str) -> tuple[bool, str]:
    ws = Path(workspace_path)
    if not ws.is_dir() or not wt_path:
        return False, "工作区或 Worktree 路径无效"
    c, _, err = _run_git(ws, ["worktree", "remove", "--force", wt_path], timeout=20)
    _run_git(ws, ["worktree", "prune"])
    if c != 0:
        return False, f"移除 Worktree 失败: {err}"
    return True, f"已移除并清理 Worktree：`{wt_path}`"


def get_detailed_diff(workspace_path: str, max_patch_chars: int = 180000) -> dict:
    if not (workspace_path or "").strip():
        return {"ok": False, "message": "当前任务未绑定工作区目录", "branch": "", "files": [], "worktrees": []}
    ws = Path(workspace_path)
    if not ws.is_dir():
        return {"ok": False, "message": f"目录不存在：{workspace_path}", "branch": "", "files": [], "worktrees": []}
    c_repo, _, _ = _run_git(ws, ["rev-parse", "--is-inside-work-tree"])
    if c_repo != 0:
        return {"ok": False, "message": "当前工作区尚未初始化为 Git 仓库", "branch": "", "files": [], "worktrees": []}

    branch = get_current_branch(workspace_path)
    _, status_out, _ = _run_git(ws, ["status", "--porcelain"])
    _, numstat_out, _ = _run_git(ws, ["diff", "--numstat", "HEAD"])
    if not numstat_out:
        _, numstat_out, _ = _run_git(ws, ["diff", "--numstat"])

    stats_map: dict[str, tuple[int, int]] = {}
    for line in numstat_out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3:
            add_s, del_s, fp = parts[0], parts[1], parts[2]
            stats_map[fp] = (int(add_s) if add_s.isdigit() else 0, int(del_s) if del_s.isdigit() else 0)

    files: list[dict] = []
    total_chars = 0
    for raw in status_out.splitlines():
        if len(raw) < 4:
            continue
        code = raw[:2].strip() or "M"
        fp = raw[3:].strip().strip('"')
        if " -> " in fp:
            fp = fp.split(" -> ", 1)[1].strip()
        added, deleted = stats_map.get(fp, (0, 0))
        patch = ""
        if total_chars < max_patch_chars:
            if code == "??":
                fpath = ws / fp
                if fpath.is_file() and fpath.stat().st_size < 65536:
                    try:
                        txt = fpath.read_text(encoding="utf-8", errors="replace")
                        lines = txt.splitlines()[:200]
                        added = len(lines)
                        patch = "\n".join(f"+{l}" for l in lines)
                    except Exception:
                        patch = "(二进制或无法读取的新增文件)"
                else:
                    patch = "(新增目录或大文件)"
            else:
                _, p_out, _ = _run_git(ws, ["diff", "HEAD", "--", fp], timeout=15)
                if not p_out:
                    _, p_out, _ = _run_git(ws, ["diff", "--", fp], timeout=15)
                patch = p_out[:45000]
            total_chars += len(patch)
        files.append({
            "path": fp,
            "status": code,
            "added": added,
            "deleted": deleted,
            "patch": patch,
        })

    return {
        "ok": True,
        "branch": branch,
        "files": files,
        "worktrees": list_worktrees(workspace_path),
    }
