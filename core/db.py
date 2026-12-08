#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Core SQLite WAL state engine for D:\\ai-manage (v2.0).
Features:
- Strictly uses D:\\ai-manage\\{claude,gemini,gpt,result}\\
- 3-AI self-negotiation voting + Round-2 mutual critique
- Customizable flexible multi-stage pipelines (or default 3-stage pipeline)
- Mandatory Human Approval Gate (AWAITING_APPROVAL)
- Quota Exhaustion pause + user-decided reassignment
- Proxy Fail-Closed PAUSED_NETWORK freeze
- Conflict-preventing File Locks with TTL
- Task archive / delete / search + Smart local setup recommendation + Analytics
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from core import git_ops

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "orchestrator.db"
RESULT_DIR = ROOT_DIR / "result"

AGENTS = ("gemini", "claude", "gpt")
AGENT_LABELS = {
    "gemini": "Gemini (Antigravity)",
    "claude": "Claude (VS Code)",
    "gpt": "GPT / Codex (VS Code)",
}
AGENT_DIRS = {
    "gemini": ROOT_DIR / "gemini",
    "claude": ROOT_DIR / "claude",
    "gpt": ROOT_DIR / "gpt",
}
ROLES = ("commander", "implementer", "reviewer")
DEFAULT_ROLE_PRIORITY = {
    "commander": ("gemini", "claude", "gpt"),
    "implementer": ("claude", "gpt", "gemini"),
    "reviewer": ("gpt", "claude", "gemini"),
}

STAGE_TEMPLATES: dict[str, list[dict[str, str]]] = {
    "standard": [
        {"name": "PLANNING", "label": "架构规划", "role": "commander"},
        {"name": "IMPLEMENTING", "label": "核心编码", "role": "implementer"},
        {"name": "REVIEWING", "label": "审查验收", "role": "reviewer"},
    ],
    "qa": [
        {"name": "PLANNING", "label": "多方调研汇总", "role": "commander"},
        {"name": "REVIEWING", "label": "交叉核验结论", "role": "reviewer"},
    ],
    "refactor": [
        {"name": "PLANNING", "label": "现状审计与重构方案", "role": "commander"},
        {"name": "IMPLEMENTING", "label": "分模块代码重构", "role": "implementer"},
        {"name": "TESTING", "label": "回归与边界测试", "role": "reviewer"},
        {"name": "REVIEWING", "label": "终审与文档归档", "role": "commander"},
    ],
    "bugfix": [
        {"name": "DIAGNOSIS", "label": "根因定位", "role": "commander"},
        {"name": "IMPLEMENTING", "label": "修复实现", "role": "implementer"},
        {"name": "REVIEWING", "label": "回归验证", "role": "reviewer"},
    ],
}


def now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_agent(agent: str) -> str:
    a = (agent or "").strip().lower()
    if a in ("gemini", "antigravity", "agy"):
        return "gemini"
    if "claude" in a:
        return "claude"
    if a in ("gpt", "codex", "openai") or "codex" in a or "gpt" in a:
        return "gpt"
    if a in ("user", "system"):
        return a
    raise ValueError(f"Unsupported agent '{agent}'. Use: gemini, claude, or gpt (codex).")


def normalize_path(file_path: str) -> str:
    raw = (file_path or "").strip()
    if ":\\" in raw or ":/" in raw:
        return str(Path(raw).resolve())
    return raw.replace("\\", "/")


def safe_slug(text: str, max_len: int = 24) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t\s]+', "_", text).strip("._")
    return (cleaned[:max_len] or "task").strip("._")


def get_agent_task_dir(agent: str, task_id: int) -> Path:
    ag = normalize_agent(agent)
    base = AGENT_DIRS.get(ag, ROOT_DIR / ag)
    tdir = base / f"task_{task_id}"
    tdir.mkdir(parents=True, exist_ok=True)
    return tdir


@contextlib.contextmanager
def get_conn(db_path: Path = DB_PATH):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _default_stages(commander: str = "", implementer: str = "", reviewer: str = "", template: str = "standard") -> list[dict[str, Any]]:
    tpl = STAGE_TEMPLATES.get(template, STAGE_TEMPLATES["standard"])
    role_map = {"commander": commander, "implementer": implementer, "reviewer": reviewer}
    out = []
    for item in tpl:
        out.append(
            {
                "name": item["name"],
                "label": item["label"],
                "role": item["role"],
                "assignee": role_map.get(item["role"], ""),
                "status": "pending",
            }
        )
    return out


def parse_custom_stages(raw_stages: list[dict[str, Any]] | str | None, template: str = "standard") -> list[dict[str, Any]]:
    if isinstance(raw_stages, list) and raw_stages:
        cleaned = []
        for idx, st in enumerate(raw_stages):
            if isinstance(st, str) and st.strip():
                label = st.strip()
                cleaned.append({"name": f"STAGE_{idx+1}", "label": label, "role": "implementer", "assignee": "", "status": "pending"})
            elif isinstance(st, dict) and (st.get("label") or st.get("name")):
                name = (st.get("name") or f"STAGE_{idx+1}").strip().upper()
                label = (st.get("label") or name).strip()
                role = st.get("role", "implementer")
                if role not in ROLES:
                    role = "implementer"
                assignee = st.get("assignee", "")
                if assignee:
                    try:
                        assignee = normalize_agent(assignee)
                    except ValueError:
                        assignee = ""
                cleaned.append({"name": name, "label": label, "role": role, "assignee": assignee, "status": st.get("status", "pending")})
        if cleaned:
            return cleaned
    if isinstance(raw_stages, str) and raw_stages.strip():
        parts = [p.strip() for p in re.split(r"[,，\->→\n]+", raw_stages) if p.strip()]
        if parts:
            role_cycle = ("commander", "implementer", "reviewer")
            return [
                {
                    "name": ("PLANNING" if i == 0 else ("REVIEWING" if i == len(parts) - 1 else f"STAGE_{i+1}")),
                    "label": p,
                    "role": role_cycle[min(i, 2)],
                    "assignee": "",
                    "status": "pending",
                }
                for i, p in enumerate(parts)
            ]
    return _default_stages(template=template)


