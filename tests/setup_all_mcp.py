#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Safely registers D:\\ai-manage\\mcp_server.py across Antigravity, Claude Code, and Codex."""

import json
import shutil
import tomllib
from pathlib import Path

home = Path.home()
backup_dir = Path(r"D:\ai-manage\data\config_backups")
backup_dir.mkdir(parents=True, exist_ok=True)

PY_EXE = r"D:\pythondevelop\Python314\python.exe"
MCP_SCRIPT = r"D:\ai-manage\mcp_server.py"

# 1. Antigravity: ~/.gemini/config/mcp_config.json + skills.json
agy_mcp = home / ".gemini" / "config" / "mcp_config.json"
agy_data = {}
if agy_mcp.is_file() and agy_mcp.stat().st_size > 0:
    shutil.copy2(agy_mcp, backup_dir / "agy_mcp_config.json.bak")
    agy_data = json.loads(agy_mcp.read_text(encoding="utf-8"))
agy_data.setdefault("mcpServers", {})["ai-manage"] = {
    "command": PY_EXE,
    "args": ["-X", "utf8", MCP_SCRIPT],
}
agy_mcp.write_text(json.dumps(agy_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
assert "ai-manage" in json.loads(agy_mcp.read_text(encoding="utf-8"))["mcpServers"]
print("1_ANTIGRAVITY_MCP_OK")

# Also add D:/ai-manage/skills to ~/.gemini/config/skills.json
agy_skills = home / ".gemini" / "config" / "skills.json"
skills_data = json.loads(agy_skills.read_text(encoding="utf-8")) if agy_skills.is_file() else {"entries": []}
entries = skills_data.setdefault("entries", [])
if not any(e.get("path") == "D:/ai-manage/skills" for e in entries):
    entries.append({"path": "D:/ai-manage/skills"})
    agy_skills.write_text(json.dumps(skills_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("1b_ANTIGRAVITY_SKILLS_LINKED_OK")

# 2. Claude Code (VS Code Extension): ~/.claude.json
claude_cfg = home / ".claude.json"
shutil.copy2(claude_cfg, backup_dir / "claude.json.bak")
claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
claude_data.setdefault("mcpServers", {})["ai-manage"] = {
    "type": "stdio",
    "command": PY_EXE,
    "args": ["-X", "utf8", MCP_SCRIPT],
}
tmp_claude = claude_cfg.with_suffix(".json.tmp")
tmp_claude.write_text(json.dumps(claude_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
tmp_claude.replace(claude_cfg)
assert "ai-manage" in json.loads(claude_cfg.read_text(encoding="utf-8"))["mcpServers"]
print("2_CLAUDE_MCP_OK")

# 3. Codex (Desktop D:\app\codex-home + VS Code ~/.codex): config.toml
for idx, codex_cfg in enumerate([Path(r"D:\app\codex-home\config.toml"), home / ".codex" / "config.toml"]):
    if not codex_cfg.is_file():
        continue
    shutil.copy2(codex_cfg, backup_dir / f"codex_config_{idx}.toml.bak")
    toml_text = codex_cfg.read_text(encoding="utf-8")
    parsed_before = tomllib.loads(toml_text) if toml_text.strip() else {}
    if "ai-manage" not in (parsed_before.get("mcp_servers") or {}):
        block = (
            '\n[mcp_servers.ai-manage]\n'
            'command = "D:\\\\pythondevelop\\\\Python314\\\\python.exe"\n'
            'args = ["-X", "utf8", "D:\\\\ai-manage\\\\mcp_server.py"]\n'
        )
        new_toml = toml_text.rstrip() + "\n" + block
        parsed_after = tomllib.loads(new_toml)
        assert "ai-manage" in parsed_after["mcp_servers"]
        codex_cfg.write_text(new_toml, encoding="utf-8")
    print(f"3_CODEX_MCP_OK: {codex_cfg}")
