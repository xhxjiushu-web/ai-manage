#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Proxy-Only & Fail-Closed Network Watchdog (core/net_guard.py)
- Enforces that all outbound checks/subprocesses use ONLY the configured proxy.
- Never falls back to direct connection.
- Periodically probes proxy TCP port + outbound reachability VIA the proxy.
- On consecutive failures (proxy closed or internet down):
  1. Freezes all active tasks -> PAUSED_NETWORK & releases file locks.
  2. Logs shutdown reason.
  3. Invokes shutdown callback to cleanly terminate the background server.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "config.json"
LOG_PATH = ROOT_DIR / "data" / "net_guard.log"


def load_config() -> dict:
    if CONFIG_PATH.is_file():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    example = ROOT_DIR / "config" / "config.example.json"
    if example.is_file():
        CONFIG_PATH.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {}


def resolve_proxy_url(cfg: dict | None = None) -> str:
    cfg = cfg or load_config()
    p_cfg = cfg.get("proxy", {})
    if p_cfg.get("auto_detect_system_proxy", True):
        sys_proxies = urllib.request.getproxies()
        detected = sys_proxies.get("https") or sys_proxies.get("http") or ""
        if detected:
            return detected.strip()
    return (p_cfg.get("manual_proxy_url") or "").strip()


def apply_proxy_env(proxy_url: str) -> dict[str, str]:
    """Sets strict proxy env vars for current process and returns env dict for child processes."""
    env = os.environ.copy()
    if proxy_url:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[k] = proxy_url
            os.environ[k] = proxy_url
    env["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    return env


def check_proxy_tcp(proxy_url: str, timeout: float = 2.0) -> tuple[bool, str]:
    if not proxy_url:
        return False, "未检测到任何本地代理配置（已禁止直连）"
    parsed = urllib.parse.urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port
    if not port:
        return False, f"代理地址缺少端口: {proxy_url}"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"代理端口可达 ({host}:{port})"
    except Exception as exc:
        return False, f"代理端口不可达 ({host}:{port}): {exc}"


def check_internet_via_proxy(
    proxy_url: str,
    probe_url: str = "https://www.google.com/generate_204",
    timeout: float = 4.0,
) -> tuple[bool, str]:
    """Probes internet strictly through the specified proxy (never direct)."""
    tcp_ok, tcp_msg = check_proxy_tcp(proxy_url, timeout=min(2.0, timeout))
    if not tcp_ok:
        return False, tcp_msg

    # Build an opener bound ONLY to this explicit proxy
    handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(probe_url, method="HEAD")
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            return True, f"代理外网正常 (HTTP {code})"
    except Exception as exc:
        return False, f"经由代理访问外网失败: {exc}"


def write_log(msg: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


class ProxyWatchdog:
    def __init__(
        self,
        on_trip: Callable[[str], None],
        cfg: dict | None = None,
    ) -> None:
        self.cfg = cfg or load_config()
        self.on_trip = on_trip
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.proxy_url = resolve_proxy_url(self.cfg)
        self.consecutive_failures = 0
        self.last_status: dict = {
            "ok": False,
            "proxy_url": self.proxy_url,
            "message": "尚未检测",
            "checked_at": "",
            "consecutive_failures": 0,
        }

    def check_once(self) -> tuple[bool, str]:
        p_cfg = self.cfg.get("proxy", {})
        self.proxy_url = resolve_proxy_url(self.cfg)
        apply_proxy_env(self.proxy_url)
        probe_url = p_cfg.get("probe_url", "https://www.google.com/generate_204")
        timeout = float(p_cfg.get("probe_timeout_seconds", 4))
        ok, msg = check_internet_via_proxy(self.proxy_url, probe_url=probe_url, timeout=timeout)
        if ok:
            self.consecutive_failures = 0
        else:
            self.consecutive_failures += 1
        self.last_status = {
            "ok": ok,
            "proxy_url": self.proxy_url,
            "message": msg,
            "checked_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "consecutive_failures": self.consecutive_failures,
        }
        return ok, msg

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="proxy-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _loop(self) -> None:
        p_cfg = self.cfg.get("proxy", {})
        interval = max(3, int(p_cfg.get("check_interval_seconds", 10)))
        max_fail = max(1, int(p_cfg.get("max_consecutive_failures", 2)))
        while not self._stop_event.wait(interval):
            ok, msg = self.check_once()
            if not ok:
                write_log(f"WARN ({self.consecutive_failures}/{max_fail}): {msg}")
                if self.consecutive_failures >= max_fail:
                    reason = f"代理断线或无外网连接（连续失败 {self.consecutive_failures} 次）：{msg}"
                    write_log(f"KILL-SWITCH TRIPPED: {reason}")
                    try:
                        self.on_trip(reason)
                    finally:
                        self._stop_event.set()
                    break
