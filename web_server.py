#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-Manage Local Web Command Center v2.0 (web_server.py)
- Strictly bound to 127.0.0.1.
- Fail-Closed ProxyWatchdog: freezes tasks & exits background on proxy/internet loss.
- Full v2.0 APIs: search/filter/archive/delete, custom stages, Round-2 critique,
  smart setup recommendation, file preview/open, Markdown export, analytics & diagnostics.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
BOOT_ID = uuid.uuid4().hex[:8]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core import cli_runner, db, diagnostics, git_ops, net_guard, repo_map, token_monitor

STATIC_INDEX = ROOT_DIR / "static" / "index.html"
MCP_SNIPPET_FILE = ROOT_DIR / "config" / "mcp_snippets.json"
GRAVITY_RAW_DIR = Path(r"D:\gravity\memory\raw")


def estimate_gemini_5h_tokens() -> dict[str, Any]:
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)
    total_out = 0
    total_in = 0
    if GRAVITY_RAW_DIR.is_dir():
        for p in GRAVITY_RAW_DIR.glob("*.jsonl"):
            try:
                if dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc) < cutoff:
                    continue
                with p.open("r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if '"PLANNER_RESPONSE"' not in line:
                            continue
                        step = json.loads(line)
                        ts_raw = (step.get("created_at") or "").replace("Z", "+00:00")
                        if ts_raw:
                            ts = dt.datetime.fromisoformat(ts_raw)
                            if ts < cutoff:
                                continue
                        total_in += int(step.get("input_tokens", 0) or 0)
                        total_out += int(step.get("output_tokens", 0) or 0)
            except Exception:
                continue
    return {"window": "5h", "input_tokens": total_in, "output_tokens": total_out}


def compute_stale_warnings(tasks: list[dict[str, Any]], stale_minutes: int) -> list[dict[str, Any]]:
    warnings = []
    now = dt.datetime.now()
    for t in tasks:
        if t.get("archived") or t["status"] in ("NEGOTIATING", "AWAITING_APPROVAL", "DONE", "PAUSED_QUOTA", "PAUSED_NETWORK"):
            continue
        hb = t.get("last_heartbeat_at") or t.get("updated_at") or ""
        try:
            last_dt = dt.datetime.strptime(hb, "%Y-%m-%d %H:%M:%S")
            elapsed = (now - last_dt).total_seconds() / 60.0
            if elapsed >= stale_minutes:
                warnings.append(
                    {
                        "task_id": t["id"],
                        "title": t["title"],
                        "assignee": t.get("current_assignee", ""),
                        "idle_minutes": int(elapsed),
                    }
                )
        except Exception:
            continue
    return warnings


class CommandCenterServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], watchdog: net_guard.ProxyWatchdog, cfg: dict) -> None:
        super().__init__(addr, RequestHandler)
        self.watchdog = watchdog
        self.cfg = cfg


