#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unified 3-AI Local Token & Calibratable Quota Budget Monitor (core/token_monitor.py)
Accurately aggregates real local native logs (0 network calls, 0 ban risk):
- Gemini / Antigravity: D:\\gravity\\memory\\raw\\, ~/.gemini/antigravity/brain, D:\\gravity\\system\\antigravity-cli\\brain
- Claude Code: ~/.claude/projects/**/*.jsonl
- GPT / Codex: D:\\app\\codex-home\\sessions/**/*.jsonl & ~/.codex/sessions/**/*.jsonl

Computes exact 5-hour rolling window, today, and 7-day weekly token usage per AI & per model,
plus calibratable 5h / 7d remaining budget progress bars.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core import cli_runner, net_guard

CONFIG_PATH = ROOT_DIR / "config" / "config.json"

DEFAULT_BUDGETS: dict[str, dict[str, int]] = {
    "gemini": {"5h_output": 100_000, "7d_output": 800_000},
    "claude": {"5h_output": 120_000, "7d_output": 1_500_000},
    "gpt": {"5h_output": 100_000, "7d_output": 500_000},
}


def load_budgets() -> dict[str, dict[str, int]]:
    cfg = net_guard.load_config()
    raw = (cfg.get("quota_monitor") or {}).get("budgets") or {}
    out: dict[str, dict[str, int]] = {}
    for ag in ("gemini", "claude", "gpt"):
        d = raw.get(ag) or {}
        out[ag] = {
            "5h_output": max(1000, int(d.get("5h_output", DEFAULT_BUDGETS[ag]["5h_output"]))),
            "7d_output": max(5000, int(d.get("7d_output", DEFAULT_BUDGETS[ag]["7d_output"]))),
        }
    return out


def save_budgets(updates: dict[str, Any]) -> dict[str, dict[str, int]]:
    cfg = net_guard.load_config()
    qm = cfg.setdefault("quota_monitor", {})
    budgets = qm.setdefault("budgets", {})
    for ag in ("gemini", "claude", "gpt"):
        if ag in updates and isinstance(updates[ag], dict):
            cur = budgets.setdefault(ag, dict(DEFAULT_BUDGETS[ag]))
            if "5h_output" in updates[ag]:
                cur["5h_output"] = max(1000, int(updates[ag]["5h_output"]))
            if "7d_output" in updates[ag]:
                cur["7d_output"] = max(5000, int(updates[ag]["7d_output"]))
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return load_budgets()


def _parse_ts(ts_str: str) -> dt.datetime | None:
    if not ts_str:
        return None
    try:
        s = ts_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except Exception:
        return None


def _empty_bucket() -> dict[str, int]:
    return {"calls": 0, "input": 0, "cache": 0, "output": 0}


def _add_to_windows(
    store: dict[str, Any],
    ts: dt.datetime,
    model: str,
    inp: int,
    cache: int,
    out: int,
    now_utc: dt.datetime,
    cutoff_5h: dt.datetime,
    cutoff_today: dt.datetime,
    cutoff_7d: dt.datetime,
) -> None:
    if ts < cutoff_7d:
        return
    m = model or "unknown"
    for win_name, cutoff in (("5h", cutoff_5h), ("today", cutoff_today), ("7d", cutoff_7d)):
        if ts >= cutoff:
            b = store["windows"][win_name]
            b["calls"] += 1
            b["input"] += inp
            b["cache"] += cache
            b["output"] += out
    mb = store["models"][m]
    mb["calls"] += 1
    mb["input"] += inp
    mb["cache"] += cache
    mb["output"] += out


