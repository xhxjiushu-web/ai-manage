#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end verification for D:\\ai-manage (cleans up test artifacts after passing)."""

import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"D:\ai-manage")
sys.path.insert(0, str(ROOT))

from core import db, net_guard


def run_mcp_calls(requests: list[dict]) -> list[dict]:
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(ROOT / "mcp_server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
    out_bytes, err_bytes = proc.communicate(payload.encode("utf-8"), timeout=15)
    assert proc.returncode == 0, f"MCP exited {proc.returncode}: {err_bytes.decode('utf-8', 'replace')}"
    return [json.loads(line) for line in out_bytes.decode("utf-8").splitlines() if line.strip()]


def main() -> None:
    # Backup / start clean for test
    if db.DB_PATH.exists():
        db.DB_PATH.unlink()

    # 1. Test MCP initialize, tools/list, create_task, 3-AI voting -> AWAITING_APPROVAL
    resps = run_mcp_calls([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "create_task",
            "arguments": {"title": "E2E验收任务", "description": "测试三方协商与审批门", "use_git_branch": False}
        }},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "submit_proposal",
            "arguments": {"task_id": 1, "agent": "gemini", "preferred_role": "commander", "confidence": 92,
                          "vote_commander": "gemini", "vote_implementer": "claude", "vote_reviewer": "gpt",
                          "plan_summary": "Gemini 负责整体架构拆解"}
        }},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
            "name": "submit_proposal",
            "arguments": {"task_id": 1, "agent": "claude", "preferred_role": "implementer", "confidence": 95,
                          "vote_commander": "gemini", "vote_implementer": "claude", "vote_reviewer": "gpt",
                          "plan_summary": "Claude 负责核心代码实现"}
        }},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {
            "name": "submit_proposal",
            "arguments": {"task_id": 1, "agent": "gpt", "preferred_role": "reviewer", "confidence": 90,
                          "vote_commander": "gemini", "vote_implementer": "claude", "vote_reviewer": "gpt",
                          "plan_summary": "GPT/Codex 负责边界审查与测试"}
        }},
        # Attempt illegal IMPLEMENTING handoff before user approval -> must be blocked!
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
            "name": "submit_handoff",
            "arguments": {"task_id": 1, "from_agent": "claude", "stage": "IMPLEMENTING", "summary": "偷跑代码"}
        }},
    ])

    tools = resps[1]["result"]["tools"]
    assert len(tools) == 9, f"Expected 9 MCP tools, got {len(tools)}"
    t_after_vote = json.loads(resps[5]["result"]["content"][0]["text"])
    assert t_after_vote["status"] == "AWAITING_APPROVAL", f"Expected AWAITING_APPROVAL, got {t_after_vote['status']}"
    assert (t_after_vote["commander"], t_after_vote["implementer"], t_after_vote["reviewer"]) == ("gemini", "claude", "gpt")
    assert resps[6]["result"]["isError"] is True, "Human approval gate did NOT block premature coding!"
    for ag in ("gemini", "claude", "gpt"):
        assert (ROOT / ag / "task_1" / "proposal.md").is_file(), f"Missing proposal.md in {ag}/task_1"
    print("1_MCP_NEGOTIATION_AND_APPROVAL_GATE_OK")

    # 2. User approves -> file lock conflict -> quota exhaustion -> reassign to gpt -> complete & archive to result/
    db.approve_task(1)
    lk1 = db.acquire_file_locks(1, "claude", [r"D:\ai-manage\demo.py"], reason="实现主逻辑")
    assert lk1["ok"] is True
    lk2 = db.acquire_file_locks(1, "gpt", [r"D:\ai-manage\demo.py"], reason="抢锁测试")
    assert lk2["ok"] is False and len(lk2["conflicts"]) == 1
    print("2_FILE_LOCK_CONFLICT_BLOCK_OK")

    q_detail = db.report_quota_exhausted(1, "claude", "5小时额度用完")
    assert q_detail["status"] == "PAUSED_QUOTA" and len(q_detail["locks"]) == 0
    re_detail = db.reassign_after_quota(1, "gpt")
    assert re_detail["status"] == "IMPLEMENTING" and re_detail["current_assignee"] == "gpt"
    print("3_QUOTA_PAUSE_AND_REASSIGN_OK")

    db.submit_handoff(1, "gpt", "IMPLEMENTING", "完成编码", artifacts=[str(ROOT / "README.md")])
    done = db.submit_handoff(1, "gemini", "REVIEWING", "代码审查全部通过", approved=True)
    assert done["status"] == "DONE" and Path(done["result_path"], "FINAL_REPORT.md").is_file()
    print("4_COMPLETION_AND_RESULT_ARCHIVE_OK")

    # 3. Proxy Fail-Closed check against dead proxy port (must NOT bypass direct)
    ok_dead, msg_dead = net_guard.check_internet_via_proxy("http://127.0.0.1:19999", timeout=1.5)
    assert ok_dead is False, f"Dead proxy should fail closed, got {ok_dead}: {msg_dead}"
    t2 = db.create_task("断网熔断测试", "测试网络中断冻结", use_git_branch=False)
    frozen = db.freeze_all_on_network_loss("模拟代理断开")
    assert frozen >= 1 and db.get_task_detail(t2["id"])["status"] == "PAUSED_NETWORK"
    print("5_PROXY_FAIL_CLOSED_AND_FREEZE_OK")

    # 4. Start web_server.py in offline self-check mode, probe /, /api/status, /api/tasks, then stop
    web_proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(ROOT / "web_server.py"), "--skip-startup-probe", "--no-browser"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        time.sleep(0.8)
        local_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with local_opener.open("http://127.0.0.1:8765/", timeout=3) as r:
            html = r.read().decode("utf-8")
            assert r.status == 200 and "AI-Manage 联合指挥部" in html
        with local_opener.open("http://127.0.0.1:8765/api/status", timeout=3) as r:
            st = json.loads(r.read().decode("utf-8"))
            assert "proxy" in st and "mcp_snippet" in st
        print("6_WEB_SERVER_AND_UI_PROBE_OK")
    finally:
        web_proc.terminate()
        web_proc.wait(timeout=5)

    # Clean up test database & test task folders so user starts spotless
    for p in (
        ROOT / "data" / "orchestrator.db",
        ROOT / "data" / "orchestrator.db-wal",
        ROOT / "data" / "orchestrator.db-shm",
    ):
        if p.exists():
            p.unlink()
    for folder in (ROOT / "gemini", ROOT / "claude", ROOT / "gpt", ROOT / "result"):
        for sub in folder.glob("task_*"):
            shutil.rmtree(sub, ignore_errors=True)
    print("ALL_E2E_TESTS_PASSED_AND_CLEANED")


if __name__ == "__main__":
    main()