class RequestHandler(BaseHTTPRequestHandler):
    server: CommandCenterServer

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            html = STATIC_INDEX.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/api/status":
            tasks = db.list_tasks(include_archived=False)
            stale_min = int(self.server.cfg.get("quota_monitor", {}).get("stale_heartbeat_minutes", 10))
            snippet = diagnostics.build_local_mcp_snippet()
            usage = token_monitor.collect_all_token_usage()
            self._send_json(
                {
                    "version": "4.7.0",
                    "boot_id": BOOT_ID,
                    "proxy": self.server.watchdog.last_status,
                    "locks_count": len(db.list_all_locks()),
                    "tasks_count": len(tasks),
                    "stale_warnings": compute_stale_warnings(tasks, stale_min),
                    "gemini_5h_estimate": estimate_gemini_5h_tokens(),
                    "token_summary": {
                        ag: {
                            "out_5h": usage["providers"][ag]["windows"]["5h"]["output"],
                            "rem_5h": usage["providers"][ag]["remaining_pct_5h"],
                            "rem_7d": usage["providers"][ag]["remaining_pct_7d"],
                        }
                        for ag in ("gemini", "claude", "gpt")
                    },
                    "mcp_snippet": snippet,
                    "root_dir": str(ROOT_DIR),
                }
            )
            return

        if path == "/api/token-usage":
            self._send_json(token_monitor.collect_all_token_usage())
            return

        if path == "/api/analytics":
            data = db.get_analytics()
            data["token_usage"] = token_monitor.collect_all_token_usage()
            data["quality_eval"] = diagnostics.compute_quality_evaluation()
            self._send_json(data)
            return

        if path == "/api/cli-config":
            self._send_json(
                {
                    "config": cli_runner.load_cli_config(),
                    "discovered": cli_runner.discover_clis(),
                    "models": cli_runner.get_available_models(),
                }
            )
            return

        if path == "/api/diagnostics":
            self._send_json(
                {
                    "clients": diagnostics.check_three_clients_mcp(),
                    "proxy_probe": diagnostics.measure_proxy_latency(),
                    "mcp_snippet": diagnostics.build_local_mcp_snippet(),
                }
            )
            return

        if path == "/api/tasks":
            qs = urllib.parse.parse_qs(parsed.query)
            st = qs.get("status", [None])[0]
            q = qs.get("q", [""])[0]
            inc_arch = qs.get("include_archived", ["0"])[0] in ("1", "true")
            self._send_json({"tasks": db.list_tasks(status=st, include_archived=inc_arch, query=q)})
            return

        if path == "/api/search":
            qs = urllib.parse.parse_qs(parsed.query)
            q = qs.get("q", [""])[0]
            self._send_json({"results": diagnostics.search_all_messages(q)})
            return

        m_files = re.fullmatch(r"/api/tasks/(\d+)/files", path)
        if m_files:
            self._send_json({"files": diagnostics.list_task_files(int(m_files.group(1)))})
            return

        m_diff = re.fullmatch(r"/api/tasks/(\d+)/diff", path)
        if m_diff:
            try:
                d = db.get_task_detail(int(m_diff.group(1)))
                eff_ws = d.get("worktree_path") or d.get("workspace_path") or ""
                self._send_json(git_ops.get_detailed_diff(eff_ws))
            except Exception as exc:
                self._send_json({"ok": False, "message": str(exc), "files": [], "worktrees": []}, 400)
            return

        m_report = re.fullmatch(r"/api/tasks/(\d+)/report", path)
        if m_report:
            try:
                self._send_json(diagnostics.build_task_report(int(m_report.group(1))))
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            return

        m_rmap = re.fullmatch(r"/api/tasks/(\d+)/repo-map", path)
        if m_rmap:
            try:
                d = db.get_task_detail(int(m_rmap.group(1)))
                eff_ws = d.get("worktree_path") or d.get("workspace_path") or ""
                self._send_json({"ok": True, "repo_map": repo_map.build_repo_map(eff_ws)})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            return

        m_pr = re.fullmatch(r"/api/tasks/(\d+)/pr-draft", path)
        if m_pr:
            try:
                self._send_json(diagnostics.build_pr_draft(int(m_pr.group(1))))
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            return

        m_task = re.fullmatch(r"/api/tasks/(\d+)", path)
        if m_task:
            try:
                tid = int(m_task.group(1))
                detail = db.get_task_detail(tid)
                detail["typing_agents"] = cli_runner.get_typing_agents(tid)
                detail["discussion"] = cli_runner.get_discussion_state(tid)
                detail["live_activity"] = cli_runner.get_live_activity(tid)
                self._send_json(detail)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 404)
            return

        if path == "/api/locks":
            self._send_json({"locks": db.list_all_locks()})
            return

        self._send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()

            if path == "/api/token-budgets":
                token_monitor.save_budgets(body)
                self._send_json(token_monitor.collect_all_token_usage())
                return

            if path == "/api/cli-config":
                updated = cli_runner.save_cli_config(body)
                self._send_json(
                    {
                        "config": updated,
                        "discovered": cli_runner.discover_clis(),
                        "models": cli_runner.get_available_models(),
                    }
                )
                return

            if path == "/api/recommend":
                self._send_json(db.recommend_task_setup(body.get("title", ""), body.get("description", "")))
                return

            if path == "/api/recommend-tool":
                self._send_json(diagnostics.recommend_tool_and_model(body.get("title", ""), body.get("description", "")))
                return

            if path == "/api/github/import-issue":
                t = diagnostics.import_github_issue(body.get("url", ""), body.get("workspace_path", ""))
                self._send_json(t, 201)
                return

            if path == "/api/files/preview":
                self._send_json(diagnostics.read_preview_file(body.get("path", "")))
                return

            if path == "/api/open-folder":
                ok, msg = diagnostics.open_local_folder(body.get("path", ""))
                self._send_json({"ok": ok, "message": msg}, 200 if ok else 400)
                return

            if path == "/api/tasks":
                t = db.create_task(
                    title=body["title"],
                    description=body["description"],
                    workspace_path=body.get("workspace_path", ""),
                    mode=body.get("mode", "council"),
                    model_tier=body.get("model_tier", "standard"),
                    use_git_branch=bool(body.get("use_git_branch", True)),
                    single_agent=body.get("single_agent", ""),
                    stage_template=body.get("stage_template", "standard"),
                    custom_stages=body.get("custom_stages"),
                )
                if body.get("auto_trigger", True):
                    targets = [t["implementer"]] if t["mode"] == "single" and t["implementer"] else None
                    t["launched"] = cli_runner.dispatch_group_reply(t["id"], f"{t['title']}\n{t['description']}", target_agents=targets)
                t["typing_agents"] = cli_runner.get_typing_agents(t["id"])
                self._send_json(t, 201)
                return

            if path == "/api/locks/force-release":
                res = db.release_file_locks(file_paths=body.get("file_paths"), task_id=body.get("task_id"), force=True)
                self._send_json(res)
                return

            if path == "/api/shutdown":
                self._send_json({"ok": True, "message": "正在安全退出后台服务..."})
                threading.Thread(target=self._graceful_exit, daemon=True).start()
                return

            if path == "/api/restart":
                self._send_json({"ok": True, "message": "正在重启后台服务，请稍候..."})
                threading.Thread(target=self._graceful_restart, daemon=True).start()
                return

            if path == "/api/kill-all":
                tid = body.get("task_id")
                res = cli_runner.kill_all_agents(int(tid) if tid is not None else None)
                self._send_json({"ok": True, **res})
                return

            m = re.fullmatch(r"/api/tasks/(\d+)/([a-z-]+)", path)
            if m:
                tid = int(m.group(1))
                action = m.group(2)
                if action == "message":
                    sender = body.get("sender", "user")
                    atts = body.get("attachments") or []
                    raw_content = body["content"]
                    if atts:
                        att_lines = "\n".join(
                            f"- [{'🖼️ 截图' if a.get('is_image') else '📎 文件'}] `{a.get('path')}`"
                            for a in atts if isinstance(a, dict) and a.get("path")
                        )
                        if att_lines:
                            raw_content = f"{raw_content}\n\n**附带本地文件**：\n{att_lines}"
                    detail = db.post_message(tid, sender, raw_content)
                    launched = []
                    if sender == "user" and body.get("trigger_auto_reply", True):
                        launched = cli_runner.dispatch_group_reply(tid, raw_content)
                    detail["launched"] = launched
                    detail["typing_agents"] = cli_runner.get_typing_agents(tid)
                    self._send_json(detail)
                    return
                if action == "upload":
                    res = diagnostics.save_task_attachment(
                        tid,
                        filename=body.get("filename", "attachment.png"),
                        content_b64=body.get("content_b64", ""),
                    )
                    self._send_json(res, 201)
                    return
                if action == "finalize":
                    self._send_json(
                        db.finalize_roles(
                            tid,
                            commander=body.get("commander", ""),
                            implementer=body.get("implementer", ""),
                            reviewer=body.get("reviewer", ""),
                        )
                    )
                    return
                if action == "approve":
                    self._send_json(
                        db.approve_task(
                            tid,
                            commander=body.get("commander", ""),
                            implementer=body.get("implementer", ""),
                            reviewer=body.get("reviewer", ""),
                            note=body.get("note", ""),
                            start_stage=body.get("start_stage", "IMPLEMENTING"),
                        )
                    )
                    return
                if action == "discuss":
                    res = cli_runner.dispatch_council_discussion(
                        tid,
                        topic=body.get("topic", ""),
                        rounds=int(body.get("rounds", 2)),
                    )
                    detail = db.get_task_detail(tid)
                    detail["discussion"] = cli_runner.get_discussion_state(tid)
                    detail["typing_agents"] = cli_runner.get_typing_agents(tid)
                    self._send_json({"ok": res.get("started", False), "info": res, "task": detail})
                    return
                if action == "stop-discuss":
                    stopped = cli_runner.stop_discussion(tid)
                    self._send_json({"ok": stopped})
                    return
                if action == "critique":
                    detail = db.start_critique_round(tid, focus_note=body.get("focus_note", ""))
                    if body.get("auto_trigger", True):
                        cli_runner.dispatch_group_reply(
                            tid,
                            f"请审阅另外两家 AI 的方案，指出漏洞并给出更新后的方案与角色投票。{body.get('focus_note', '')}",
                        )
                    detail["typing_agents"] = cli_runner.get_typing_agents(tid)
                    self._send_json(detail)
                    return
                if action == "stages":
                    self._send_json(db.update_stage_plan(tid, stages=body.get("stages", "")))
                    return
                if action == "status":
                    self._send_json(db.set_task_status(tid, status=body.get("status", ""), note=body.get("note", "")))
                    return
                if action == "archive":
                    self._send_json(db.archive_task(tid, archived=bool(body.get("archived", True))))
                    return
                if action == "delete":
                    self._send_json(db.delete_task(tid, clean_dirs=bool(body.get("clean_dirs", True))))
                    return
                if action == "export":
                    self._send_json(diagnostics.export_task_markdown(tid))
                    return
                if action == "quota-exhausted":
                    self._send_json(
                        db.report_quota_exhausted(
                            tid,
                            agent=body["agent"],
                            reason=body.get("reason", "用户手动标记额度耗尽"),
                        )
                    )
                    return
                if action == "reassign":
                    self._send_json(db.reassign_after_quota(tid, new_agent=body["new_agent"]))
                    return
                if action == "resume":
                    self._send_json(db.resume_from_network_pause(tid))
                    return
                if action == "git-merge":
                    d = db.get_task_detail(tid)
                    ok, msg = git_ops.merge_task_branch(
                        d["workspace_path"], d["git_branch"], tid, worktree_path=d.get("worktree_path", "")
                    )
                    if ok and d.get("worktree_path"):
                        with db.get_conn() as conn:
                            conn.execute("UPDATE tasks SET worktree_path = '' WHERE id = ?", (tid,))
                    db.post_message(tid, "system", f"🌿 Git 合并结果：{msg}")
                    self._send_json({"ok": ok, "message": msg, "task": db.get_task_detail(tid)})
                    return
                if action == "git-rollback":
                    d = db.get_task_detail(tid)
                    ok, msg = git_ops.rollback_task_branch(
                        d["workspace_path"], d["git_branch"], worktree_path=d.get("worktree_path", "")
                    )
                    if ok and d.get("worktree_path"):
                        with db.get_conn() as conn:
                            conn.execute("UPDATE tasks SET worktree_path = '', git_branch = '' WHERE id = ?", (tid,))
                    db.post_message(tid, "system", f"↩️ Git 回滚结果：{msg}")
                    self._send_json({"ok": ok, "message": msg, "task": db.get_task_detail(tid)})
                    return
                if action == "bind-worktree":
                    ok, wt_path, msg = db.bind_task_worktree(tid, agent=body.get("agent", "task"))
                    self._send_json({"ok": ok, "path": wt_path, "message": msg, "task": db.get_task_detail(tid)}, 200 if ok else 400)
                    return
                if action == "clear-sessions":
                    db.clear_agent_sessions(tid, agent=body.get("agent", ""))
                    db.post_message(tid, "system", "🧹 已重置该任务的 AI 原生会话上下文，下次发言将开启全新会话。")
                    self._send_json({"ok": True})
                    return
                if action == "run-tests":
                    tcmd = (body.get("test_cmd") or "").strip()
                    if tcmd:
                        db.set_task_test_cmd(tid, tcmd)
                    res = cli_runner.dispatch_test_feedback_loop(
                        tid,
                        test_cmd=tcmd,
                        auto_fix=bool(body.get("auto_fix", True)),
                        max_rounds=int(body.get("max_rounds", 2)),
                    )
                    self._send_json(res, 200 if res.get("started") else 400)
                    return
                if action == "retry-agent":
                    res = cli_runner.retry_single_agent(
                        tid,
                        agent=body.get("agent", ""),
                        custom_prompt=body.get("prompt", ""),
                    )
                    self._send_json(res, 200 if res.get("started") else 400)
                    return
                if action == "redirect":
                    res = cli_runner.redirect_running_agent(
                        tid,
                        agent=body.get("agent", ""),
                        instruction=body.get("instruction", ""),
                    )
                    self._send_json(res, 200 if res.get("started") else 400)
                    return
                if action == "worktree-create":
                    d = db.get_task_detail(tid)
                    ok, wt_path, msg = git_ops.create_task_worktree(
                        d.get("workspace_path", ""), tid, agent=body.get("agent", "shared")
                    )
                    if ok:
                        db.post_message(tid, "system", f"🌳 Worktree 隔离：{msg}")
                    self._send_json({"ok": ok, "path": wt_path, "message": msg}, 200 if ok else 400)
                    return
                if action == "worktree-remove":
                    d = db.get_task_detail(tid)
                    ok, msg = git_ops.remove_worktree(d.get("workspace_path", ""), body.get("path", ""))
                    if ok:
                        db.post_message(tid, "system", f"🧹 Worktree 清理：{msg}")
                    self._send_json({"ok": ok, "message": msg}, 200 if ok else 400)
                    return

            self._send_json({"error": "Not found"}, 404)
        except Exception as exc:
            self._send_json({"error": str(exc)}, 400)

    def _graceful_exit(self) -> None:
        self.server.watchdog.stop()
        self.server.shutdown()
        os._exit(0)

    def _graceful_restart(self) -> None:
        time.sleep(0.2)
        self.server.watchdog.stop()
        self.server.shutdown()
        self.server.server_close()
        cmd = [sys.executable, "-X", "utf8", str(ROOT_DIR / "web_server.py"), "--no-browser", "--skip-startup-probe"]
        flags = 0
        if os.name == "nt":
            flags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
        subprocess.Popen(
            cmd,
            cwd=str(ROOT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
        os._exit(0)


def show_windows_alert(title: str, message: str) -> None:
    try:
        # MB_OK | MB_ICONWARNING | MB_TOPMOST
        ctypes.windll.user32.MessageBoxW(0, message, title, 0x00000030 | 0x00040000)
    except Exception:
        pass


def launch_desktop_app_window(url: str) -> subprocess.Popen | None:
    """Launches a standalone frameless desktop app window via Edge/Chrome --app mode."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    browser_exe = next((p for p in candidates if Path(p).is_file()), None)
    if not browser_exe:
        browser_exe = shutil.which("msedge") or shutil.which("chrome")
    if browser_exe:
        profile_dir = ROOT_DIR / "data" / "app_window_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            return subprocess.Popen(
                [
                    browser_exe,
                    f"--app={url}",
                    "--window-size=1440,900",
                    f"--user-data-dir={profile_dir}",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
    webbrowser.open(url)
    return None


def main() -> None:
    db.init_db()
    cfg = net_guard.load_config()
    host = cfg.get("host", "127.0.0.1")
    port = int(cfg.get("port", 8765))
    enforce_proxy = bool(cfg.get("proxy", {}).get("enforce_proxy_only", True))
    skip_probe = "--skip-startup-probe" in sys.argv
    no_browser = "--no-browser" in sys.argv

    server_ref: list[CommandCenterServer] = []
    app_proc_ref: list[subprocess.Popen | None] = [None]

    def on_network_trip(reason: str) -> None:
        frozen = db.freeze_all_on_network_loss(reason)
        msg = f"{reason}\n\n已安全冻结 {frozen} 个进行中任务并释放文件锁，AI-Manage 后台与桌面窗口即将自动退出。"
        print(f"\n[熔断退出] {msg}")
        if app_proc_ref[0] is not None:
            try:
                app_proc_ref[0].terminate()
            except Exception:
                pass
        if not no_browser:
            show_windows_alert("AI-Manage 代理/断网安全熔断", msg)
        if server_ref:
            try:
                server_ref[0].shutdown()
            except Exception:
                pass
        os._exit(2)

    watchdog = net_guard.ProxyWatchdog(on_trip=on_network_trip, cfg=cfg)
    if enforce_proxy and not skip_probe:
        ok, msg = watchdog.check_once()
        if not ok:
            net_guard.write_log(f"STARTUP BLOCKED: {msg}")
            alert_text = (
                f"启动中止：未检测到可用代理或外网不可达！\n\n"
                f"当前检测代理：{watchdog.proxy_url or '(未配置)'}\n"
                f"原因：{msg}\n\n"
                f"为防止裸连触发风控，中枢已拒绝启动。请先开启代理后再重新打开。"
            )
            print("=" * 62)
            print(alert_text)
            print("=" * 62)
            if not no_browser:
                show_windows_alert("AI-Manage 启动安全拦截", alert_text)
            sys.exit(2)
        watchdog.start()
    else:
        watchdog.last_status = {
            "ok": True,
            "proxy_url": watchdog.proxy_url,
            "message": "离线自检模式（跳过外网探测）" if skip_probe else "代理检测未启用",
            "checked_at": db.now_str(),
            "consecutive_failures": 0,
        }

    srv = CommandCenterServer((host, port), watchdog=watchdog, cfg=cfg)
    server_ref.append(srv)
    url = f"http://{host}:{port}"
    print("=" * 62)
    print(f"  AI-Manage v2.1 独立桌面指挥部已启动: {url}")
    print(f"  代理守卫: {watchdog.proxy_url} ({watchdog.last_status['message']})")
    print("  安全特性: 仅监听本机 127.0.0.1 | 断网/断代理弹窗告警并自动退出")
    print("=" * 62)

    if not no_browser:
        def _open() -> None:
            app_proc_ref[0] = launch_desktop_app_window(url)
        threading.Timer(0.6, _open).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        watchdog.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
