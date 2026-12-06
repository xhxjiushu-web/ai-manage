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

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

from core import db, net_guard

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "config.json"

_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[int, set[str]] = {}
_DISCUSSION_STATE: dict[int, dict[str, Any]] = {}
_DISCUSSION_CANCEL: dict[int, threading.Event] = {}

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
        "timeout_seconds": int(cli.get("timeout_seconds", 120)),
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
    for key in (
        "gemini_model", "gemini_effort",
        "claude_model", "claude_effort",
        "gpt_model", "gpt_effort",
        "gemini_cmd", "gemini_api_key", "gemini_api_model",
    ):
        if key in updates and updates[key] is not None:
            cli[key] = str(updates[key]).strip()
    if "timeout_seconds" in updates:
        cli["timeout_seconds"] = max(20, min(300, int(updates["timeout_seconds"])))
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


def _build_group_prompt(detail: dict[str, Any], agent: str, latest_user_msg: str) -> str:
    recent_msgs = detail.get("messages", [])[-12:]
    history_lines = []
    for m in recent_msgs:
        history_lines.append(f"[{m['sender'].upper()}]: {m['content'][:600]}")
    history_text = "\n".join(history_lines)

    negotiating_hint = ""
    if detail["status"] == "NEGOTIATING":
        negotiating_hint = (
            "\n当前任务处于【三方纯文字自协商阶段】：严禁调用任何终端命令(run_command)、严禁读写或扫描本地文件，请直接用纯文字作答！\n"
            "请在简洁回答用户问题/给出方案要点后，在回复最末行附带一行标准角色投票标记：\n"
            "[VOTE: role=<commander|implementer|reviewer>, conf=<1-100>, cmd=<gemini|claude|gpt>, imp=<gemini|claude|gpt>, rev=<gemini|claude|gpt>]\n"
        )
    else:
        negotiating_hint = "\n【群聊模式约束】如非用户明确要求改代码，请不要调用终端命令或工具，直接用纯文字回复。\n"

    return (
        f"你现在是 AI-Manage 多 AI 联合群聊中的成员 `{agent.upper()}`（同群成员还有 Gemini、Claude、GPT/Codex 和用户）。\n"
        f"任务 #{detail['id']}：{detail['title']}\n"
        f"任务状态：{detail['status']} | 工作区：{detail['workspace_path'] or '未绑定（纯讨论）'}\n"
        f"原始需求：{detail['description']}\n"
        f"近期群聊记录：\n{history_text}\n\n"
        f"用户刚刚在群里说：{latest_user_msg}\n"
        f"要求：用简体中文直接、简洁、专业地回应（控制在 300 字以内，除非用户明确要求长文）。"
        f"{negotiating_hint}"
    )


