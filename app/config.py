"""Configuration and persistent state storage for AutoIndexer."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any


def get_app_dir() -> Path:
    """Prefer %APPDATA%\\AutoIndexer; fall back to a portable folder next to the exe."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        path = Path(appdata) / "AutoIndexer"
    else:
        path = Path.cwd() / "AutoIndexerData"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return path
    except OSError:
        portable = Path.cwd() / "AutoIndexerData"
        portable.mkdir(parents=True, exist_ok=True)
        return portable


APP_DIR = get_app_dir()
CONFIG_FILE = APP_DIR / "config.json"
STATE_FILE = APP_DIR / "state.json"
LOG_FILE = APP_DIR / "autoindexer.log"

DEFAULT_CONFIG: dict[str, Any] = {
    "auth_mode": "oauth",  # or "service_account"
    "service_account_json": "",
    "oauth_client_json": "",
    "site_url": "",
    "sitemaps": [],
    "url_files": [],
    "urls": [],
    "enable_google": True,
    "enable_indexnow": False,
    "indexnow_key": "",
    "enable_bing_api": False,
    "bing_api_key": "",
    "auto_run": False,
    "interval_minutes": 60,
    "submit_unindexed_only": True,
    "force_recheck": False,
    "check_cache_hours": 12,
    "daily_check_limit": 1500,
    "request_delay": 0.3,
    "max_urls_per_run": 0,
    "indexnow_endpoint": "https://api.indexnow.org/IndexNow",
}


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    CONFIG_FILE.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")


def default_state() -> dict[str, Any]:
    return {
        "url_records": {},
        "daily_checks": {"date": datetime.now().strftime("%Y-%m-%d"), "count": 0},
        "last_run": None,
        "last_full_result": {},
    }


def load_state() -> dict[str, Any]:
    state = default_state()
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                state.update(data)
                if not isinstance(state.get("url_records"), dict):
                    state["url_records"] = {}
                if not isinstance(state.get("daily_checks"), dict):
                    state["daily_checks"] = default_state()["daily_checks"]
        except (OSError, ValueError):
            pass
    today = datetime.now().strftime("%Y-%m-%d")
    if state["daily_checks"].get("date") != today:
        state["daily_checks"] = {"date": today, "count": 0}
    return state


def save_state(state: dict[str, Any]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def log_line(message: str) -> None:
    """Append a timestamped line to the rotating-ish log file (kept under ~2 MB)."""
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2_000_000:
            LOG_FILE.write_text("", encoding="utf-8")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {message}\n")
    except OSError:
        pass
