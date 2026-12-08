#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Concurrent Official CLI Group-Chat Runner (core/cli_runner.py)
- Triggered ONLY on explicit human Send click (zero background polling, zero auto-retries).
- Enforces proxy env vars on every subprocess via net_guard.apply_proxy_env.
- Supports @gemini / @claude / @gpt (@codex) targeted replies or broadcast group chat.
- Enforces read-only mode during NEGOTIATING / AWAITING_APPROVAL.
- Automatically detects rate-limit / quota exhaustion and pauses for user reassignment.
- Tracks live typing status per task for real-time Web UI feedback.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from core import db, net_guard, repo_map

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "config.json"

_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[int, set[str]] = {}
_DISCUSSION_STATE: dict[int, dict[str, Any]] = {}
_DISCUSSION_CANCEL: dict[int, threading.Event] = {}
_LIVE_ACTIVITY: dict[int, dict[str, dict[str, Any]]] = {}
_RUNNING_PROCS: dict[tuple[int, str], subprocess.Popen] = {}
_KILLED_KEYS: set[tuple[int, str]] = set()


def _register_proc(task_id: int, agent: str, proc: subprocess.Popen) -> None:
    with _LOCK:
        _KILLED_KEYS.discard((task_id, agent))
        _RUNNING_PROCS[(task_id, agent)] = proc


def _unregister_proc(task_id: int, agent: str, proc: subprocess.Popen) -> None:
    with _LOCK:
        if _RUNNING_PROCS.get((task_id, agent)) is proc:
            _RUNNING_PROCS.pop((task_id, agent), None)


def _terminate_proc_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt" and proc.pid:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def kill_all_agents(task_id: int | None = None) -> dict[str, Any]:
    """Global Kill Switch: immediately terminates active CLI subprocesses & discussions."""
    killed: list[str] = []
    procs_to_kill: list[tuple[tuple[int, str], subprocess.Popen]] = []
    with _LOCK:
        for tid, ev in list(_DISCUSSION_CANCEL.items()):
            if task_id is None or tid == task_id:
                ev.set()
                _DISCUSSION_STATE[tid] = {"active": False}
        for key, proc in list(_RUNNING_PROCS.items()):
            tid, ag = key
            if task_id is None or tid == task_id:
                _KILLED_KEYS.add(key)
                procs_to_kill.append((key, proc))
                _RUNNING_PROCS.pop(key, None)
                killed.append(f"#{tid}:{ag}")
        if task_id is None:
            _ACTIVE_RUNS.clear()
        else:
            _ACTIVE_RUNS.pop(task_id, None)

    for (tid, ag), proc in procs_to_kill:
        _terminate_proc_tree(proc)
        _activity_finish(tid, ag, False, "已被用户急停中止")

    if task_id is not None and killed:
        db.post_message(task_id, "system", f"⏹️ **急停触发**：已立即中止 {', '.join(killed)} 的后台进程。")
    return {"killed": killed, "count": len(killed)}


def redirect_running_agent(task_id: int, agent: str, instruction: str) -> dict[str, Any]:
    """Mid-run course correction: terminates only the target agent's active process and re-dispatches with new guidance."""
    ag = (agent or "").strip().lower()
    if ag not in ("gemini", "claude", "gpt"):
        return {"started": False, "message": f"未知 AI: {agent}"}
    inst = (instruction or "").strip()
    if not inst:
        return {"started": False, "message": "纠偏指令不能为空"}

    proc_to_kill = None
    with _LOCK:
        key = (task_id, ag)
        proc_to_kill = _RUNNING_PROCS.pop(key, None)
        if proc_to_kill is not None:
            _KILLED_KEYS.add(key)
        if task_id in _ACTIVE_RUNS:
            _ACTIVE_RUNS[task_id].discard(ag)

    if proc_to_kill is not None:
        _terminate_proc_tree(proc_to_kill)
        _activity_finish(task_id, ag, False, "已按用户中途纠偏转向")

    db.post_message(task_id, "user", f"🔀 **中途纠偏 @{ag}**：{inst}")
    launched = dispatch_group_reply(task_id, f"【用户中途纠偏，请立刻按最新方向调整】\n{inst}", target_agents=[ag])
    return {"started": bool(launched), "launched": launched}


def retry_single_agent(task_id: int, agent: str, custom_prompt: str = "") -> dict[str, Any]:
    """Manually re-runs a single AI with the latest user message (or custom feedback prompt)."""
    ag = (agent or "").strip().lower()
    if ag not in ("gemini", "claude", "gpt"):
        return {"started": False, "message": f"未知 AI: {agent}"}
    prompt = (custom_prompt or "").strip()
    if not prompt:
        detail = db.get_task_detail(task_id)
        for m in reversed(detail.get("messages", [])):
            if m.get("sender") == "user" and (m.get("content") or "").strip():
                prompt = m["content"].strip()
                break
        if not prompt:
            prompt = f"{detail['title']}\n{detail['description']}"
    else:
        db.post_message(task_id, "user", f"@{ag} {prompt}")
    launched = dispatch_group_reply(task_id, prompt, target_agents=[ag])
    return {"started": bool(launched), "launched": launched}


def _activity_start(task_id: int, agent: str, model: str, effort: str) -> None:
    ts = dt.datetime.now().strftime("%H:%M:%S")
    with _LOCK:
        task_map = _LIVE_ACTIVITY.setdefault(task_id, {})
        task_map[agent] = {
            "agent": agent,
            "model": model or "default",
            "effort": effort or "default",
            "phase": "🚀 启动模型并加载上下文...",
            "started_at": time.time(),
            "finished_at": 0.0,
            "done": False,
            "partial_text": "",
            "events": [{"ts": ts, "kind": "start", "text": f"启动 `{model or 'default'}`（强度: {effort or 'default'}）"}],
        }


def _activity_event(task_id: int, agent: str, kind: str, text: str, phase: str | None = None) -> None:
    ts = dt.datetime.now().strftime("%H:%M:%S")
    clean = (text or "").strip().replace("\n", " ")[:180]
    with _LOCK:
        card = (_LIVE_ACTIVITY.get(task_id) or {}).get(agent)
        if not card:
            return
        if phase:
            card["phase"] = phase
        if clean:
            evts = card["events"]
            if not evts or evts[-1]["text"] != clean:
                evts.append({"ts": ts, "kind": kind, "text": clean})
                if len(evts) > 25:
                    del evts[:-25]


def _activity_set_text(task_id: int, agent: str, text: str, append: bool = False) -> None:
    with _LOCK:
        card = (_LIVE_ACTIVITY.get(task_id) or {}).get(agent)
        if not card:
            return
        card["partial_text"] = (card["partial_text"] + text) if append else text
        card["phase"] = f"✍️ 正在输出回复（已生成 {len(card['partial_text'])} 字）..."