def _call_claude_cli(binary: str, prompt: str, cwd: str, env: dict[str, str], timeout: int, readonly: bool, model: str = "", effort: str = "") -> tuple[bool, str]:
    cmd = [binary, "-p", "--output-format", "text"]
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if readonly:
        cmd.extend(["--permission-mode", "plan"])
    res = subprocess.run(
        cmd,
        input=prompt,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    out = (res.stdout or "").strip()
    err = (res.stderr or "").strip()
    if res.returncode != 0:
        return False, err or out or f"claude exited with code {res.returncode}"
    badge = f"> 🏷️ 实测运行：`{model or 'default'}` · 思考强度：`{effort or 'default'}`\n\n"
    return True, badge + out


def _call_codex_cli(binary: str, prompt: str, cwd: str, env: dict[str, str], timeout: int, readonly: bool, model: str = "", effort: str = "") -> tuple[bool, str]:
    tmp_out = Path(tempfile.gettempdir()) / f"codex_reply_{os.getpid()}_{threading.get_ident()}.txt"
    try:
        cmd = [binary, "exec", "--skip-git-repo-check", "-o", str(tmp_out)]
        if model:
            cmd.extend(["-m", model])
        if effort:
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
        if readonly:
            cmd.extend(["--sandbox", "read-only"])
        cmd.append("-")
        res = subprocess.run(
            cmd,
            input=prompt,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        file_text = tmp_out.read_text(encoding="utf-8", errors="replace").strip() if tmp_out.is_file() else ""
        stdout_text = (res.stdout or "").strip()
        stderr_text = (res.stderr or "").strip()
        reply = file_text or stdout_text
        if res.returncode != 0 and not reply:
            return False, stderr_text or f"codex exited with code {res.returncode}"
        if not reply:
            return False, stderr_text or "codex 返回为空"
        # Extract actual model & reasoning effort reported by codex CLI header
        m_mod = re.search(r"(?im)^model:\s*(.+)$", stderr_text)
        m_eff = re.search(r"(?im)^reasoning effort:\s*(.+)$", stderr_text)
        real_mod = m_mod.group(1).strip() if m_mod else (model or "default")
        real_eff = m_eff.group(1).strip() if m_eff else (effort or "default")
        badge = f"> 🏷️ 实测运行：`{real_mod}` · 思考强度：`{real_eff}`\n\n"
        return True, badge + reply
    finally:
        if tmp_out.is_file():
            try:
                tmp_out.unlink()
            except Exception:
                pass


def _call_gemini_backend(
    info: dict[str, Any],
    cli_cfg: dict[str, Any],
    prompt: str,
    cwd: str,
    env: dict[str, str],
    proxy_url: str,
    timeout: int,
    readonly: bool = True,
    model_tier: str = "standard",
) -> tuple[bool, str]:
    if info["mode"] == "cli" and info["path"]:
        bin_path = info["path"]
        is_agy = "agy" in Path(bin_path).name.lower()
        if is_agy:
            effort = cli_cfg.get("gemini_effort") or {"fast": "low", "standard": "medium", "deep": "high"}.get(model_tier, "low")
            cmd = [bin_path, "-p", prompt, "--output-format", "text", "--disable-slash-commands", "--effort", effort]
            if cli_cfg.get("gemini_model"):
                cmd.extend(["--model", cli_cfg["gemini_model"]])
        else:
            cmd = [bin_path, "-p", prompt]
        res = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if res.returncode == 0 and out:
            g_mod = cli_cfg.get("gemini_model") or "default"
            g_eff = cli_cfg.get("gemini_effort") or model_tier
            badge = f"> 🏷️ 实测运行：`{g_mod}` · 思考强度：`{g_eff}`\n\n"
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
        cwd = detail["workspace_path"] if (detail["workspace_path"] and Path(detail["workspace_path"]).is_dir()) else str(db.get_agent_task_dir(agent, task_id))
        readonly = detail["status"] in ("NEGOTIATING", "AWAITING_APPROVAL", "REVIEWING") or not detail["workspace_path"]
        prompt = _build_group_prompt(detail, agent, latest_user_msg)

        if agent == "claude":
            if not info["available"]:
                db.post_message(task_id, "system", "⚠️ 未找到 `claude.EXE`，请在右侧使用 MCP 口令联动 Claude。")
                return
            ok, reply = _call_claude_cli(
                info["path"], prompt, cwd, env, timeout, readonly,
                model=cli_cfg.get("claude_model", ""),
                effort=cli_cfg.get("claude_effort", ""),
            )
        elif agent == "gpt":
            if not info["available"]:
                db.post_message(task_id, "system", "⚠️ 未找到 `codex.exe`，请在右侧使用 MCP 口令联动 GPT/Codex。")
                return
            ok, reply = _call_codex_cli(
                info["path"], prompt, cwd, env, timeout, readonly,
                model=cli_cfg.get("gpt_model", ""),
                effort=cli_cfg.get("gpt_effort", ""),
            )
        else:
            ok, reply = _call_gemini_backend(
                info,
                cli_cfg,
                prompt,
                cwd,
                env,
                proxy_url,
                timeout,
                readonly=readonly,
                model_tier=detail.get("model_tier", "standard"),
            )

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
        db.post_message(task_id, "system", f"⏳ `{agent.upper()}` 响应超时（已自动中止，绝不重试）。")
    except Exception as exc:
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
