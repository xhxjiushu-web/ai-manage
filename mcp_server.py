#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-Manage Local MCP Server (stdio JSON-RPC 2.0)
Pure Python 3.14 standard library, zero external dependencies, zero C-drive writes.
Shared by Antigravity (Gemini), VS Code Claude, and VS Code GPT/Codex.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core import db, diagnostics

SERVER_INFO = {"name": "ai-manage", "version": "2.0.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_tasks",
        "description": "查看 D:\\ai-manage 协同中枢里的所有任务、当前状态、角色分工与审批状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "可选状态过滤：NEGOTIATING, AWAITING_APPROVAL, PLANNING, IMPLEMENTING, REVIEWING, PAUSED_QUOTA, PAUSED_NETWORK, DONE",
                }
            },
        },
    },
    {
        "name": "get_task_detail",
        "description": "获取任务完整详情，包含三家方案与投票、群聊消息、历史交接记录(含Git Diff)、文件锁以及各 AI 专属目录路径。",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "integer", "description": "任务 ID"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "create_task",
        "description": "发布一个新任务进入三 AI 协商池，并自动在 D:\\ai-manage\\{claude,gemini,gpt}\\ 下建好各自的隔离任务目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "workspace_path": {"type": "string", "description": "目标代码仓库路径"},
                "mode": {"type": "string", "enum": ["council", "single"]},
                "use_git_branch": {"type": "boolean"},
            },
            "required": ["title", "description"],
        },
    },
    {
        "name": "submit_proposal",
        "description": "提交当前 AI (gemini / claude / gpt) 的方案思路、风险点与角色投票（决定谁指挥、谁实施、谁审查）。产物自动存入本 AI 专属目录，三家票齐后自动停在 AWAITING_APPROVAL 等待用户点批准。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "preferred_role": {"type": "string", "enum": ["commander", "implementer", "reviewer"]},
                "confidence": {"type": "integer", "description": "信心分 1-100"},
                "vote_commander": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "vote_implementer": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "vote_reviewer": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "plan_summary": {"type": "string", "description": "核心实现思路（同步展示在群聊和三列会诊对比面板）"},
                "risks": {"type": "string", "description": "潜在风险与注意事项"},
            },
            "required": ["task_id", "agent", "preferred_role", "plan_summary"],
        },
    },
    {
        "name": "acquire_file_locks",
        "description": "修改目标代码文件前必须先申请防冲突文件锁；若文件正被其他 AI 锁定将直接拦截。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "file_paths": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"},
                "ttl_minutes": {"type": "integer"},
            },
            "required": ["task_id", "agent", "file_paths"],
        },
    },
    {
        "name": "release_file_locks",
        "description": "释放当前 AI 持有的防冲突文件锁。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "file_paths": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["task_id", "agent"],
        },
    },
    {
        "name": "submit_handoff",
        "description": "提交当前阶段交付物并推进流水线。系统会自动核验产出文件是否存在、归档至本 AI 专属目录、抓取 Git Diff；审查通过(DONE)时自动归档最终报告至 D:\\ai-manage\\result\\。未获用户批准前禁止提交 IMPLEMENTING。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "from_agent": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "stage": {"type": "string", "description": "当前完成阶段名（默认 PLANNING/IMPLEMENTING/REVIEWING 或自定义阶段）"},
                "summary": {"type": "string"},
                "artifacts": {"type": "array", "items": {"type": "string"}},
                "approved": {"type": "boolean", "description": "仅 REVIEWING 阶段有效：true=验收通过归档result，false=打回返工"},
            },
            "required": ["task_id", "from_agent", "stage", "summary"],
        },
    },
    {
        "name": "post_message",
        "description": "在统一群聊面板发表一条消息，回复用户或点评其他 AI 的方案。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "sender": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "content": {"type": "string"},
            },
            "required": ["task_id", "sender", "content"],
        },
    },
    {
        "name": "report_quota_exhausted",
        "description": "当当前 AI 遇到 5 小时/周额度耗尽或限流时调用：立刻暂停任务、释放文件锁，并在面板高亮通知用户由其决定改派给剩下两家中的哪一家。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "agent": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                "reason": {"type": "string"},
            },
            "required": ["task_id", "agent"],
        },
    },
    {
        "name": "update_stage_plan",
        "description": "自定义或调整任务的阶段流水线（例如 调研->原型->编码->安全审计->验收），支持灵活增删阶段与指定负责人。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "stages": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "label": {"type": "string"},
                            "role": {"type": "string", "enum": ["commander", "implementer", "reviewer"]},
                            "assignee": {"type": "string", "enum": ["gemini", "claude", "gpt"]},
                        },
                    },
                },
            },
            "required": ["task_id", "stages"],
        },
    },
    {
        "name": "list_task_files",
        "description": "列出指定任务在 D:\\ai-manage\\{gemini,claude,gpt,result}\\ 下已产出的全部文件，方便三家 AI 互相查阅中间文档与交付物。",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "integer"}},
            "required": ["task_id"],
        },
    },
]


def dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    if name == "list_tasks":
        return db.list_tasks(status=args.get("status"))
    if name == "get_task_detail":
        return db.get_task_detail(int(args["task_id"]))
    if name == "create_task":
        return db.create_task(
            title=args["title"],
            description=args["description"],
            workspace_path=args.get("workspace_path", ""),
            mode=args.get("mode", "council"),
            use_git_branch=bool(args.get("use_git_branch", True)),
        )
    if name == "submit_proposal":
        return db.submit_proposal(
            task_id=int(args["task_id"]),
            agent=args["agent"],
            preferred_role=args["preferred_role"],
            plan_summary=args["plan_summary"],
            confidence=int(args.get("confidence", 80)),
            vote_commander=args.get("vote_commander", ""),
            vote_implementer=args.get("vote_implementer", ""),
            vote_reviewer=args.get("vote_reviewer", ""),
            risks=args.get("risks", ""),
        )
    if name == "acquire_file_locks":
        return db.acquire_file_locks(
            task_id=int(args["task_id"]),
            agent=args["agent"],
            file_paths=list(args.get("file_paths") or []),
            reason=args.get("reason", ""),
            ttl_minutes=int(args.get("ttl_minutes", 45)),
        )
    if name == "release_file_locks":
        return db.release_file_locks(
            task_id=int(args["task_id"]),
            agent=args["agent"],
            file_paths=args.get("file_paths"),
        )
    if name == "submit_handoff":
        return db.submit_handoff(
            task_id=int(args["task_id"]),
            from_agent=args["from_agent"],
            stage=args["stage"],
            summary=args["summary"],
            artifacts=args.get("artifacts"),
            approved=bool(args.get("approved", True)),
        )
    if name == "post_message":
        return db.post_message(
            task_id=int(args["task_id"]),
            sender=args["sender"],
            content=args["content"],
        )
    if name == "report_quota_exhausted":
        return db.report_quota_exhausted(
            task_id=int(args["task_id"]),
            agent=args["agent"],
            reason=args.get("reason", "额度耗尽或限流"),
        )
    if name == "update_stage_plan":
        return db.update_stage_plan(task_id=int(args["task_id"]), stages=args["stages"])
    if name == "list_task_files":
        return diagnostics.list_task_files(task_id=int(args["task_id"]))
    raise ValueError(f"Unknown tool: {name}")


def send_json(obj: dict[str, Any]) -> None:
    payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()


def handle_request(req: dict[str, Any]) -> None:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}
    if req_id is None:
        return
    if method == "initialize":
        send_json(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            }
        )
        return
    if method == "ping":
        send_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return
    if method == "tools/list":
        send_json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        return
    if method == "tools/call":
        try:
            res = dispatch_tool(params.get("name", ""), params.get("arguments") or {})
            send_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                        "isError": False,
                    },
                }
            )
        except Exception as exc:
            send_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
                }
            )
        return
    send_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


def main() -> None:
    db.init_db()
    while True:
        raw_line = sys.stdin.buffer.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if isinstance(req, dict):
                handle_request(req)
        except Exception:
            try:
                db.DATA_DIR.mkdir(parents=True, exist_ok=True)
                with (db.DATA_DIR / "mcp_errors.log").open("a", encoding="utf-8") as f:
                    f.write(traceback.format_exc() + "\n")
            except Exception:
                pass


if __name__ == "__main__":
    main()