def _activity_finish(task_id: int, agent: str, ok: bool, note: str = "") -> None:
    ts = dt.datetime.now().strftime("%H:%M:%S")
    with _LOCK:
        card = (_LIVE_ACTIVITY.get(task_id) or {}).get(agent)
        if not card:
            return
        card["done"] = True
        card["finished_at"] = time.time()
        card["phase"] = "✅ 回复完成" if ok else f"⚠️ 执行结束（{note[:40]}）"
        card["events"].append({"ts": ts, "kind": "done" if ok else "error", "text": card["phase"]})


def get_live_activity(task_id: int) -> list[dict[str, Any]]:
    now = time.time()
    out: list[dict[str, Any]] = []
    with _LOCK:
        task_map = _LIVE_ACTIVITY.get(task_id) or {}
        stale_keys = []
        for ag, card in task_map.items():
            # Keep finished cards visible for 12s so user can review steps, then clean up
            if card["done"] and (now - card["finished_at"]) > 12.0:
                stale_keys.append(ag)
                continue
            end_t = card["finished_at"] if card["done"] else now
            out.append({
                "agent": card["agent"],
                "model": card["model"],
                "effort": card["effort"],
                "phase": card["phase"],
                "done": card["done"],
                "elapsed_sec": round(max(0.0, end_t - card["started_at"]), 1),
                "partial_text": card["partial_text"][-1200:],
                "events": list(card["events"]),
            })
        for k in stale_keys:
            task_map.pop(k, None)
    return out

QUOTA_PATTERNS = (
    "rate limit",
    "rate_limit",
    "429",
    "usage limit",
    "5-hour",
    "5 hour",
    "weekly limit",
    "quota exceeded",
    "insufficient_quota",
    "too many requests",
    "limit reached",
    "credit balance",
    "hit your limit",
)

VOTE_RE = re.compile(
    r"\[VOTE:\s*role=(\w+)\s*,\s*conf=(\d+)\s*,\s*cmd=(\w+)\s*,\s*imp=(\w+)\s*,\s*rev=(\w+)\s*\]",
    re.IGNORECASE,
)


def load_cli_config() -> dict[str, Any]:
    cfg = net_guard.load_config()
    cli = cfg.get("cli") or {}
    return {
        "auto_reply": {
            "gemini": bool((cli.get("auto_reply") or {}).get("gemini", True)),
            "claude": bool((cli.get("auto_reply") or {}).get("claude", True)),
            "gpt": bool((cli.get("auto_reply") or {}).get("gpt", True)),
        },
        "allow_workspace_write": bool(cli.get("allow_workspace_write", True)),
        "enable_session_resume": bool(cli.get("enable_session_resume", True)),
        "timeout_seconds": int(cli.get("timeout_seconds", 600)),
        "gemini_model": (cli.get("gemini_model") or "").strip(),
        "gemini_effort": (cli.get("gemini_effort") or "").strip(),
        "claude_model": (cli.get("claude_model") or "").strip(),
        "claude_effort": (cli.get("claude_effort") or "").strip(),
        "gpt_model": (cli.get("gpt_model") or "").strip(),
        "gpt_effort": (cli.get("gpt_effort") or "").strip(),
        "gemini_cmd": (cli.get("gemini_cmd") or "").strip(),
        "gemini_api_key": (cli.get("gemini_api_key") or "").strip(),
        "gemini_api_model": (cli.get("gemini_api_model") or "gemini-2.5-flash").strip(),
    }


def save_cli_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = net_guard.load_config()
    cli = cfg.setdefault("cli", {})
    if "auto_reply" in updates and isinstance(updates["auto_reply"], dict):
        ar = cli.setdefault("auto_reply", {"gemini": True, "claude": True, "gpt": True})
        for ag in ("gemini", "claude", "gpt"):
            if ag in updates["auto_reply"]:
                ar[ag] = bool(updates["auto_reply"][ag])
    if "allow_workspace_write" in updates:
        cli["allow_workspace_write"] = bool(updates["allow_workspace_write"])
    if "enable_session_resume" in updates:
        cli["enable_session_resume"] = bool(updates["enable_session_resume"])
    for key in (
        "gemini_model", "gemini_effort",
        "claude_model", "claude_effort",
        "gpt_model", "gpt_effort",
        "gemini_cmd", "gemini_api_key", "gemini_api_model",
    ):
        if key in updates and updates[key] is not None:
            cli[key] = str(updates[key]).strip()
    if "timeout_seconds" in updates:
        cli["timeout_seconds"] = max(60, min(900, int(updates["timeout_seconds"])))
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return load_cli_config()


def resolve_codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME", "").strip()
    if env_home and Path(env_home).is_dir():
        return Path(env_home)
    d_home = Path(r"D:\app\codex-home")
    if d_home.is_dir():
        return d_home
    return Path.home() / ".codex"