def recommend_task_setup(title: str, description: str) -> dict[str, Any]:
    """Zero-token local heuristic recommender for mode, model_tier, and stage template."""
    text = f"{title} {description}".lower()
    if any(k in text for k in ("重构", "架构", "系统", "平台", "全栈", "从零", "安全审计", "迁移")):
        return {
            "mode": "council",
            "model_tier": "deep",
            "stage_template": "refactor",
            "reason": "检测到大型重构/架构级需求：推荐三方协商 + 深度攻坚档 + 四阶段重构流水线。",
        }
    if any(k in text for k in ("bug", "报错", "修复", "闪退", "异常", "排查", "fix")):
        return {
            "mode": "council",
            "model_tier": "standard",
            "stage_template": "bugfix",
            "reason": "检测到排错修复类需求：推荐主力工程档 + 根因定位/修复/回归三阶段。",
        }
    if any(k in text for k in ("询问", "对比", "调研", "推荐", "区别", "解释", "怎么选", "方案评估")):
        return {
            "mode": "council",
            "model_tier": "fast",
            "stage_template": "qa",
            "reason": "检测到咨询/调研对比需求：推荐轻量省流档 + 两阶段调研核验（无需绑定代码库）。",
        }
    return {
        "mode": "council",
        "model_tier": "standard",
        "stage_template": "standard",
        "reason": "常规开发任务：推荐三方协商 + 主力工程档 + 标准规划/编码/审查三阶段。",
    }


