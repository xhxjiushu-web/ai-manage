#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-Manage One-Click Universal MCP Installer (setup_mcp.py)
Automatically detects the current machine's Python executable and AI-Manage install
folder, then registers the local stdio MCP server into:
  1. Antigravity / Gemini (~/.gemini/antigravity/mcp_config.json & skills.json)
  2. Claude Code / VS Code Claude (~/.claude.json)
  3. Codex / GPT ($CODEX_HOME/config.toml or ~/.codex/config.toml)

Safe & idempotent: preserves all existing MCP servers and settings.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
PY_EXE = sys.executable
MCP_SCRIPT = str(ROOT_DIR / "mcp_server.py")
SKILLS_DIR = str(ROOT_DIR / "skills").replace("\\", "/")


def _load_json(path: Path) -> dict:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def setup_antigravity() -> str:
    home = Path.home()
    mcp_path = home / ".gemini" / "antigravity" / "mcp_config.json"
    cfg = _load_json(mcp_path)
    servers = cfg.setdefault("mcpServers", {})
    servers["ai-manage"] = {
        "command": PY_EXE,
        "args": ["-X", "utf8", MCP_SCRIPT],
    }
    _save_json(mcp_path, cfg)

    skills_path = home / ".gemini" / "config" / "skills.json"
    scfg = _load_json(skills_path)
    entries = scfg.setdefault("entries", [])
    if not any(isinstance(e, dict) and e.get("path") == SKILLS_DIR for e in entries):
        entries.append({"path": SKILLS_DIR})
        _save_json(skills_path, scfg)
    return f"Antigravity / Gemini OK -> {mcp_path}"


def setup_claude() -> str:
    claude_json = Path.home() / ".claude.json"
    cfg = _load_json(claude_json)
    servers = cfg.setdefault("mcpServers", {})
    servers["ai-manage"] = {
        "type": "stdio",
        "command": PY_EXE,
        "args": ["-X", "utf8", MCP_SCRIPT],
    }
    _save_json(claude_json, cfg)
    return f"Claude Code OK -> {claude_json}"


def setup_codex() -> str:
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    if not codex_home.is_dir() and Path(r"D:\app\codex-home").is_dir():
        codex_home = Path(r"D:\app\codex-home")
    toml_path = codex_home / "config.toml"
    toml_path.parent.mkdir(parents=True, exist_ok=True)
    txt = toml_path.read_text(encoding="utf-8", errors="replace") if toml_path.is_file() else ""
    py_esc = PY_EXE.replace("\\", "\\\\")
    script_esc = MCP_SCRIPT.replace("\\", "\\\\")
    block = (
        "\n[mcp_servers.ai-manage]\n"
        f'command = "{py_esc}"\n'
        f'args = ["-X", "utf8", "{script_esc}"]\n'
    )
    if "[mcp_servers.ai-manage]" not in txt:
        toml_path.write_text(txt.rstrip() + "\n" + block, encoding="utf-8")
        return f"Codex / GPT OK (added) -> {toml_path}"
    return f"Codex / GPT OK (already configured) -> {toml_path}"


def main() -> None:
    print(f"AI-Manage 安装目录: {ROOT_DIR}")
    print(f"检测到 Python 路径: {PY_EXE}")
    print("-" * 50)
    for fn in (setup_antigravity, setup_claude, setup_codex):
        try:
            print("  ✅", fn())
        except Exception as exc:
            print(f"  ⚠️ {fn.__name__} 跳过: {exc}")
    print("-" * 50)
    print("完成！重启你的 IDE / CLI 后，即可通过 ai-manage MCP 联动三端。")


if __name__ == "__main__":
    main()