def _scan_gemini(store: dict[str, Any], now_utc: dt.datetime, c5: dt.datetime, ct: dt.datetime, c7: dt.datetime) -> None:
    files: dict[str, Path] = {}
    raw_dir = Path(r"D:\gravity\memory\raw")
    if raw_dir.is_dir():
        for p in raw_dir.glob("*.jsonl"):
            files[p.stem] = p
    home = Path.home()
    for root in (
        home / ".gemini" / "antigravity" / "brain",
        Path(r"D:\gravity\system\antigravity-cli\brain"),
        home / ".gemini" / "antigravity-cli" / "brain",
    ):
        if not root.is_dir():
            continue
        for sdir in root.iterdir():
            if not sdir.is_dir():
                continue
            for fn in ("transcript_full.jsonl", "transcript.jsonl"):
                cand = sdir / ".system_generated" / "logs" / fn
                if cand.is_file():
                    files[sdir.name] = cand
                    break

    for p in files.values():
        try:
            if dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc) < c7:
                continue
            with p.open("r", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    if '"PLANNER_RESPONSE"' not in ln:
                        continue
                    step = json.loads(ln)
                    if step.get("type") != "PLANNER_RESPONSE":
                        continue
                    ts = _parse_ts(step.get("created_at", ""))
                    if not ts:
                        continue
                    _add_to_windows(
                        store, ts, step.get("model") or "gemini",
                        int(step.get("input_tokens", 0) or 0),
                        int(step.get("cache_read_tokens", 0) or 0),
                        int(step.get("output_tokens", 0) or 0),
                        now_utc, c5, ct, c7,
                    )
        except Exception:
            continue


def _scan_claude(store: dict[str, Any], now_utc: dt.datetime, c5: dt.datetime, ct: dt.datetime, c7: dt.datetime) -> None:
    proj_dir = Path.home() / ".claude" / "projects"
    if not proj_dir.is_dir():
        return
    # Deduplicate streaming message chunks by message.id (keep final max output_tokens)
    seen_msgs: dict[str, tuple[dt.datetime, str, int, int, int]] = {}
    for p in proj_dir.rglob("*.jsonl"):
        try:
            if dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc) < c7:
                continue
            with p.open("r", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    if '"usage"' not in ln or '"output_tokens"' not in ln:
                        continue
                    d = json.loads(ln)
                    msg = d.get("message") or {}
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue
                    ts = _parse_ts(d.get("timestamp", ""))
                    if not ts or ts < c7:
                        continue
                    mid = msg.get("id") or f"{p.name}:{ts.isoformat()}"
                    model = msg.get("model") or "claude"
                    if model.startswith("<"):
                        continue
                    inp = int(usage.get("input_tokens", 0) or 0) + int(usage.get("cache_creation_input_tokens", 0) or 0)
                    cache = int(usage.get("cache_read_input_tokens", 0) or 0)
                    out = int(usage.get("output_tokens", 0) or 0)
                    prev = seen_msgs.get(mid)
                    if not prev or out >= prev[4]:
                        seen_msgs[mid] = (ts, model, inp, cache, out)
        except Exception:
            continue

    for ts, model, inp, cache, out in seen_msgs.values():
        _add_to_windows(store, ts, model, inp, cache, out, now_utc, c5, ct, c7)


def _scan_codex(store: dict[str, Any], now_utc: dt.datetime, c5: dt.datetime, ct: dt.datetime, c7: dt.datetime) -> None:
    roots = []
    ch = cli_runner.resolve_codex_home()
    for cand in (ch / "sessions", Path.home() / ".codex" / "sessions"):
        if cand.is_dir() and cand.resolve() not in [r.resolve() for r in roots]:
            roots.append(cand)

    for root in roots:
        for p in root.rglob("*.jsonl"):
            try:
                if dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc) < c7:
                    continue
                cur_model = "codex"
                prev_total_out = 0
                with p.open("r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        if '"turn_context"' in ln:
                            d = json.loads(ln)
                            if d.get("type") == "turn_context":
                                cur_model = (d.get("payload") or {}).get("model") or cur_model
                        elif '"token_count"' in ln:
                            d = json.loads(ln)
                            payload = d.get("payload") or {}
                            if payload.get("type") != "token_count":
                                continue
                            info = payload.get("info") or {}
                            last_u = info.get("last_token_usage") or {}
                            tot_u = info.get("total_token_usage") or {}
                            tot_out = int(tot_u.get("output_tokens", 0) or 0)
                            # Skip duplicate token_count emissions with identical cumulative output
                            if tot_out > 0 and tot_out == prev_total_out:
                                continue
                            prev_total_out = tot_out
                            ts = _parse_ts(d.get("timestamp", ""))
                            if not ts:
                                continue
                            inp = int(last_u.get("input_tokens", 0) or 0)
                            cache = int(last_u.get("cached_input_tokens", 0) or 0)
                            out = int(last_u.get("output_tokens", 0) or 0)
                            if inp + out == 0:
                                continue
                            _add_to_windows(store, ts, cur_model, inp, cache, out, now_utc, c5, ct, c7)
            except Exception:
                continue


def collect_all_token_usage() -> dict[str, Any]:
    now_utc = dt.datetime.now(dt.timezone.utc)
    c5 = now_utc - dt.timedelta(hours=5)
    local_midnight = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(dt.timezone.utc)
    c7 = now_utc - dt.timedelta(days=7)

    budgets = load_budgets()
    providers: dict[str, Any] = {}
    for ag in ("gemini", "claude", "gpt"):
        providers[ag] = {
            "windows": {"5h": _empty_bucket(), "today": _empty_bucket(), "7d": _empty_bucket()},
            "models": collections.defaultdict(_empty_bucket),
        }

    _scan_gemini(providers["gemini"], now_utc, c5, local_midnight, c7)
    _scan_claude(providers["claude"], now_utc, c5, local_midnight, c7)
    _scan_codex(providers["gpt"], now_utc, c5, local_midnight, c7)

    result_providers: dict[str, Any] = {}
    for ag in ("gemini", "claude", "gpt"):
        w = providers[ag]["windows"]
        b = budgets[ag]
        rem_5h = max(0.0, round((1.0 - w["5h"]["output"] / b["5h_output"]) * 100.0, 1))
        rem_7d = max(0.0, round((1.0 - w["7d"]["output"] / b["7d_output"]) * 100.0, 1))
        result_providers[ag] = {
            "windows": w,
            "budget": b,
            "remaining_pct_5h": rem_5h,
            "remaining_pct_7d": rem_7d,
            "models": dict(
                sorted(providers[ag]["models"].items(), key=lambda kv: kv[1]["output"], reverse=True)
            ),
        }

    return {
        "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "providers": result_providers,
    }


def format_markdown_report(data: dict[str, Any] | None = None) -> str:
    data = data or collect_all_token_usage()
    lines = [
        f"## 三家 AI 实时本地 Token 消耗与预算估算（{data['updated_at']}）\n",
        "| 平台 | 近5h输出 | 5h估算剩余 | 今日输出 | 近7天输出 | 7天估算剩余 | 近7天缓存命中 |",
        "| :--- | ---: | :---: | ---: | ---: | :---: | ---: |",
    ]
    for ag in ("gemini", "claude", "gpt"):
        p = data["providers"][ag]
        w = p["windows"]
        r5 = p["remaining_pct_5h"]
        r7 = p["remaining_pct_7d"]
        ic5 = "🟢" if r5 >= 40 else ("🟡" if r5 >= 15 else "🔴")
        ic7 = "🟢" if r7 >= 40 else ("🟡" if r7 >= 15 else "🔴")
        lines.append(
            f"| **{ag.upper()}** | {w['5h']['output']:,} | {ic5} {r5}% | {w['today']['output']:,} | {w['7d']['output']:,} | {ic7} {r7}% | {w['7d']['cache']:,} |"
        )
    lines.append("\n### 近 7 天按具体模型明细\n")
    lines.append("| 平台 | 模型 | 调用次数 | 输入 Tokens | 缓存命中 | 输出 Tokens |")
    lines.append("| :--- | :--- | :---: | ---: | ---: | ---: |")
    for ag in ("gemini", "claude", "gpt"):
        for mod, st in data["providers"][ag]["models"].items():
            lines.append(
                f"| {ag.upper()} | `{mod}` | {st['calls']} | {st['input']:,} | {st['cache']:,} | **{st['output']:,}** |"
            )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    import sys
    sys.stdout.buffer.write(format_markdown_report().encode("utf-8"))