def init_db(db_path: Path = DB_PATH) -> None:
    for d in (*AGENT_DIRS.values(), RESULT_DIR, DATA_DIR):
        d.mkdir(parents=True, exist_ok=True)
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                workspace_path TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'council',
                model_tier TEXT NOT NULL DEFAULT 'standard',
                use_git_branch INTEGER NOT NULL DEFAULT 1,
                git_branch TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'NEGOTIATING',
                previous_status TEXT DEFAULT '',
                commander TEXT DEFAULT '',
                implementer TEXT DEFAULT '',
                reviewer TEXT DEFAULT '',
                current_assignee TEXT DEFAULT '',
                quota_alert_agent TEXT DEFAULT '',
                quota_alert_reason TEXT DEFAULT '',
                result_path TEXT DEFAULT '',
                last_heartbeat_at TEXT DEFAULT '',
                stages_json TEXT DEFAULT '[]',
                current_stage_idx INTEGER NOT NULL DEFAULT 0,
                critique_round INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                agent TEXT NOT NULL,
                preferred_role TEXT NOT NULL,
                confidence INTEGER NOT NULL DEFAULT 80,
                vote_commander TEXT DEFAULT '',
                vote_implementer TEXT DEFAULT '',
                vote_reviewer TEXT DEFAULT '',
                plan_summary TEXT NOT NULL,
                risks TEXT DEFAULT '',
                artifact_path TEXT DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(task_id, agent)
            );

            CREATE TABLE IF NOT EXISTS handoffs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                from_agent TEXT NOT NULL,
                to_agent TEXT DEFAULT '',
                stage TEXT NOT NULL,
                summary TEXT NOT NULL,
                artifacts_json TEXT DEFAULT '[]',
                verified_artifacts_json TEXT DEFAULT '[]',
                git_diff_stat TEXT DEFAULT '',
                approved INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS file_locks (
                file_path TEXT PRIMARY KEY,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                agent TEXT NOT NULL,
                reason TEXT DEFAULT '',
                locked_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                sender TEXT NOT NULL,
                msg_type TEXT NOT NULL DEFAULT 'chat',
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        # Non-destructive migrations for v1 -> v2 databases
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        migrations = [
            ("model_tier", "ALTER TABLE tasks ADD COLUMN model_tier TEXT NOT NULL DEFAULT 'standard'"),
            ("stages_json", "ALTER TABLE tasks ADD COLUMN stages_json TEXT DEFAULT '[]'"),
            ("current_stage_idx", "ALTER TABLE tasks ADD COLUMN current_stage_idx INTEGER NOT NULL DEFAULT 0"),
            ("critique_round", "ALTER TABLE tasks ADD COLUMN critique_round INTEGER NOT NULL DEFAULT 0"),
            ("archived", "ALTER TABLE tasks ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"),
            ("worktree_path", "ALTER TABLE tasks ADD COLUMN worktree_path TEXT NOT NULL DEFAULT ''"),
            ("sessions_json", "ALTER TABLE tasks ADD COLUMN sessions_json TEXT NOT NULL DEFAULT '{}'"),
            ("test_cmd", "ALTER TABLE tasks ADD COLUMN test_cmd TEXT NOT NULL DEFAULT ''"),
        ]
        for col_name, sql in migrations:
            if col_name not in cols:
                conn.execute(sql)


def purge_expired_locks(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM file_locks WHERE expires_at < ?", (now_str(),))


def add_message(conn: sqlite3.Connection, task_id: int, sender: str, content: str, msg_type: str = "chat") -> None:
    conn.execute(
        "INSERT INTO messages (task_id, sender, msg_type, content, created_at) VALUES (?, ?, ?, ?, ?)",
        (task_id, sender, msg_type, content.strip(), now_str()),
    )


def _sync_stage_assignees(stages: list[dict[str, Any]], cmd: str, imp: str, rev: str) -> list[dict[str, Any]]:
    role_map = {"commander": cmd, "implementer": imp, "reviewer": rev}
    for st in stages:
        if not st.get("assignee") or st.get("role") in role_map:
            if role_map.get(st.get("role", "")):
                st["assignee"] = role_map[st["role"]]
    return stages


def create_task(
    title: str,
    description: str,
    workspace_path: str = "",
    mode: str = "council",
    model_tier: str = "standard",
    use_git_branch: bool = True,
    single_agent: str = "",
    stage_template: str = "standard",
    custom_stages: list[dict[str, Any]] | str | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    ts = now_str()
    ws = (workspace_path or "").strip()
    m = "single" if mode == "single" else "council"
    tier = model_tier if model_tier in ("fast", "standard", "deep") else "standard"
    stages = parse_custom_stages(custom_stages, template=stage_template)

    status = "NEGOTIATING"
    commander = implementer = reviewer = assignee = ""
    if m == "single":
        ag = normalize_agent(single_agent or "gemini")
        commander = implementer = ag
        reviewer = "gpt" if ag != "gpt" else "claude"
        assignee = ag
        status = "AWAITING_APPROVAL"
        stages = _sync_stage_assignees(stages, commander, implementer, reviewer)

    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO tasks
                (title, description, workspace_path, mode, model_tier, use_git_branch, status,
                 commander, implementer, reviewer, current_assignee, last_heartbeat_at,
                 stages_json, current_stage_idx, critique_round, archived, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?)
            """,
            (
                title.strip(),
                description.strip(),
                ws,
                m,
                tier,
                1 if use_git_branch else 0,
                status,
                commander,
                implementer,
                reviewer,
                assignee,
                ts,
                json.dumps(stages, ensure_ascii=False),
                ts,
                ts,
            ),
        )
        task_id = int(cur.lastrowid)
        stage_labels = " ➔ ".join(s["label"] for s in stages)
        add_message(
            conn,
            task_id,
            "user",
            f"发布新任务：**{title.strip()}**\n\n{description.strip()}\n\n📋 阶段规划：{stage_labels}",
            "task_created",
        )

    for ag in AGENTS:
        tdir = get_agent_task_dir(ag, task_id)
        (tdir / "TASK_BRIEF.md").write_text(
            f"# Task #{task_id}: {title.strip()}\n\n"
            f"- 目标工作区: `{ws or '未绑定'}`\n"
            f"- 推荐档位: `{tier}`\n"
            f"- 专属目录: `{tdir}`\n\n"
            f"## 需求描述\n\n{description.strip()}\n",
            encoding="utf-8",
        )
    return get_task_detail(task_id, db_path=db_path)


def list_tasks(
    status: str | None = None,
    include_archived: bool = False,
    query: str = "",
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        purge_expired_locks(conn)
        clauses, params = [], []
        if not include_archived:
            clauses.append("archived = 0")
        if status and status.upper() == "ARCHIVED":
            clauses = ["archived = 1"]
        elif status:
            clauses.append("status = ?")
            params.append(status.upper())
        if query and query.strip():
            clauses.append("(title LIKE ? OR description LIKE ?)")
            like = f"%{query.strip()}%"
            params.extend([like, like])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(f"SELECT * FROM tasks {where} ORDER BY archived ASC, updated_at DESC, id DESC", params).fetchall()
        out = []
        for r in rows:
            t = dict(r)
            t["proposal_count"] = conn.execute("SELECT COUNT(*) FROM proposals WHERE task_id = ?", (t["id"],)).fetchone()[0]
            t["lock_count"] = conn.execute("SELECT COUNT(*) FROM file_locks WHERE task_id = ?", (t["id"],)).fetchone()[0]
            try:
                t["stages"] = json.loads(t.pop("stages_json", "[]") or "[]") or _default_stages(t["commander"], t["implementer"], t["reviewer"])
            except Exception:
                t["stages"] = _default_stages(t["commander"], t["implementer"], t["reviewer"])
            out.append(t)
        return out


def get_task_detail(task_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        purge_expired_locks(conn)
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise ValueError(f"Task #{task_id} not found.")
        t = dict(row)
        try:
            t["stages"] = json.loads(t.pop("stages_json", "[]") or "[]") or _default_stages(t["commander"], t["implementer"], t["reviewer"])
        except Exception:
            t["stages"] = _default_stages(t["commander"], t["implementer"], t["reviewer"])
        t["proposals"] = [
            dict(r)
            for r in conn.execute("SELECT * FROM proposals WHERE task_id = ? ORDER BY updated_at ASC", (task_id,)).fetchall()
        ]
        handoffs = []
        for r in conn.execute("SELECT * FROM handoffs WHERE task_id = ? ORDER BY id ASC", (task_id,)).fetchall():
            h = dict(r)
            h["artifacts"] = json.loads(h.pop("artifacts_json", "[]") or "[]")
            h["verified_artifacts"] = json.loads(h.pop("verified_artifacts_json", "[]") or "[]")
            handoffs.append(h)
        t["handoffs"] = handoffs
        t["locks"] = [
            dict(r)
            for r in conn.execute("SELECT * FROM file_locks WHERE task_id = ? ORDER BY locked_at ASC", (task_id,)).fetchall()
        ]
        t["messages"] = [
            dict(r)
            for r in conn.execute("SELECT * FROM messages WHERE task_id = ? ORDER BY id ASC", (task_id,)).fetchall()
        ]
        t["agent_dirs"] = {ag: str(get_agent_task_dir(ag, task_id)) for ag in AGENTS}
        return t


def archive_task(task_id: int, archived: bool = True, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        conn.execute("UPDATE tasks SET archived = ?, updated_at = ? WHERE id = ?", (1 if archived else 0, now_str(), task_id))
    return get_task_detail(task_id, db_path=db_path)


def delete_task(task_id: int, clean_dirs: bool = False, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        if cur.rowcount == 0:
            raise ValueError(f"Task #{task_id} not found.")
    if clean_dirs:
        for base in AGENT_DIRS.values():
            target = base / f"task_{task_id}"
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
    return {"ok": True, "deleted_task_id": task_id}


def update_stage_plan(task_id: int, stages: list[dict[str, Any]] | str, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    detail = get_task_detail(task_id, db_path=db_path)
    parsed = parse_custom_stages(stages)
    parsed = _sync_stage_assignees(parsed, detail["commander"], detail["implementer"], detail["reviewer"])
    ts = now_str()
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET stages_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(parsed, ensure_ascii=False), ts, task_id),
        )
        add_message(conn, task_id, "system", "📋 阶段流水线已更新：" + " ➔ ".join(f"{s['label']}({s['assignee'] or s['role']})" for s in parsed), "stage_plan")
    return get_task_detail(task_id, db_path=db_path)


def start_critique_round(task_id: int, focus_note: str = "", db_path: Path = DB_PATH) -> dict[str, Any]:
    """Starts a Round-2 mutual critique so all 3 AIs review & challenge each other's proposals."""
    init_db(db_path)
    detail = get_task_detail(task_id, db_path=db_path)
    next_round = int(detail.get("critique_round", 0)) + 1
    ts = now_str()
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET status = 'NEGOTIATING', critique_round = ?, updated_at = ? WHERE id = ?",
            (next_round, ts, task_id),
        )
        note_str = f"\n重点关注：{focus_note.strip()}" if focus_note.strip() else ""
        add_message(
            conn,
            task_id,
            "user",
            f"⚔️ **发起第 {next_round} 轮三方互评挑刺**：请三家 AI 互相审阅另外两家的方案，指出隐藏漏洞/边界条件，并更新各自方案与角色投票。{note_str}",
            "critique",
        )
    return get_task_detail(task_id, db_path=db_path)


def submit_proposal(
    task_id: int,
    agent: str,
    preferred_role: str,
    plan_summary: str,
    confidence: int = 80,
    vote_commander: str = "",
    vote_implementer: str = "",
    vote_reviewer: str = "",
    risks: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    ag = normalize_agent(agent)
    role = preferred_role.strip().lower()
    if role not in ROLES:
        raise ValueError(f"preferred_role must be one of {ROLES}")
    conf = max(1, min(100, int(confidence)))
    vc = normalize_agent(vote_commander) if vote_commander else (ag if role == "commander" else "")
    vi = normalize_agent(vote_implementer) if vote_implementer else (ag if role == "implementer" else "")
    vr = normalize_agent(vote_reviewer) if vote_reviewer else (ag if role == "reviewer" else "")
    ts = now_str()

    ag_dir = get_agent_task_dir(ag, task_id)
    prop_file = ag_dir / "proposal.md"
    prop_file.write_text(
        f"# {AGENT_LABELS.get(ag, ag)} 方案与角色提案 (Task #{task_id})\n\n"
        f"- **自荐角色**: `{role}` (信心 {conf}/100)\n"
        f"- **角色投票**: 指挥=`{vc or '-'}` | 实施=`{vi or '-'}` | 审查=`{vr or '-'}`\n"
        f"- **更新时间**: {ts}\n\n"
        f"## 方案思路\n\n{plan_summary.strip()}\n\n"
        f"## 风险提示\n\n{risks.strip() or '无'}\n",
        encoding="utf-8",
    )

    with get_conn(db_path) as conn:
        row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise ValueError(f"Task #{task_id} not found.")
        conn.execute(
            """
            INSERT INTO proposals
                (task_id, agent, preferred_role, confidence, vote_commander, vote_implementer, vote_reviewer,
                 plan_summary, risks, artifact_path, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id, agent) DO UPDATE SET
                preferred_role = excluded.preferred_role,
                confidence = excluded.confidence,
                vote_commander = excluded.vote_commander,
                vote_implementer = excluded.vote_implementer,
                vote_reviewer = excluded.vote_reviewer,
                plan_summary = excluded.plan_summary,
                risks = excluded.risks,
                artifact_path = excluded.artifact_path,
                updated_at = excluded.updated_at
            """,
            (task_id, ag, role, conf, vc, vi, vr, plan_summary.strip(), risks.strip(), str(prop_file), ts),
        )
        add_message(
            conn,
            task_id,
            ag,
            f"【提交方案与投票】自荐 `{role}`（信心 {conf}）｜投票：指挥={vc or '-'} / 实施={vi or '-'} / 审查={vr or '-'}\n\n{plan_summary.strip()}"
            + (f"\n\n⚠️ 风险：{risks.strip()}" if risks.strip() else ""),
            "proposal",
        )
        conn.execute("UPDATE tasks SET last_heartbeat_at = ?, updated_at = ? WHERE id = ?", (ts, ts, task_id))
        p_count = conn.execute("SELECT COUNT(*) FROM proposals WHERE task_id = ?", (task_id,)).fetchone()[0]
        cur_status = row["status"]

    if cur_status == "NEGOTIATING" and p_count >= 3:
        return finalize_roles(task_id, db_path=db_path)
    return get_task_detail(task_id, db_path=db_path)


def finalize_roles(
    task_id: int,
    commander: str = "",
    implementer: str = "",
    reviewer: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    detail = get_task_detail(task_id, db_path=db_path)
    proposals = detail["proposals"]

    def pick_role(role: str, taken: set[str]) -> str:
        scores = {a: 0.0 for a in AGENTS}
        col = f"vote_{role}"
        for p in proposals:
            v = p.get(col) or ""
            if v in scores:
                scores[v] += 2.0
            if p.get("preferred_role") == role and p["agent"] in scores:
                scores[p["agent"]] += 1.0 + (p.get("confidence", 50) / 100.0)
        prio = DEFAULT_ROLE_PRIORITY[role]
        cands = [a for a in AGENTS if a not in taken] or list(AGENTS)
        cands.sort(key=lambda a: (-scores[a], prio.index(a)))
        return cands[0]

    taken: set[str] = set()
    f_cmd = normalize_agent(commander) if commander else pick_role("commander", taken)
    taken.add(f_cmd)
    f_imp = normalize_agent(implementer) if implementer else pick_role("implementer", taken)
    taken.add(f_imp)
    f_rev = normalize_agent(reviewer) if reviewer else pick_role("reviewer", taken)

    stages = _sync_stage_assignees(detail["stages"], f_cmd, f_imp, f_rev)
    ts = now_str()
    next_status = "AWAITING_APPROVAL" if detail["status"] in ("NEGOTIATING", "AWAITING_APPROVAL") else detail["status"]
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE tasks
            SET commander = ?, implementer = ?, reviewer = ?, status = ?,
                current_assignee = 'user', stages_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (f_cmd, f_imp, f_rev, next_status, json.dumps(stages, ensure_ascii=False), ts, task_id),
        )
        add_message(
            conn,
            task_id,
            "system",
            f"🚦 三方角色协商完成：👑指挥=`{f_cmd}` ｜ 🛠️实施=`{f_imp}` ｜ 🔍审查=`{f_rev}`。\n"
            f"系统已自动暂停，**等待你在面板确认分工并点击「批准开始」后才会动代码**。",
            "approval_gate",
        )
    return get_task_detail(task_id, db_path=db_path)


def bind_task_worktree(task_id: int, agent: str = "task", db_path: Path = DB_PATH) -> tuple[bool, str, str]:
    init_db(db_path)
    detail = get_task_detail(task_id, db_path=db_path)
    ws = (detail.get("workspace_path") or "").strip()
    if not ws:
        return False, "", "当前任务未绑定工作区目录"
    ok, wt_dir, msg = git_ops.create_task_worktree(ws, task_id, agent=agent)
    if not ok:
        return False, "", msg
    br = git_ops.get_current_branch(wt_dir) or f"ai-wt/t{task_id}-{agent}"
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET worktree_path = ?, git_branch = ?, updated_at = ? WHERE id = ?",
            (wt_dir, br, now_str(), task_id),
        )
        add_message(conn, task_id, "system", f"🌳 **任务 Worktree 已绑定**：{msg}（后续三家 AI 将自动在该目录协同工作）", "status_change")
    return True, wt_dir, msg


def get_agent_sessions(task_id: int, db_path: Path = DB_PATH) -> dict[str, str]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT sessions_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row or not row["sessions_json"]:
            return {}
        try:
            data = json.loads(row["sessions_json"])
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def save_agent_session(task_id: int, agent: str, session_id: str, db_path: Path = DB_PATH) -> None:
    if not session_id:
        return
    init_db(db_path)
    ag = normalize_agent(agent)
    sessions = get_agent_sessions(task_id, db_path=db_path)
    if sessions.get(ag) == session_id:
        return
    sessions[ag] = session_id
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET sessions_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(sessions, ensure_ascii=False), now_str(), task_id),
        )