def discover_clis() -> dict[str, dict[str, Any]]:
    home = Path.home()
    cli_cfg = load_cli_config()

    # 1. Claude official binary
    claude_bin = shutil.which("claude")
    if not claude_bin:
        cand = home / ".local" / "bin" / "claude.EXE"
        if cand.is_file():
            claude_bin = str(cand)

    # 2. Codex official binary (Desktop WindowsApps -> PATH -> VS Code extension bundle)
    codex_bin = os.environ.get("CODEX_APP_RUNTIME_CLI_PATH", "").strip()
    if codex_bin and not Path(codex_bin).is_file():
        codex_bin = ""
    if not codex_bin:
        win_apps = Path(r"C:\Program Files\WindowsApps")
        if win_apps.is_dir():
            try:
                cands = sorted(
                    win_apps.glob("OpenAI.Codex_*/app/resources/codex.exe"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if cands:
                    codex_bin = str(cands[0])
            except Exception:
                pass
    if not codex_bin:
        codex_bin = shutil.which("codex") or ""
    if not codex_bin:
        ext_root = home / ".vscode" / "extensions"
        if ext_root.is_dir():
            cands = sorted(
                ext_root.glob("openai.chatgpt-*/bin/windows-x86_64/codex.exe"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if cands:
                codex_bin = str(cands[0])

    # 3. Gemini / Antigravity CLI or optional API key
    gemini_bin = cli_cfg["gemini_cmd"] or shutil.which("agy") or shutil.which("gemini") or ""
    if not gemini_bin:
        cand_agy = home / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
        if cand_agy.is_file():
            gemini_bin = str(cand_agy)
    if gemini_bin and not Path(gemini_bin).is_file() and not shutil.which(gemini_bin):
        gemini_bin = ""
    gemini_mode = "cli" if gemini_bin else ("api_key" if cli_cfg["gemini_api_key"] else "mcp_only")

    return {
        "claude": {"available": bool(claude_bin), "mode": "cli" if claude_bin else "mcp_only", "path": claude_bin or ""},
        "gpt": {"available": bool(codex_bin), "mode": "cli" if codex_bin else "mcp_only", "path": codex_bin or ""},
        "gemini": {
            "available": gemini_mode in ("cli", "api_key"),
            "mode": gemini_mode,
            "path": gemini_bin or ("Gemini API Key" if gemini_mode == "api_key" else ""),
        },
    }


def get_available_models() -> dict[str, list[dict[str, Any]]]:
    """Dynamically reads local Codex models_cache.json + full Claude & Antigravity models & efforts."""
    default_gpt_efforts = ["low", "medium", "high", "xhigh", "max", "ultra"]
    gpt_models: list[dict[str, Any]] = [
        {"id": "", "label": "默认（跟随 Codex 配置）", "efforts": default_gpt_efforts},
        {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "efforts": default_gpt_efforts},
        {"id": "gpt-6.2-astra", "label": "GPT-6.2 Astra", "efforts": default_gpt_efforts},
        {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "efforts": default_gpt_efforts},
        {"id": "gpt-6.1-sol", "label": "GPT-6.1 Sol", "efforts": default_gpt_efforts},
        {"id": "gpt-6-astra", "label": "GPT-6 Astra", "efforts": default_gpt_efforts},
        {"id": "gpt-6-sol", "label": "GPT-6 Sol", "efforts": default_gpt_efforts},
        {"id": "gpt-6-luna", "label": "GPT-6 Luna", "efforts": default_gpt_efforts},
        {"id": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "efforts": ["low", "medium", "high", "xhigh", "max"]},
    ]
    seen: set[str] = {m["id"] for m in gpt_models}
    mc = resolve_codex_home() / "models_cache.json"
    if mc.is_file():
        try:
            raw_models = json.loads(mc.read_text(encoding="utf-8", errors="replace")).get("models", [])
            for m in raw_models:
                slug = (m.get("slug") or m.get("id") or "").strip()
                if not slug or slug in seen:
                    continue
                seen.add(slug)
                disp = (m.get("display_name") or slug).strip()
                effs = [e.get("effort") for e in (m.get("supported_reasoning_levels") or []) if e.get("effort")]
                gpt_models.append({
                    "id": slug,
                    "label": f"{disp} ({slug})" if disp != slug else slug,
                    "efforts": effs or ["low", "medium", "high", "xhigh"],
                })
        except Exception:
            pass

    claude_efforts = ["low", "medium", "high", "max"]
    claude_models: list[dict[str, Any]] = [
        {"id": "", "label": "默认（跟随 Claude Code）", "efforts": claude_efforts},
        {"id": "claude-opus-5-5", "label": "Claude Opus 5.5（旗舰）", "efforts": claude_efforts},
        {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5（主力）", "efforts": claude_efforts},
        {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5（极速）", "efforts": claude_efforts},
        {"id": "claude-mythos-5-2", "label": "Claude Mythos 5.2", "efforts": claude_efforts},
        {"id": "claude-mythos-5-2-fast", "label": "Claude Mythos 5.2 Fast", "efforts": claude_efforts},
        {"id": "claude-fable-5-2", "label": "Claude Fable 5.2", "efforts": claude_efforts},
        {"id": "claude-fable-5-2-fast", "label": "Claude Fable 5.2 Fast", "efforts": claude_efforts},
        {"id": "claude-opus-5", "label": "Claude Opus 5", "efforts": claude_efforts},
        {"id": "claude-sonnet-5", "label": "Claude Sonnet 5", "efforts": claude_efforts},
        {"id": "claude-opus-4-8", "label": "Claude Opus 4.8", "efforts": claude_efforts},
        {"id": "claude-opus-4-7", "label": "Claude Opus 4.7", "efforts": claude_efforts},
        {"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "efforts": claude_efforts},
        {"id": "claude-haiku-4-5", "label": "Claude Haiku 4.5", "efforts": claude_efforts},
        {"id": "opus", "label": "Alias: opus (最新 Opus)", "efforts": claude_efforts},
        {"id": "sonnet", "label": "Alias: sonnet (最新 Sonnet)", "efforts": claude_efforts},
        {"id": "haiku", "label": "Alias: haiku (最新 Haiku)", "efforts": claude_efforts},
    ]

    agy_efforts = ["low", "medium", "high", "xhigh", "max"]
    gemini_models: list[dict[str, Any]] = [
        {"id": "", "label": "默认（跟随 Antigravity）", "efforts": agy_efforts},
        {"id": "gemini-4-neon", "label": "Gemini 4 Neon（工程主力）", "efforts": agy_efforts},
        {"id": "gemini-4-carbon", "label": "Gemini 4 Carbon（深度旗舰）", "efforts": agy_efforts},
        {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen（极速省流）", "efforts": agy_efforts},
        {"id": "gemini-4-argon", "label": "Gemini 4 Argon（重型推理）", "efforts": agy_efforts},
        {"id": "claude-opus-5-5", "label": "Claude Opus 5.5 (Antigravity)", "efforts": agy_efforts},
        {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5 (Antigravity)", "efforts": agy_efforts},
    ]

    return {"gemini": gemini_models, "claude": claude_models, "gpt": gpt_models}


def get_typing_agents(task_id: int) -> list[str]:
    with _LOCK:
        return sorted(_ACTIVE_RUNS.get(task_id, set()))


def get_discussion_state(task_id: int) -> dict[str, Any]:
    with _LOCK:
        return dict(_DISCUSSION_STATE.get(task_id) or {"active": False})


def stop_discussion(task_id: int) -> bool:
    with _LOCK:
        ev = _DISCUSSION_CANCEL.get(task_id)
        if ev:
            ev.set()
            if task_id in _DISCUSSION_STATE:
                _DISCUSSION_STATE[task_id]["active"] = False
                _DISCUSSION_STATE[task_id]["phase"] = "用户已手动停止讨论"
            return True
    return False


def parse_target_agents(user_text: str, cli_cfg: dict[str, Any]) -> list[str]:
    low = (user_text or "").lower()
    mentioned: list[str] = []
    if "@gemini" in low or "@agy" in low:
        mentioned.append("gemini")
    if "@claude" in low:
        mentioned.append("claude")
    if "@gpt" in low or "@codex" in low:
        mentioned.append("gpt")
    if mentioned:
        return mentioned
    ar = cli_cfg["auto_reply"]
    return [ag for ag in ("gemini", "claude", "gpt") if ar.get(ag, True)]


def _looks_like_quota_error(text: str) -> bool:
    low = (text or "").lower()
    return any(pat in low for pat in QUOTA_PATTERNS)


def _build_group_prompt(detail: dict[str, Any], agent: str, latest_user_msg: str, can_write: bool = False) -> str:
    recent_msgs = detail.get("messages", [])[-12:]
    history_lines = []
    for m in recent_msgs:
        history_lines.append(f"[{m['sender'].upper()}]: {m['content'][:600]}")
    history_text = "\n".join(history_lines)

    negotiating_hint = ""
    if detail["status"] == "NEGOTIATING":
        negotiating_hint = (
            "\n当前任务处于【三方自协商阶段】：请在简洁回答用户问题/给出方案要点后，在回复最末行附带一行标准角色投票标记：\n"
            "[VOTE: role=<commander|implementer|reviewer>, conf=<1-100>, cmd=<gemini|claude|gpt>, imp=<gemini|claude|gpt>, rev=<gemini|claude|gpt>]\n"
        )
    if can_write:
        negotiating_hint += (
            "\n【工作区可写模式已开启】系统已为你放行当前工作区读写、代码修改与测试执行权限（全阶段可用）。\n"
            "若用户指令要求改代码、同步分支或跑测试，请直接动手执行，完成后用通俗语言简明汇报改了哪些文件及测试结果。\n"
            "【Git 红线】严禁擅自执行 `git commit` 或 `git push`！所有改动保留在工作区，必须等待用户审查 Diff 并明确同意后方可提交。\n"
            "【安全护栏】严禁执行 `rm -rf`、`del /s /q`、`git push --force`、`DROP TABLE` 等不可逆破坏性命令。\n"
        )
    else:
        negotiating_hint += "\n【只读模式约束】用户已关闭写权限开关或未绑定工作区，请不要修改本地文件，直接用纯文字回复。\n"

    commander_hint = ""
    if (detail.get("commander") or "").strip().lower() == agent.lower():
        commander_hint = (
            "\n【决策位（指挥官）硬性输出规范】你是本任务的决策位，用户依赖你直接拍板下一步。你每次回复末尾都**必须**附带：\n"
            "1. **下一步做什么**：用 1 句话清晰说明现在该谁执行什么（若需用户点界面按钮如「批准/合并/回滚」也直接点明）；\n"
            "2. **可直接粘贴的群聊指令**：单独用一个 ```text 代码块输出一条完整指令（必须以 `@gpt` / `@gemini` / `@claude` 开头，写清要改什么与验收要求），让用户一键填入或复制发送给对方，绝不要只给抽象步骤。\n"
        )

    role_line = (
        f"当前分工：指挥官={detail.get('commander') or '待定'} | "
        f"实施者={detail.get('implementer') or '待定'} | "
        f"审查者={detail.get('reviewer') or '待定'}"
    )

    return (
        f"你现在是 AI-Manage 多 AI 联合群聊中的成员 `{agent.upper()}`（同群成员还有 Gemini、Claude、GPT/Codex 和用户）。\n"
        f"任务 #{detail['id']}：{detail['title']}\n"
        f"任务状态：{detail['status']} | {role_line} | 工作区：{detail['workspace_path'] or '未绑定（纯讨论）'}\n"
        f"原始需求：{detail['description']}\n"
        f"近期群聊记录：\n{history_text}\n\n"
        f"用户刚刚在群里说：{latest_user_msg}\n"
        f"要求：用简体中文直接、简洁、专业地回应（纯讨论控制在 300 字以内；实施编码汇报可按需简明列出改动与测试结果）。"
        f"{negotiating_hint}"
        f"{commander_hint}"
    )


def _call_claude_cli(
    task_id: int,
    binary: str,
    prompt: str,
    cwd: str,
    env: dict[str, str],
    timeout: int,
    readonly: bool,
    model: str = "",
    effort: str = "",
    session_id: str = "",
) -> tuple[bool, str]:
    cmd = [binary, "-p", "--output-format", "stream-json", "--verbose"]
    if session_id:
        cmd.extend(["--resume", session_id])
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if readonly:
        cmd.extend(["--permission-mode", "plan"])
    else:
        cmd.extend([
            "--permission-mode", "acceptEdits",
            "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash,mcp__ai-manage__*",
        ])

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    _register_proc(task_id, "claude", proc)
    assert proc.stdin and proc.stdout and proc.stderr
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass

    stderr_chunks: list[str] = []
    t_err = threading.Thread(target=lambda: stderr_chunks.append(proc.stderr.read()), daemon=True)
    t_err.start()

    final_result = ""
    accumulated_text = ""
    deadline = time.time() + timeout
    try:
        for raw_line in proc.stdout:
            if time.time() > deadline:
                _terminate_proc_tree(proc)
                raise subprocess.TimeoutExpired(cmd, timeout)
            line = raw_line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            etype = ev.get("type", "")
            sid = ev.get("session_id")
            if isinstance(sid, str) and sid.strip():
                db.save_agent_session(task_id, "claude", sid.strip())
            if etype == "assistant":
                msg = ev.get("message") or {}
                for blk in msg.get("content") or []:
                    btype = blk.get("type", "")
                    if btype == "thinking":
                        th = (blk.get("thinking") or "").strip()
                        _activity_event(task_id, "claude", "think", f"💭 思考：{th[:120]}", phase="💭 正在深度思考...")
                    elif btype == "tool_use":
                        tname = blk.get("name", "tool")
                        _activity_event(task_id, "claude", "tool", f"🛠️ 调用工具：{tname}", phase=f"🛠️ 正在执行 {tname}...")
                    elif btype == "text":
                        txt = blk.get("text") or ""
                        if txt:
                            accumulated_text = txt
                            _activity_set_text(task_id, "claude", accumulated_text)
            elif etype == "result":
                res_txt = (ev.get("result") or "").strip()
                if res_txt:
                    final_result = res_txt
                    _activity_set_text(task_id, "claude", final_result)

        proc.wait(timeout=10)
    finally:
        _unregister_proc(task_id, "claude", proc)
    t_err.join(timeout=3)
    err = "".join(stderr_chunks).strip()
    out = final_result or accumulated_text.strip()
    if proc.returncode != 0 and not out:
        return False, err or f"claude exited with code {proc.returncode}"
    if not out:
        return False, err or "claude 返回为空"
    perm_tag = "🔒 只读" if readonly else "✏️ 工作区可写"
    badge = f"> 🏷️ 实测运行：`{model or 'default'}` · 思考强度：`{effort or 'default'}` · 权限：`{perm_tag}`\n\n"
    return True, badge + out


def _extract_image_attachments(text: str) -> list[str]:
    imgs: list[str] = []
    for m in re.finditer(r"`([^`\r\n]+\.(?:png|jpg|jpeg|webp|gif|bmp))`", text or "", re.IGNORECASE):
        p = Path(m.group(1).strip())
        if p.is_file():
            imgs.append(str(p))
    return imgs[:4]


def _call_codex_cli(
    task_id: int,
    binary: str,
    prompt: str,
    cwd: str,
    env: dict[str, str],
    timeout: int,
    readonly: bool,
    model: str = "",
    effort: str = "",
    session_id: str = "",
    image_paths: list[str] | None = None,
) -> tuple[bool, str]:
    tmp_out = Path(tempfile.gettempdir()) / f"codex_reply_{os.getpid()}_{threading.get_ident()}.txt"
    try:
        if session_id:
            cmd = [binary, "exec", "resume", "--json", "--skip-git-repo-check", "-o", str(tmp_out)]
            if model:
                cmd.extend(["-m", model])
            if effort:
                cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
            cmd.extend([session_id, "-"])
        else:
            cmd = [binary, "exec", "--json", "--skip-git-repo-check", "-o", str(tmp_out)]
            for img in (image_paths or []):
                cmd.extend(["-i", img])
            if model:
                cmd.extend(["-m", model])
            if effort:
                cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
            if readonly:
                cmd.extend(["--sandbox", "read-only"])
            else:
                cmd.append("--approve-for-me")
            cmd.append("-")

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _register_proc(task_id, "gpt", proc)
        assert proc.stdin and proc.stdout and proc.stderr
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

        stderr_chunks: list[str] = []
        t_err = threading.Thread(target=lambda: stderr_chunks.append(proc.stderr.read()), daemon=True)
        t_err.start()

        streamed_msg = ""
        deadline = time.time() + timeout
        try:
            for raw_line in proc.stdout:
                if time.time() > deadline:
                    _terminate_proc_tree(proc)
                    raise subprocess.TimeoutExpired(cmd, timeout)
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = ev.get("type", "")
                if etype == "thread.started" and isinstance(ev.get("thread_id"), str):
                    db.save_agent_session(task_id, "gpt", ev["thread_id"].strip())
                item = ev.get("item") or {}
                itype = item.get("type", "")
                if etype == "turn.started":
                    _activity_event(task_id, "gpt", "think", "💭 Codex 已接单，正在推理分析...", phase="💭 正在推理分析...")
                elif itype == "reasoning":
                    rtxt = (item.get("text") or "").strip()
                    if rtxt:
                        _activity_event(task_id, "gpt", "think", f"💭 推理：{rtxt[:120]}", phase="💭 正在深度推理...")
                elif itype in ("command_execution", "mcp_tool_call", "file_change"):
                    detail_txt = item.get("command") or item.get("tool") or itype
                    _activity_event(task_id, "gpt", "tool", f"🛠️ 执行：{detail_txt}", phase=f"🛠️ 正在执行 {itype}...")
                elif itype == "agent_message":
                    txt = (item.get("text") or "").strip()
                    if txt:
                        streamed_msg = txt
                        _activity_set_text(task_id, "gpt", streamed_msg)

            proc.wait(timeout=10)
        finally:
            _unregister_proc(task_id, "gpt", proc)
        t_err.join(timeout=3)
        file_text = tmp_out.read_text(encoding="utf-8", errors="replace").strip() if tmp_out.is_file() else ""
        stderr_text = "".join(stderr_chunks).strip()
        reply = file_text or streamed_msg
        if proc.returncode != 0 and not reply:
            return False, stderr_text or f"codex exited with code {proc.returncode}"
        if not reply:
            return False, stderr_text or "codex 返回为空"
        m_mod = re.search(r"(?im)^model:\s*(.+)$", stderr_text)
        m_eff = re.search(r"(?im)^reasoning effort:\s*(.+)$", stderr_text)
        real_mod = m_mod.group(1).strip() if m_mod else (model or "default")
        real_eff = m_eff.group(1).strip() if m_eff else (effort or "default")
        perm_tag = "🔒 只读" if readonly else "✏️ 工作区可写"
        badge = f"> 🏷️ 实测运行：`{real_mod}` · 思考强度：`{real_eff}` · 权限：`{perm_tag}`\n\n"
        return True, badge + reply
    finally:
        if tmp_out.is_file():
            try:
                tmp_out.unlink()
            except Exception:
                pass


def _call_gemini_backend(
    task_id: int,
    info: dict[str, Any],
    cli_cfg: dict[str, Any],
    prompt: str,
    cwd: str,
    env: dict[str, str],
    proxy_url: str,
    timeout: int,
    readonly: bool = True,
    model_tier: str = "standard",
    session_id: str = "",
) -> tuple[bool, str]:
    if info["mode"] == "cli" and info["path"]:
        bin_path = info["path"]
        is_agy = "agy" in Path(bin_path).name.lower()
        if is_agy:
            effort = cli_cfg.get("gemini_effort") or {"fast": "low", "standard": "medium", "deep": "high"}.get(model_tier, "low")
            cmd = [bin_path, "-p", prompt, "--output-format", "stream-json", "--effort", effort]
            if session_id:
                cmd.extend(["--resume", session_id])
            if readonly:
                cmd.append("--disable-slash-commands")
            else:
                cmd.extend(["--sandbox", "--dangerously-skip-permissions"])
            if cli_cfg.get("gemini_model"):
                cmd.extend(["--model", cli_cfg["gemini_model"]])
        else:
            cmd = [bin_path, "-p", prompt]

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _register_proc(task_id, "gemini", proc)
        assert proc.stdout and proc.stderr
        stderr_chunks: list[str] = []
        t_err = threading.Thread(target=lambda: stderr_chunks.append(proc.stderr.read()), daemon=True)
        t_err.start()

        text_parts: list[str] = []
        final_text = ""
        deadline = time.time() + timeout
        try:
            for raw_line in proc.stdout:
                if time.time() > deadline:
                    _terminate_proc_tree(proc)
                    raise subprocess.TimeoutExpired(cmd, timeout)
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    text_parts.append(line)
                    _activity_set_text(task_id, "gemini", "\n".join(text_parts))
                    continue

                etype = str(ev.get("type") or ev.get("event") or "").lower()
                cid = ev.get("conversation_id") or (ev.get("result") or {}).get("conversation_id") if isinstance(ev.get("result"), dict) else ev.get("conversation_id")
                if isinstance(cid, str) and cid.strip():
                    db.save_agent_session(task_id, "gemini", cid.strip())
                if etype == "step_update" and isinstance(ev.get("step_update"), dict):
                    su = ev["step_update"]
                    stype = str(su.get("step_type") or "").lower()
                    tdelta = su.get("text_delta") or ""
                    th_delta = su.get("thinking_delta") or su.get("thinking") or ""
                    if isinstance(th_delta, str) and th_delta.strip():
                        _activity_event(task_id, "gemini", "think", f"💭 思考：{th_delta.strip()[:120]}", phase="💭 正在深度思考...")
                    elif stype and stype not in ("user_input", "system_message", "agent_response"):
                        tlabel = su.get("tool_name") or su.get("name") or stype
                        if su.get("state") == "ACTIVE":
                            _activity_event(task_id, "gemini", "tool", f"🛠️ 执行：{tlabel}", phase=f"🛠️ 正在执行 {tlabel}...")
                    if isinstance(tdelta, str) and tdelta:
                        text_parts.append(tdelta)
                        _activity_set_text(task_id, "gemini", "".join(text_parts))
                elif etype in ("result", "final", "turn_complete"):
                    r_obj = ev.get("result")
                    if isinstance(r_obj, dict):
                        r = r_obj.get("response") or r_obj.get("text") or r_obj.get("content") or ""
                    else:
                        r = r_obj or ev.get("response") or ev.get("text") or ev.get("content") or ""
                    if isinstance(r, str) and r.strip():
                        final_text = r.strip()
                        _activity_set_text(task_id, "gemini", final_text)
                elif "think" in etype or ev.get("thinking"):
                    th = str(ev.get("thinking") or ev.get("text") or ev.get("content") or "").strip()
                    _activity_event(task_id, "gemini", "think", f"💭 思考：{th[:120]}", phase="💭 正在深度思考...")
                elif "tool" in etype:
                    tname = ev.get("name") or ev.get("tool") or etype
                    _activity_event(task_id, "gemini", "tool", f"🛠️ 工具：{tname}", phase=f"🛠️ 正在执行 {tname}...")
                else:
                    # Generic streaming text / assistant message extraction
                    msg = ev.get("message")
                    if isinstance(msg, dict):
                        for blk in msg.get("content") or []:
                            if isinstance(blk, dict):
                                if blk.get("type") == "thinking":
                                    _activity_event(task_id, "gemini", "think", f"💭 思考：{(blk.get('thinking') or '')[:120]}", phase="💭 正在思考...")
                                elif blk.get("type") == "text" and blk.get("text"):
                                    final_text = blk["text"]
                                    _activity_set_text(task_id, "gemini", final_text)
                    else:
                        chunk = ev.get("delta") or ev.get("text") or ev.get("content")
                        if isinstance(chunk, str) and chunk:
                            text_parts.append(chunk)
                            _activity_set_text(task_id, "gemini", "".join(text_parts))

            proc.wait(timeout=10)
        finally:
            _unregister_proc(task_id, "gemini", proc)
        t_err.join(timeout=3)
        err = "".join(stderr_chunks).strip()
        out = (final_text or "".join(text_parts)).strip()
        if proc.returncode == 0 and out:
            g_mod = cli_cfg.get("gemini_model") or "default"
            g_eff = cli_cfg.get("gemini_effort") or model_tier
            perm_tag = "🔒 只读" if readonly else "✏️ 工作区可写"
            badge = f"> 🏷️ 实测运行：`{g_mod}` · 思考强度：`{g_eff}` · 权限：`{perm_tag}`\n\n"
            return True, badge + out
        return False, err or out or "agy/gemini CLI 返回为空"

    if info["mode"] == "api_key" and cli_cfg["gemini_api_key"]:
        model = cli_cfg["gemini_api_model"]
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={cli_cfg['gemini_api_key']}"
        payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
        handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}) if proxy_url else urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(handler)
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with opener.open(req, timeout=min(60, timeout)) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts).strip()
        return (True, text) if text else (False, "Gemini API 返回为空")

    return False, (
        "NO_CLI: 本机暂未安装 `agy`/`gemini` 命令行且未填 Gemini API Key。"
        "你可点右侧「复制给 Gemini」在 Antigravity 窗口回复，或在顶部「⚙️ 群聊引擎」填入 CLI 路径或免费 Gemini API Key 解锁自动秒回。"
    )


def _run_single_agent(task_id: int, agent: str, latest_user_msg: str) -> None:
    try:
        detail = db.get_task_detail(task_id)
        cli_cfg = load_cli_config()
        clis = discover_clis()
        info = clis[agent]
        timeout = cli_cfg["timeout_seconds"]

        proxy_url = net_guard.resolve_proxy_url()
        env = net_guard.apply_proxy_env(proxy_url)
        env["CODEX_HOME"] = str(resolve_codex_home())
        wt_path = (detail.get("worktree_path") or "").strip()
        has_wt = bool(wt_path and Path(wt_path).is_dir())
        has_ws = bool(detail["workspace_path"] and Path(detail["workspace_path"]).is_dir())
        cwd = wt_path if has_wt else (detail["workspace_path"] if has_ws else str(db.get_agent_task_dir(agent, task_id)))
        can_write = (has_wt or has_ws) and cli_cfg.get("allow_workspace_write", True)
        readonly = not can_write
        if can_write or detail["status"] in ("NEGOTIATING", "PLANNING", "IMPLEMENTING", "REVIEWING", "DIAGNOSIS", "TESTING"):
            timeout = max(timeout, 600)
        prompt = _build_group_prompt(detail, agent, latest_user_msg, can_write=can_write)
        if has_wt:
            prompt += f"\n【隔离 Worktree 已绑定】当前运行目录已自动锁定为专属 Worktree：`{wt_path}`（三家 AI 共享此隔离目录，互不污染主分支）。\n"

        use_resume = bool(cli_cfg.get("enable_session_resume", True))
        session_id = db.get_agent_sessions(task_id).get(agent, "") if use_resume else ""
        if not session_id and (has_wt or has_ws):
            rmap = repo_map.build_repo_map(cwd, max_chars=3200)
            if rmap:
                prompt += f"\n\n{rmap}\n"

        _activity_start(
            task_id,
            agent,
            cli_cfg.get(f"{agent}_model", ""),
            cli_cfg.get(f"{agent}_effort", ""),
        )
        mode_note = "✏️ 工作区可写（全阶段）" if can_write else "🔒 只读安全模式"
        wt_note = f" · 🌳 Worktree" if has_wt else ""
        sess_note = f" · 🔗 续接会话" if session_id else " · 🆕 新会话"
        _activity_event(task_id, agent, "perm", f"{mode_note}{wt_note}{sess_note}")

        def _invoke(sid: str) -> tuple[bool, str]:
            if agent == "claude":
                if not info["available"]:
                    return False, "NO_CLAUDE"
                return _call_claude_cli(
                    task_id, info["path"], prompt, cwd, env, timeout, readonly,
                    model=cli_cfg.get("claude_model", ""),
                    effort=cli_cfg.get("claude_effort", ""),
                    session_id=sid,
                )
            if agent == "gpt":
                if not info["available"]:
                    return False, "NO_GPT"
                img_paths = _extract_image_attachments(latest_user_msg)
                return _call_codex_cli(
                    task_id, info["path"], prompt, cwd, env, timeout, readonly,
                    model=cli_cfg.get("gpt_model", ""),
                    effort=cli_cfg.get("gpt_effort", ""),
                    session_id="" if img_paths else sid,
                    image_paths=img_paths,
                )
            return _call_gemini_backend(
                task_id,
                info,
                cli_cfg,
                prompt,
                cwd,
                env,
                proxy_url,
                timeout,
                readonly=readonly,
                model_tier=detail.get("model_tier", "standard"),
                session_id=sid,
            )

        ok, reply = _invoke(session_id)
        if reply == "NO_CLAUDE":
            _activity_finish(task_id, agent, False, "未找到 claude.EXE")
            db.post_message(task_id, "system", "⚠️ 未找到 `claude.EXE`，请在右侧使用 MCP 口令联动 Claude。")
            return
        if reply == "NO_GPT":
            _activity_finish(task_id, agent, False, "未找到 codex.exe")
            db.post_message(task_id, "system", "⚠️ 未找到 `codex.exe`，请在右侧使用 MCP 口令联动 GPT/Codex。")
            return

        # If resuming a stale/expired session failed, clear it and cleanly retry once with a fresh session
        if not ok and session_id and not _looks_like_quota_error(reply):
            with _LOCK:
                was_k = (task_id, agent) in _KILLED_KEYS
            if not was_k:
                db.clear_agent_sessions(task_id, agent)
                _activity_event(task_id, agent, "perm", "🔄 原生会话已过期，自动切回新会话执行...")
                ok, reply = _invoke("")

        with _LOCK:
            was_killed = (task_id, agent) in _KILLED_KEYS
            _KILLED_KEYS.discard((task_id, agent))
        if was_killed:
            return

        _activity_finish(task_id, agent, ok, "" if ok else reply[:60])

        if not ok:
            if reply.startswith("NO_CLI:"):
                db.post_message(task_id, "system", f"ℹ️ **Gemini 自动回复提示**：{reply[7:].strip()}")
            elif _looks_like_quota_error(reply):
                db.report_quota_exhausted(task_id, agent, reason=reply[:240])
            else:
                db.post_message(task_id, "system", f"⚠️ `{agent.upper()}` 回复失败：{reply[:300]}")
            return

        # Parse optional [VOTE: ...] tag during NEGOTIATING to auto-populate Council Comparison & votes
        m_vote = VOTE_RE.search(reply)
        clean_reply = VOTE_RE.sub("", reply).strip()
        if m_vote and detail["status"] == "NEGOTIATING":
            try:
                db.submit_proposal(
                    task_id=task_id,
                    agent=agent,
                    preferred_role=m_vote.group(1),
                    confidence=int(m_vote.group(2)),
                    vote_commander=m_vote.group(3),
                    vote_implementer=m_vote.group(4),
                    vote_reviewer=m_vote.group(5),
                    plan_summary=clean_reply or reply,
                )
                return
            except Exception:
                pass

        db.post_message(task_id, agent, clean_reply or reply)
    except subprocess.TimeoutExpired:
        _activity_finish(task_id, agent, False, "响应超时")
        db.post_message(task_id, "system", f"⏳ `{agent.upper()}` 响应超时（已自动中止，绝不重试）。")
    except Exception as exc:
        _activity_finish(task_id, agent, False, str(exc))
        db.post_message(task_id, "system", f"⚠️ `{agent.upper()}` 调用异常：{exc}")
    finally:
        with _LOCK:
            if task_id in _ACTIVE_RUNS:
                _ACTIVE_RUNS[task_id].discard(agent)
                if not _ACTIVE_RUNS[task_id]:
                    _ACTIVE_RUNS.pop(task_id, None)


def dispatch_group_reply(task_id: int, latest_user_msg: str, target_agents: list[str] | None = None) -> list[str]:
    """Launches one background thread per target AI for parallel live group-chat replies."""
    cli_cfg = load_cli_config()
    targets = target_agents if target_agents is not None else parse_target_agents(latest_user_msg, cli_cfg)
    launched: list[str] = []
    with _LOCK:
        active = _ACTIVE_RUNS.setdefault(task_id, set())
        for ag in targets:
            if ag in active:
                continue  # Prevent overlapping calls to the same AI on same task
            active.add(ag)
            launched.append(ag)

    for ag in launched:
        threading.Thread(
            target=_run_single_agent,
            args=(task_id, ag, latest_user_msg),
            name=f"cli-{ag}-t{task_id}",
            daemon=True,
        ).start()
    return launched


def dispatch_council_discussion(task_id: int, topic: str = "", rounds: int = 2) -> dict[str, Any]:
    """
    Runs a bounded multi-round autonomous discussion among enabled AIs:
    - Round 1: All enabled AIs independently state their analysis & proposal.
    - Round 2: Each AI reads the OTHER AIs' Round-1 responses, critiques/responds by name,
      converges on a consensus, and casts final role votes -> transitions to AWAITING_APPROVAL
      so the Human Approval Gate appears ONLY after discussion completes.
    """
    rounds = max(1, min(3, int(rounds)))
    cli_cfg = load_cli_config()
    targets = [ag for ag in ("gemini", "claude", "gpt") if cli_cfg["auto_reply"].get(ag, True)]
    if not targets:
        return {"started": False, "message": "未开启任何 AI 的自动回应开关"}

    cancel_ev = threading.Event()
    with _LOCK:
        if _DISCUSSION_STATE.get(task_id, {}).get("active"):
            return {"started": False, "message": "该任务正在进行三方研讨，请等待当前轮次结束"}
        _DISCUSSION_CANCEL[task_id] = cancel_ev
        _DISCUSSION_STATE[task_id] = {
            "active": True,
            "round": 1,
            "total_rounds": rounds,
            "phase": "第 1 轮：三家独立发表观点与初步方案...",
            "targets": targets,
        }

    def _orchestrate() -> None:
        try:
            detail = db.get_task_detail(task_id)
            base_topic = (topic or "").strip() or f"{detail['title']}\n{detail['description']}"

            # Ensure task is in NEGOTIATING while AIs discuss so Approval Gate stays hidden
            with db.get_conn() as conn:
                conn.execute("UPDATE tasks SET status = 'NEGOTIATING', updated_at = ? WHERE id = ?", (db.now_str(), task_id))
                db.add_message(
                    conn,
                    task_id,
                    "system",
                    f"🗣️ **三方研讨启动（共 {rounds} 轮）**：第 1 轮独立发言 ➔ 第 2 轮互相点评收敛，讨论结束后自动交由你做最终决策。",
                    "discussion",
                )

            # Round 1: Independent parallel viewpoints
            r1_prompt = (
                f"【三方研讨 · 第 1/{rounds} 轮（独立发言）】\n"
                f"议题：{base_topic}\n"
                f"请先独立给出你的核心观点、推荐方案与风险点（简洁控制在 250 字内，暂不改代码）。"
            )
            r1_threads = []
            with _LOCK:
                _ACTIVE_RUNS.setdefault(task_id, set()).update(targets)
            for ag in targets:
                th = threading.Thread(target=_run_single_agent, args=(task_id, ag, r1_prompt), daemon=True)
                th.start()
                r1_threads.append(th)
            for th in r1_threads:
                th.join()

            if cancel_ev.is_set():
                return

            # Round 2..N: Mutual cross-critique & consensus convergence
            for rd in range(2, rounds + 1):
                if cancel_ev.is_set():
                    return
                with _LOCK:
                    _DISCUSSION_STATE[task_id]["round"] = rd
                    _DISCUSSION_STATE[task_id]["phase"] = f"第 {rd}/{rounds} 轮：三家互相阅读对方观点并点评收敛..."
                db.post_message(
                    task_id,
                    "system",
                    f"🔄 **进入第 {rd}/{rounds} 轮互相交流**：三家 AI 正在互相阅读彼此观点、点名回应分歧并收敛最终分工方案...",
                )
                r2_prompt = (
                    f"【三方研讨 · 第 {rd}/{rounds} 轮（互相交流与收敛）】\n"
                    f"请仔细阅读上方聊天记录中另外两位 AI 成员刚才的发言：\n"
                    f"1. 明确点名回应另外两家的观点（赞同哪里、质疑或补充哪里）；\n"
                    f"2. 提出收敛后的最终建议；\n"
                    f"3. 务必在末尾附带最终角色投票标记 [VOTE: role=..., conf=..., cmd=..., imp=..., rev=...] 供用户做最终拍板！"
                )
                r2_threads = []
                with _LOCK:
                    _ACTIVE_RUNS.setdefault(task_id, set()).update(targets)
                for ag in targets:
                    th = threading.Thread(target=_run_single_agent, args=(task_id, ag, r2_prompt), daemon=True)
                    th.start()
                    r2_threads.append(th)
                for th in r2_threads:
                    th.join()

            if not cancel_ev.is_set():
                # Discussion complete -> finalize recommended roles and open Human Approval Gate!
                cur = db.get_task_detail(task_id)
                if cur["status"] == "NEGOTIATING":
                    db.finalize_roles(task_id)
        finally:
            with _LOCK:
                _DISCUSSION_STATE[task_id] = {"active": False}
                _DISCUSSION_CANCEL.pop(task_id, None)

    threading.Thread(target=_orchestrate, name=f"discuss-t{task_id}", daemon=True).start()
    return {"started": True, "rounds": rounds, "targets": targets}


def dispatch_test_feedback_loop(
    task_id: int,
    test_cmd: str = "",
    auto_fix: bool = True,
    max_rounds: int = 2,
) -> dict[str, Any]:
    """
    Runs a test command in the task's bound worktree (or workspace).
    If tests fail and auto_fix=True, automatically feeds the failure output back to
    the implementer AI and re-runs tests, strictly capped at max_rounds (default 2).
    """
    detail = db.get_task_detail(task_id)
    wt = (detail.get("worktree_path") or "").strip()
    ws = (detail.get("workspace_path") or "").strip()
    cwd = wt if (wt and Path(wt).is_dir()) else (ws if (ws and Path(ws).is_dir()) else "")
    if not cwd:
        return {"started": False, "message": "当前任务未绑定有效工作区目录，无法运行测试"}

    cmd_str = (test_cmd or detail.get("test_cmd") or "").strip()
    if not cmd_str:
        # Auto-detect common Python test entrypoints
        if (Path(cwd) / "tests" / "test_e2e.py").is_file():
            cmd_str = f'"{sys.executable}" -X utf8 tests/test_e2e.py'
        elif (Path(cwd) / "tests").is_dir():
            cmd_str = f'"{sys.executable}" -X utf8 -m unittest discover -s tests'
        else:
            return {"started": False, "message": "未配置测试命令，请先输入要运行的测试命令（例如 pytest 或 python -m unittest）"}

    max_rounds = max(1, min(3, int(max_rounds)))
    target_agent = detail.get("implementer") or "gpt"

    def _run_loop() -> None:
        db.post_message(
            task_id,
            "system",
            f"🧪 **自动测试闭环启动**（目录：`{cwd}`，命令：`{cmd_str}`，失败自动回灌：`{'开（最多 ' + str(max_rounds) + ' 轮）' if auto_fix else '关'}`）",
        )
        for rd in range(1, max_rounds + 2):
            try:
                res = subprocess.run(
                    cmd_str,
                    cwd=cwd,
                    shell=True,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                )
                combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
                tail = "\n".join(combined.splitlines()[-35:])[:2400]
                if res.returncode == 0:
                    db.post_message(
                        task_id,
                        "system",
                        f"✅ **第 {rd} 轮自动测试全部通过**（退出码 0）：\n```text\n{tail or 'OK'}\n```",
                    )
                    return
                db.post_message(
                    task_id,
                    "system",
                    f"❌ **第 {rd} 轮自动测试失败**（退出码 {res.returncode}）：\n```text\n{tail or '(无输出)'}\n```",
                )
            except subprocess.TimeoutExpired:
                db.post_message(task_id, "system", f"⌛ 第 {rd} 轮测试运行超过 180 秒已中止。")
                return
            except Exception as exc:
                db.post_message(task_id, "system", f"⚠️ 运行测试异常：{exc}")
                return

            if not auto_fix or rd > max_rounds:
                if auto_fix:
                    db.post_message(task_id, "system", f"🛑 已达最大自动回灌修复轮次（{max_rounds} 轮），停止自动循环以保护额度，请人工介入查看。")
                return

            db.post_message(
                task_id,
                "system",
                f"🔁 **自动回灌第 {rd}/{max_rounds} 轮**：正在将失败日志喂给实施者 `{target_agent.upper()}` 定向修复...",
            )
            fix_prompt = (
                f"【自动测试失败回灌 · 第 {rd}/{max_rounds} 轮】\n"
                f"在工作目录 `{cwd}` 运行 `{cmd_str}` 失败（退出码 {res.returncode}），报错日志如下：\n"
                f"```text\n{tail}\n```\n"
                f"请直接定位根因并修复代码（严禁擅自 git commit/push），修完后简明汇报改了哪里。"
            )
            with _LOCK:
                _ACTIVE_RUNS.setdefault(task_id, set()).add(target_agent)
            _run_single_agent(task_id, target_agent, fix_prompt)

    threading.Thread(target=_run_loop, name=f"testloop-t{task_id}", daemon=True).start()
    return {"started": True, "test_cmd": cmd_str, "target_agent": target_agent, "max_rounds": max_rounds}
