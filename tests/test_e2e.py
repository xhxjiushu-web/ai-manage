#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end verification for AI-Manage v2.0 (preserves real user orchestrator.db!)."""

import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"D:\ai-manage")
sys.path.insert(0, str(ROOT))

from core import db, diagnostics, net_guard


def main() -> None:
    # 1. Verify non-destructive migration on real DB (never wipes user data!)
    db.init_db()
    real_tasks = db.list_tasks(include_archived=True)
    print(f"1_REAL_DB_MIGRATION_OK (preserved {len(real_tasks)} existing task(s))")

    # 2. Verify MCP stdio server tools/list (11 tools in v2.0)
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(ROOT / "mcp_server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    out_b, err_b = proc.communicate(("\n".join(json.dumps(r) for r in reqs) + "\n").encode("utf-8"), timeout=10)
    assert proc.returncode == 0, err_b.decode("utf-8", "replace")
    resps = [json.loads(ln) for ln in out_b.decode("utf-8").splitlines() if ln.strip()]
    tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
    assert len(tool_names) == 11 and "update_stage_plan" in tool_names and "list_task_files" in tool_names
    print("2_MCP_V2_11_TOOLS_OK")

    # 3. Verify v2.0 core features on isolated temporary DB
    tmp_db = Path(tempfile.gettempdir()) / "ai_manage_v2_test.db"
    if tmp_db.exists():
        tmp_db.unlink()
    try:
        rec = db.recommend_task_setup("重构登录架构", "需要全面重构系统架构")
        assert rec["model_tier"] == "deep" and rec["stage_template"] == "refactor"

        t = db.create_task(
            "V2自定义阶段测试",
            "测试自定义阶段、二轮互评、审批门与归档",
            custom_stages="调研 -> 编码 -> 安全审计",
            use_git_branch=False,
            db_path=tmp_db,
        )
        assert len(t["stages"]) == 3 and t["stages"][2]["label"] == "安全审计"

        # 3-AI vote -> AWAITING_APPROVAL
        db.submit_proposal(t["id"], "gemini", "commander", "方案G", 90, "gemini", "claude", "gpt", db_path=tmp_db)
        db.submit_proposal(t["id"], "claude", "implementer", "方案C", 95, "gemini", "claude", "gpt", db_path=tmp_db)
        t_voted = db.submit_proposal(t["id"], "gpt", "reviewer", "方案P", 88, "gemini", "claude", "gpt", db_path=tmp_db)
        assert t_voted["status"] == "AWAITING_APPROVAL"

        # Round-2 critique
        t_crit = db.start_critique_round(t["id"], "重点核查并发安全", db_path=tmp_db)
        assert t_crit["status"] == "NEGOTIATING" and t_crit["critique_round"] == 1

        # Approve & advance custom stages -> DONE
        db.approve_task(t["id"], start_stage="PLANNING", db_path=tmp_db)
        db.approve_task(t["id"], start_stage="IMPLEMENTING", db_path=tmp_db)
        st_names = [s["name"] for s in db.get_task_detail(t["id"], db_path=tmp_db)["stages"]]
        db.submit_handoff(t["id"], "claude", st_names[1], "编码完成", db_path=tmp_db)
        t_done = db.submit_handoff(t["id"], "gpt", st_names[2], "安全审计通过", approved=True, db_path=tmp_db)
        assert t_done["status"] == "DONE"

        # Analytics, archive, delete
        ana = db.get_analytics(db_path=tmp_db)
        assert ana["total_tasks"] == 1 and ana["done_tasks"] == 1
        t_arch = db.archive_task(t["id"], True, db_path=tmp_db)
        assert t_arch["archived"] == 1
        db.delete_task(t["id"], clean_dirs=True, db_path=tmp_db)
        # Clean result dir created by test
        if t_done.get("result_path") and Path(t_done["result_path"]).is_dir():
            shutil.rmtree(t_done["result_path"], ignore_errors=True)
        print("3_V2_STAGES_CRITIQUE_ANALYTICS_ARCHIVE_OK")
    finally:
        for suf in ("", "-wal", "-shm"):
            p = Path(str(tmp_db) + suf)
            if p.exists():
                p.unlink()

    # 4. Path-traversal protection check in diagnostics.read_preview_file
    blocked = False
    try:
        diagnostics.read_preview_file(r"C:\Windows\System32\drivers\etc\hosts")
    except ValueError:
        blocked = True
    assert blocked, "Path traversal check failed!"
    print("4_DIAGNOSTICS_SECURITY_OK")

    # 5. Live Web Server v2.0 probe
    web_proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(ROOT / "web_server.py"), "--skip-startup-probe", "--no-browser"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        time.sleep(0.8)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8765/", timeout=3) as r:
            assert r.status == 200 and "AI-Manage v2.0" in r.read().decode("utf-8")
        with opener.open("http://127.0.0.1:8765/api/analytics", timeout=3) as r:
            assert "agents" in json.loads(r.read().decode("utf-8"))
        with opener.open("http://127.0.0.1:8765/api/diagnostics", timeout=3) as r:
            diag = json.loads(r.read().decode("utf-8"))
            assert "clients" in diag and "proxy_probe" in diag
        print("5_WEB_V2_ENDPOINTS_OK")
    finally:
        web_proc.terminate()
        web_proc.wait(timeout=5)

    print("ALL_V2_E2E_TESTS_PASSED")


if __name__ == "__main__":
    main()