def clear_agent_sessions(task_id: int, agent: str = "", db_path: Path = DB_PATH) -> dict[str, str]:
    init_db(db_path)
    sessions = get_agent_sessions(task_id, db_path=db_path)
    if agent:
        sessions.pop(normalize_agent(agent), None)
    else:
        sessions = {}
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET sessions_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(sessions, ensure_ascii=False), now_str(), task_id),
        )
    return sessions


def set_task_test_cmd(task_id: int, test_cmd: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET test_cmd = ?, updated_at = ? WHERE id = ?",
            ((test_cmd or "").strip(), now_str(), task_id),
        )
    return get_task_detail(task_id, db_path=db_path)


def set_task_status(
    task_id: int,
    status: str,
    note: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    allowed = ("NEGOTIATING", "AWAITING_APPROVAL", "PLANNING", "IMPLEMENTING", "REVIEWING", "DONE")
    st = (status or "").strip().upper()
    if st not in allowed:
        raise ValueError(f"不支持的任务状态: {status}")
    detail = get_task_detail(task_id, db_path=db_path)
    stages = list(detail.get("stages") or [])
    stage_idx = detail.get("current_stage_idx", 0)
    for idx, s in enumerate(stages):
        if s.get("name") == st:
            stage_idx = idx
            s["status"] = "active"
        elif st == "DONE":
            s["status"] = "done"
        elif s.get("status") == "active" and s.get("name") != st:
            s["status"] = "pending" if st == "IMPLEMENTING" else "done"
    assignee = detail.get("current_assignee") or ""
    if st == "IMPLEMENTING":
        assignee = detail.get("implementer") or "gpt"
    elif st == "REVIEWING":
        assignee = detail.get("reviewer") or "gemini"
    elif st == "PLANNING":
        assignee = detail.get("commander") or "claude"
    elif st in ("AWAITING_APPROVAL", "DONE"):
        assignee = "user"
    ts = now_str()
    perm_hint = "✏️ 已解锁工作区可写权限" if st == "IMPLEMENTING" else "🔒 当前为只读安全模式"
    extra = f"（{note}）" if note else ""
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE tasks
            SET status = ?, current_assignee = ?, current_stage_idx = ?, stages_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (st, assignee, stage_idx, json.dumps(stages, ensure_ascii=False), ts, task_id),
        )
        add_message(
            conn,
            task_id,
            "system",
            f"🔄 **用户手动切换阶段**：`{detail['status']}` ➔ `{st}`（{perm_hint}）{extra}",
            "status_change",
        )
    return get_task_detail(task_id, db_path=db_path)


