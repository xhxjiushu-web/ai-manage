#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lightweight AST & Regex Repo-Map Generator (core/repo_map.py)
Pure Python stdlib (zero external deps), inspired by Aider's Repo-Map.
Generates a concise symbol index (files -> classes / functions / routes) so all 3 AIs
understand the codebase structure on Turn 1 without wasting tokens scanning every file.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".ai-worktrees",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "data",
    ".idea",
    ".vscode",
    "claude",
    "gemini",
    "gpt",
    "result",
}

JS_SYM_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+([A-Za-z_]\w*)|class\s+([A-Za-z_]\w*)|(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?\()"
)
GO_RS_SYM_RE = re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?(?:fn|func|struct|type|interface)\s+([A-Za-z_]\w*)")


def _extract_python_symbols(path: Path) -> list[str]:
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=str(path))
    except Exception:
        return []
    syms: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [
                n.name
                for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")
            ][:8]
            m_str = f"({', '.join(methods)})" if methods else ""
            syms.append(f"class {node.name}{m_str}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_") or node.name in ("_run_single_agent", "_build_group_prompt"):
                args = [a.arg for a in node.args.args if a.arg != "self"][:4]
                syms.append(f"def {node.name}({', '.join(args)})")
    return syms[:18]


def _extract_regex_symbols(path: Path, pattern: re.Pattern[str]) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[:600]
    except Exception:
        return []
    syms: list[str] = []
    for line in lines:
        m = pattern.match(line)
        if m:
            name = next((g for g in m.groups() if g), "")
            if name and name not in syms:
                syms.append(name)
                if len(syms) >= 16:
                    break
    return syms


def build_repo_map(workspace_path: str, max_chars: int = 4200, max_files: int = 60) -> str:
    """Returns a compact, high-signal Markdown symbol map of the target workspace."""
    if not (workspace_path or "").strip():
        return ""
    ws = Path(workspace_path)
    if not ws.is_dir():
        return ""

    entries: list[str] = []
    file_count = 0

    def _walk(cur: Path, depth: int = 0) -> None:
        nonlocal file_count
        if depth > 4 or file_count >= max_files:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except Exception:
            return
        for item in children:
            if file_count >= max_files:
                return
            if item.is_dir():
                if item.name in SKIP_DIRS or item.name.startswith("."):
                    continue
                _walk(item, depth + 1)
            elif item.is_file():
                ext = item.suffix.lower()
                if ext not in (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".html"):
                    continue
                rel = str(item.relative_to(ws)).replace("\\", "/")
                syms: list[str] = []
                if ext == ".py":
                    syms = _extract_python_symbols(item)
                elif ext in (".js", ".ts", ".tsx", ".jsx", ".html"):
                    syms = _extract_regex_symbols(item, JS_SYM_RE)
                elif ext in (".go", ".rs"):
                    syms = _extract_regex_symbols(item, GO_RS_SYM_RE)
                file_count += 1
                if syms:
                    entries.append(f"- `{rel}`: {', '.join(syms)}")
                else:
                    entries.append(f"- `{rel}`")

    _walk(ws)
    if not entries:
        return ""

    header = f"【项目 Repo-Map 符号地图（共扫描 {file_count} 个核心源码文件）】\n"
    body = "\n".join(entries)
    full = header + body
    if len(full) > max_chars:
        return full[:max_chars].rstrip() + "\n... (已截断)"
    return full