def approve_task(
    task_id: int,
    commander: str = "",
    implementer: str = "",
    reviewer: str = "",
    note: str = "",
    start_stage: str = "IMPLEMENTING",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    detail = get_task_detail(task_id, db_path=db_path)
    f_cmd = normalize_agent(commander) if commander else (detail["commander"] or "gemini")
    f_imp = normalize_agent(implementer) if implementer else (detail["implementer"] or "claude")
    f_rev = normalize_agent(reviewer) if reviewer else (detail["reviewer"] or "gpt")

    git_branch = detail["git_branch"] or ""
    worktree_path = detail.get("worktree_path") or ""
    git_note = ""
    if detail["use_git_branch"] and detail["workspace_path"] and not worktree_path:
        ok_wt, wt_dir, wt_msg = git_ops.create_task_worktree(detail["workspace_path"], task_id, agent="task")
        if ok_wt:
            worktree_path = wt_dir
            git_branch = f"ai-wt/t{task_id}-task"
            git_note = f"\n🌳 {wt_msg}（所有 AI 将自动在该隔离 Worktree 中接力，不污染主分支）"
        else:
            ok, br, msg = git_ops.create_task_branch(detail["workspace_path"], task_id, detail["title"])
            if ok:
                git_branch = br
                git_note = f"\n🌿 {msg}"
            else:
                git_note = f"\n⚠️ Git 分支提示：{msg}"

    stages = _sync_stage_assignees(detail["stages"], f_cmd, f_imp, f_rev)
    stage = "PLANNING" if start_stage.upper() == "PLANNING" else "IMPLEMENTING"
    stage_idx = 0
    for idx, s in enumerate(stages):
        if s["name"] == stage:
            stage_idx = idx
            s["status"] = "active"
            break
    else:
        if stages:
            stages[0]["status"] = "active"
            stage = stages[0]["name"]

    assignee = stages[stage_idx]["assignee"] if stages else (f_cmd if stage == "PLANNING" else f_imp)
    ts = now_str()

    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE tasks
            SET commander = ?, implementer = ?, reviewer = ?, status = ?,
                current_assignee = ?, git_branch = ?, worktree_path = ?, stages_json = ?, current_stage_idx = ?,
                last_heartbeat_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (f_cmd, f_imp, f_rev, stage, assignee, git_branch, worktree_path, json.dumps(stages, ensure_ascii=False), stage_idx, ts, ts, task_id),
        )
        add_message(
            conn,
            task_id,
            "user",
            f"✅ 已批准启动（进入 `{stage}`，当前负责人：`{assignee}`）。"
            + (f"\n补充说明：{note.strip()}" if note.strip() else "")
            + git_note,
            "approved",
        )
    return get_task_detail(task_id, db_path=db_path)


def report_quota_exhausted(
    task_id: int,
    agent: str,
    reason: str = "额度耗尽或触发限流",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    ag = normalize_agent(agent)
    detail = get_task_detail(task_id, db_path=db_path)
    prev = detail["status"] if detail["status"] not in ("PAUSED_QUOTA", "PAUSED_NETWORK") else (detail["previous_status"] or "IMPLEMENTING")
    remaining = [a for a in AGENTS if a != ag]
    ts = now_str()

    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE tasks
            SET status = 'PAUSED_QUOTA', previous_status = ?, quota_alert_agent = ?,
                quota_alert_reason = ?, current_assignee = 'user', updated_at = ?
            WHERE id = ?
            """,
            (prev, ag, reason.strip(), ts, task_id),
        )
        conn.execute("DELETE FROM file_locks WHERE task_id = ? AND agent = ?", (task_id, ag))
        add_message(
            conn,
            task_id,
            "system",
            f"⚠️ **额度耗尽告警**：`{ag}` 报告额度耗尽/受限（{reason.strip()}）。\n"
            f"已自动暂停任务并释放其文件锁。请你在面板选择由 **`{remaining[0]}`** 还是 **`{remaining[1]}`** 接手。",
            "quota_alert",
        )
    return get_task_detail(task_id, db_path=db_path)


def reassign_after_quota(task_id: int, new_agent: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    new_ag = normalize_agent(new_agent)
    detail = get_task_detail(task_id, db_path=db_path)
    old_ag = detail["quota_alert_agent"]
    resume_status = detail["previous_status"] or "IMPLEMENTING"

    cmd = new_ag if detail["commander"] == old_ag else detail["commander"]
    imp = new_ag if detail["implementer"] == old_ag else detail["implementer"]
    rev = new_ag if detail["reviewer"] == old_ag else detail["reviewer"]
    stages = _sync_stage_assignees(detail["stages"], cmd, imp, rev)
    ts = now_str()

    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE tasks
            SET status = ?, previous_status = '', commander = ?, implementer = ?, reviewer = ?,
                current_assignee = ?, quota_alert_agent = '', quota_alert_reason = '',
                stages_json = ?, last_heartbeat_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (resume_status, cmd, imp, rev, new_ag, json.dumps(stages, ensure_ascii=False), ts, ts, task_id),
        )
        add_message(
            conn,
            task_id,
            "user",
            f"🔁 用户决定改派 **`{new_ag}`** 接替 `{old_ag}`，任务恢复至 `{resume_status}` 阶段（上下文已无缝保留）。",
            "reassigned",
        )
    return get_task_detail(task_id, db_path=db_path)


def freeze_all_on_network_loss(reason: str, db_path: Path = DB_PATH) -> int:
    init_db(db_path)
    ts = now_str()
    terminal_or_paused = ("DONE", "PAUSED_NETWORK", "PAUSED_QUOTA", "AWAITING_APPROVAL")
    with get_conn(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, status FROM tasks WHERE archived = 0 AND status NOT IN ({','.join('?' * len(terminal_or_paused))})",
            terminal_or_paused,
        ).fetchall()
        for r in rows:
            conn.execute(
                "UPDATE tasks SET status = 'PAUSED_NETWORK', previous_status = ?, updated_at = ? WHERE id = ?",
                (r["status"], ts, r["id"]),
            )
            add_message(conn, r["id"], "system", f"🔌 **代理/网络熔断**：{reason}。任务已安全冻结并退出后台。", "network_halt")
        conn.execute("DELETE FROM file_locks")
        return len(rows)


def resume_from_network_pause(task_id: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    detail = get_task_detail(task_id, db_path=db_path)
    if detail["status"] != "PAUSED_NETWORK":
        return detail
    resume_st = detail["previous_status"] or "AWAITING_APPROVAL"
    ts = now_str()
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE tasks SET status = ?, previous_status = '', last_heartbeat_at = ?, updated_at = ? WHERE id = ?",
            (resume_st, ts, ts, task_id),
        )
        add_message(conn, task_id, "user", f"🟢 代理已恢复，任务恢复至 `{resume_st}` 阶段。", "resumed")
    return get_task_detail(task_id, db_path=db_path)


def acquire_file_locks(
    task_id: int,
    agent: str,
    file_paths: list[str],
    reason: str = "",
    ttl_minutes: int = 45,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    ag = normalize_agent(agent)
    ts = now_str()
    expires = (dt.datetime.now() + dt.timedelta(minutes=max(5, min(240, int(ttl_minutes))))).strftime("%Y-%m-%d %H:%M:%S")
    normalized = [normalize_path(fp) for fp in file_paths if fp and fp.strip()]
    if not normalized:
        return {"ok": True, "acquired": [], "conflicts": []}

    with get_conn(db_path) as conn:
        purge_expired_locks(conn)
        conflicts = []
        for fp in normalized:
            existing = conn.execute("SELECT * FROM file_locks WHERE file_path = ?", (fp,)).fetchone()
            if existing and existing["agent"] != ag:
                conflicts.append(dict(existing))
        if conflicts:
            return {"ok": False, "acquired": [], "conflicts": conflicts, "message": "部分文件正被其他 AI 锁定，禁止并发修改以防写花代码。"}
        for fp in normalized:
            conn.execute(
                """
                INSERT INTO file_locks (file_path, task_id, agent, reason, locked_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    task_id = excluded.task_id, reason = excluded.reason,
                    locked_at = excluded.locked_at, expires_at = excluded.expires_at
                """,
                (fp, task_id, ag, reason.strip(), ts, expires),
            )
        conn.execute("UPDATE tasks SET last_heartbeat_at = ?, updated_at = ? WHERE id = ?", (ts, ts, task_id))
    return {"ok": True, "acquired": normalized, "conflicts": [], "expires_at": expires}


def release_file_locks(
    agent: str | None = None,
    task_id: int | None = None,
    file_paths: list[str] | None = None,
    force: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        purge_expired_locks(conn)
        if file_paths:
            removed = 0
            for fp in [normalize_path(x) for x in file_paths if x.strip()]:
                if force or not agent:
                    cur = conn.execute("DELETE FROM file_locks WHERE file_path = ?", (fp,))
                else:
                    cur = conn.execute("DELETE FROM file_locks WHERE file_path = ? AND agent = ?", (fp, normalize_agent(agent)))
                removed += cur.rowcount
            return {"ok": True, "released_count": removed}
        clauses, params = [], []
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        if agent and not force:
            clauses.append("agent = ?")
            params.append(normalize_agent(agent))
        if not clauses:
            return {"ok": False, "released_count": 0}
        cur = conn.execute(f"DELETE FROM file_locks WHERE {' AND '.join(clauses)}", params)
        return {"ok": True, "released_count": cur.rowcount}


def list_all_locks(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    init_db(db_path)
    with get_conn(db_path) as conn:
        purge_expired_locks(conn)
        rows = conn.execute(
            """
            SELECT l.*, t.title AS task_title
            FROM file_locks l
            LEFT JOIN tasks t ON t.id = l.task_id
            ORDER BY l.locked_at DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def _archive_final_result(detail: dict[str, Any], review_summary: str, git_stat: str) -> str:
    out_dir = RESULT_DIR / f"task_{detail['id']}_{safe_slug(detail['title'])}"
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# 最终交付报告：Task #{detail['id']} - {detail['title']}",
        "",
        f"- **完成时间**: {now_str()}",
        f"- **目标工作区**: `{detail['workspace_path'] or '未绑定'}`",
        f"- **Git 分支**: `{detail['git_branch'] or '未启用'}`",
        f"- **分工角色**: 指挥=`{detail['commander']}` | 实施=`{detail['implementer']}` | 审查=`{detail['reviewer']}`",
        "",
        "## 原始需求",
        "",
        detail["description"],
        "",
        "## 各阶段交付记录",
        "",
    ]
    for h in detail["handoffs"]:
        lines.append(f"### [{h['stage']}] 由 `{h['from_agent']}` 提交 ({h['created_at']})")
        lines.append(h["summary"])
        if h.get("verified_artifacts"):
            lines.append("- 已校验产出文件：" + ", ".join(f"`{p}`" for p in h["verified_artifacts"]))
        lines.append("")

    lines.append(f"### [最终验收通过] 由 `{detail['reviewer'] or detail['current_assignee']}` 确认")
    lines.append(review_summary)
    if git_stat:
        lines.extend(["", "## Git 最终改动统计", "", "```text", git_stat, "```"])

    (out_dir / "FINAL_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(out_dir)


def submit_handoff(
    task_id: int,
    from_agent: str,
    stage: str,
    summary: str,
    artifacts: list[str] | None = None,
    approved: bool = True,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    ag = normalize_agent(from_agent)
    st = stage.strip().upper()
    if not st:
        raise ValueError("stage is required")

    detail = get_task_detail(task_id, db_path=db_path)
    if st != "PLANNING" and detail["status"] in ("NEGOTIATING", "AWAITING_APPROVAL"):
        raise ValueError("任务尚未获得用户批准，严禁跳过审批门直接提交实施代码！")

    art_list = [a.strip() for a in (artifacts or []) if a and a.strip()]
    verified = [p for p in art_list if Path(p).exists()]
    git_stat = git_ops.capture_diff_summary(detail["workspace_path"])
    ts = now_str()

    ag_dir = get_agent_task_dir(ag, task_id)
    (ag_dir / f"handoff_{safe_slug(st.lower())}.md").write_text(
        f"# [{st}] {AGENT_LABELS.get(ag, ag)} 交付记录 (Task #{task_id})\n\n"
        f"- 时间: {ts}\n- 验收状态: {'通过' if approved else '打回返工'}\n\n"
        f"## 交付说明\n\n{summary.strip()}\n\n"
        + (f"## 产出文件\n" + "\n".join(f"- `{p}`" for p in art_list) + "\n\n" if art_list else "")
        + (f"## Git Diff\n```text\n{git_stat}\n```\n" if git_stat else ""),
        encoding="utf-8",
    )

    stages = detail["stages"]
    cur_idx = int(detail.get("current_stage_idx", 0))
    for i, s in enumerate(stages):
        if s["name"] == st:
            cur_idx = i
            break

    result_path = detail["result_path"] or ""
    if st == "PLANNING" and detail["status"] == "PLANNING":
        next_status = "AWAITING_APPROVAL"
        to_agent = "user"
        if cur_idx < len(stages):
            stages[cur_idx]["status"] = "done"
    elif not approved:
        next_status = "IMPLEMENTING"
        to_agent = detail["implementer"] or "claude"
        for i, s in enumerate(stages):
            if s["name"] == "IMPLEMENTING":
                cur_idx = i
                s["status"] = "active"
                break
    else:
        if cur_idx < len(stages):
            stages[cur_idx]["status"] = "done"
        if cur_idx + 1 < len(stages):
            cur_idx += 1
            stages[cur_idx]["status"] = "active"
            next_status = stages[cur_idx]["name"]
            to_agent = stages[cur_idx].get("assignee") or detail.get(stages[cur_idx].get("role", "implementer"), "")
        else:
            next_status = "DONE"
            to_agent = "user"
            result_path = _archive_final_result(detail, summary.strip(), git_stat)

    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO handoffs
                (task_id, from_agent, to_agent, stage, summary, artifacts_json, verified_artifacts_json,
                 git_diff_stat, approved, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id, ag, to_agent, st, summary.strip(),
                json.dumps(art_list, ensure_ascii=False),
                json.dumps(verified, ensure_ascii=False),
                git_stat, 1 if approved else 0, ts,
            ),
        )
        conn.execute(
            """
            UPDATE tasks
            SET status = ?, current_assignee = ?, result_path = ?, stages_json = ?,
                current_stage_idx = ?, last_heartbeat_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (next_status, to_agent, result_path, json.dumps(stages, ensure_ascii=False), cur_idx, ts, ts, task_id),
        )
        conn.execute("DELETE FROM file_locks WHERE task_id = ? AND agent = ?", (task_id, ag))

        ver_note = f"\n📎 已核验落盘文件：{len(verified)}/{len(art_list)}" if art_list else ""
        res_note = f"\n📦 最终结果已归档至：`{result_path}`" if result_path and next_status == "DONE" else ""
        add_message(conn, task_id, ag, f"【{st} 交付】{summary.strip()}{ver_note}{res_note}", "handoff")
    return get_task_detail(task_id, db_path=db_path)


def post_message(task_id: int, sender: str, content: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    init_db(db_path)
    snd = normalize_agent(sender)
    ts = now_str()
    with get_conn(db_path) as conn:
        add_message(conn, task_id, snd, content.strip(), "chat")
        conn.execute("UPDATE tasks SET last_heartbeat_at = ?, updated_at = ? WHERE id = ?", (ts, ts, task_id))
    return get_task_detail(task_id, db_path=db_path)


def get_analytics(db_path: Path = DB_PATH) -> dict[str, Any]:
    """Computes live collaboration KPIs for the Analytics Dashboard."""
    init_db(db_path)
    with get_conn(db_path) as conn:
        total_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        done_tasks = conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'DONE'").fetchone()[0]
        active_tasks = conn.execute("SELECT COUNT(*) FROM tasks WHERE archived = 0 AND status != 'DONE'").fetchone()[0]
        total_reviews = conn.execute("SELECT COUNT(*) FROM handoffs WHERE stage = 'REVIEWING'").fetchone()[0]
        passed_reviews = conn.execute("SELECT COUNT(*) FROM handoffs WHERE stage = 'REVIEWING' AND approved = 1").fetchone()[0]

        agent_stats = {}
        for ag in AGENTS:
            cmd_cnt = conn.execute("SELECT COUNT(*) FROM tasks WHERE commander = ?", (ag,)).fetchone()[0]
            imp_cnt = conn.execute("SELECT COUNT(*) FROM tasks WHERE implementer = ?", (ag,)).fetchone()[0]
            rev_cnt = conn.execute("SELECT COUNT(*) FROM tasks WHERE reviewer = ?", (ag,)).fetchone()[0]
            prop_cnt = conn.execute("SELECT COUNT(*) FROM proposals WHERE agent = ?", (ag,)).fetchone()[0]
            avg_conf = conn.execute("SELECT AVG(confidence) FROM proposals WHERE agent = ?", (ag,)).fetchone()[0] or 0
            ho_cnt = conn.execute("SELECT COUNT(*) FROM handoffs WHERE from_agent = ?", (ag,)).fetchone()[0]
            agent_stats[ag] = {
                "commander": cmd_cnt,
                "implementer": imp_cnt,
                "reviewer": rev_cnt,
                "proposals": prop_cnt,
                "avg_confidence": round(float(avg_conf), 1),
                "handoffs": ho_cnt,
            }

        return {
            "total_tasks": total_tasks,
            "done_tasks": done_tasks,
            "active_tasks": active_tasks,
            "review_total": total_reviews,
            "review_pass_rate": round((passed_reviews / total_reviews) * 100, 1) if total_reviews else 100.0,
            "agents": agent_stats,
        }
