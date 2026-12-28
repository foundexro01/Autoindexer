"""Core scan / check / submit orchestrator (runs in a background thread)."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

from .config import load_state, log_line, save_state
from .engines import ENGINES, IndexNowEngine
from . import google_client
from .google_client import GoogleClient
from .sitemaps import dedupe, fetch_sitemap_urls, load_url_file, normalize_url


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _fresh(checked_at: str, hours: float) -> bool:
    if not checked_at:
        return False
    try:
        age = (datetime.now() - datetime.fromisoformat(checked_at)).total_seconds()
    except ValueError:
        return False
    return 0 <= age < hours * 3600


def collect_urls(cfg: dict[str, Any]) -> tuple[list[str], dict[str, str], list[str]]:
    """Return (urls, source_by_url, errors) from manual URLs, files and sitemaps."""
    raw: list[str] = []
    sources: dict[str, str] = {}
    errors: list[str] = []

    for entry in cfg.get("urls", []):
        clean = normalize_url(entry)
        if clean:
            raw.append(clean)
            sources.setdefault(clean, "manual")

    for entry in cfg.get("url_files", []):
        path = str(entry or "").strip()
        if not path:
            continue
        try:
            found = load_url_file(path)
            for url in found:
                raw.append(url)
                sources.setdefault(url, f"file:{Path(path).name}")
        except OSError as exc:
            errors.append(f"File {path}: {exc}")

    session = requests.Session()
    for sitemap in cfg.get("sitemaps", []):
        sm = str(sitemap or "").strip()
        if not sm:
            continue
        found, sm_errors = fetch_sitemap_urls(sm, session=session)
        for url in found:
            raw.append(url)
            sources.setdefault(url, "sitemap")
        errors.extend(sm_errors)

    return dedupe(raw), sources, errors


class IndexerEngine:
    def __init__(
        self,
        cfg: dict[str, Any],
        on_log: Callable[[str, str], None],
        on_status: Callable[[str], None],
        on_progress: Callable[[int, int], None],
        on_row: Callable[[str, dict[str, Any]], None],
        on_done: Callable[[dict[str, Any]], None],
    ):
        self.cfg = cfg
        self.on_log = on_log
        self.on_status = on_status
        self.on_progress = on_progress
        self.on_row = on_row
        self.on_done = on_done
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()
        self.on_status("Stopping after current request...")
        self.on_log("Stop requested by user", "WARN")

    def _emit(self, message: str, level: str = "INFO") -> None:
        log_line(f"[{level}] {message}")
        self.on_log(message, level)

    def run(self) -> None:
        self._stop.clear()
        state = load_state()
        records: dict[str, dict[str, Any]] = state.setdefault("url_records", {})
        summary = {
            "total": 0, "indexed": 0, "not_indexed": 0, "checked": 0,
            "google_submitted": 0, "other_submitted": 0, "errors": 0,
            "stopped": False,
        }

        try:
            self.on_status("Collecting URLs...")
            urls, sources, errors = collect_urls(self.cfg)
            for err in errors:
                self._emit(err, "WARN")

            if not urls:
                self._emit("No URLs found. Add a sitemap or a URL list first.", "WARN")
                self.on_status("Idle - no URLs")
                self.on_done(summary)
                return

            max_urls = int(self.cfg.get("max_urls_per_run") or 0)
            if max_urls > 0:
                urls = urls[:max_urls]
            summary["total"] = len(urls)
            self._emit(f"Loaded {len(urls)} unique URL(s)")

            delay = max(0.0, float(self.cfg.get("request_delay") or 0.0))
            use_google = bool(self.cfg.get("enable_google", True))
            site_url = str(self.cfg.get("site_url") or "")
            client = None
            if use_google:
                try:
                    client = build_google_client(self.cfg)
                except Exception as exc:  # noqa: BLE001
                    self._emit(f"Google credentials error: {exc}", "WARN")
                if client is None:
                    self._emit(
                        "Google checks disabled: configure OAuth sign-in (or a service account JSON) "
                        "and the Search Console property in Settings.",
                        "WARN",
                    )
            google_ready = client is not None
            daily = state.setdefault(
                "daily_checks", {"date": datetime.now().strftime("%Y-%m-%d"), "count": 0}
            )
            today = datetime.now().strftime("%Y-%m-%d")
            if daily.get("date") != today:
                daily = {"date": today, "count": 0}
                state["daily_checks"] = daily
            daily_limit = max(0, int(self.cfg.get("daily_check_limit") or 1500))
            cache_hours = float(self.cfg.get("check_cache_hours") or 12)
            force_recheck = bool(self.cfg.get("force_recheck", False))
            quota_stopped = False

            other_engines: list[tuple[str, Any]] = []
            if self.cfg.get("enable_indexnow") and self.cfg.get("indexnow_key"):
                other_engines.append(("IndexNow", ENGINES["indexnow"](
                    self.cfg["indexnow_key"],
                    self.cfg.get("indexnow_endpoint", ""),
                    site_url,
                )))
            if self.cfg.get("enable_bing_api") and self.cfg.get("bing_api_key"):
                other_engines.append(("Bing API", ENGINES["bing_api"](
                    self.cfg["bing_api_key"], "", site_url
                )))

            if not google_ready and not other_engines:
                self._emit("No engine is configured. Configure Google or an IndexNow/Bing key.", "WARN")

            indexnow_queue: list[str] = []
            bing_queue: list[str] = []
            submit_unindexed_only = bool(self.cfg.get("submit_unindexed_only", True))

            for index, url in enumerate(urls, 1):
                if self._stop.is_set():
                    summary["stopped"] = True
                    break
                self.on_progress(index, len(urls))
                self.on_status(f"Processing {index}/{len(urls)}: {url}")

                record = records.get(url, {})
                record.setdefault("url", url)
                record.setdefault("source", sources.get(url, "manual"))
                record.setdefault("checked_at", "")
                record.setdefault("indexed", None)
                record.setdefault("coverage", "")
                record.setdefault("details", "")
                record.setdefault("checked_error", "")
                record.setdefault("google_submit_at", "")
                record.setdefault("google_submit_ok", None)
                record.setdefault("google_submit_msg", "")
                record.setdefault("engines_submitted", [])

                if client is not None:
                    need_check = (
                        force_recheck
                        or not record["checked_at"]
                        or bool(record["checked_error"])
                        or not _fresh(record["checked_at"], cache_hours)
                    )
                    if need_check:
                        if daily["count"] >= daily_limit:
                            if not quota_stopped:
                                self._emit(
                                    f"Daily URL Inspection budget reached ({daily['count']}/{daily_limit}). "
                                    "Cached results will be used; raise the limit or wait until tomorrow.",
                                    "WARN",
                                )
                                quota_stopped = True
                        else:
                            inspected = client.inspect(url)
                            daily["count"] += 1
                            summary["checked"] += 1
                            if inspected["ok"]:
                                record["indexed"] = inspected["indexed"]
                                record["coverage"] = inspected["coverage"]
                                record["details"] = inspected["details"]
                                record["checked_at"] = _now()
                                record["checked_error"] = ""
                                if inspected["indexed"]:
                                    summary["indexed"] += 1
                                else:
                                    summary["not_indexed"] += 1
                            else:
                                record["checked_error"] = inspected["error"]
                                record["checked_at"] = _now()
                                summary["errors"] += 1
                                self._emit(f"Inspect {url}: {inspected['error']}", "WARN")
                            if delay:
                                time.sleep(delay)
                    else:
                        if record["indexed"]:
                            summary["indexed"] += 1
                        elif record["indexed"] is False:
                            summary["not_indexed"] += 1

                    should_submit = not submit_unindexed_only or record["indexed"] is not True
                    if should_submit and not self._stop.is_set():
                        sent = client.submit(url)
                        record["google_submit_at"] = _now()
                        record["google_submit_ok"] = sent["ok"]
                        record["google_submit_msg"] = sent["message"]
                        if sent["ok"]:
                            summary["google_submitted"] += 1
                        else:
                            summary["errors"] += 1
                            if "restricted" in sent["message"].lower():
                                # Log the restriction once to avoid flooding the log.
                                if not getattr(self, "_restriction_logged", False):
                                    self._emit(
                                        "Note: Google Indexing API is restricted to JobPosting / "
                                        "BroadcastEvent pages for most sites. Use the 'Open in GSC' "
                                        "button to request indexing for regular pages.",
                                        "WARN",
                                    )
                                    self._restriction_logged = True
                            else:
                                self._emit(f"Google submit {url}: {sent['message']}", "WARN")
                        if delay:
                            time.sleep(delay)
                else:
                    should_submit = not submit_unindexed_only

                if should_submit:
                    for name, engine in other_engines:
                        if name == "IndexNow":
                            indexnow_queue.append(url)
                        elif name == "Bing API":
                            bing_queue.append(url)

                records[url] = record
                self.on_row(url, record)

                if index % 20 == 0:
                    save_state(state)

            # Flush non-Google engines in batches
            for name, engine in other_engines:
                if self._stop.is_set():
                    break
                queue = indexnow_queue if name == "IndexNow" else bing_queue
                if not queue:
                    continue
                self.on_status(f"Submitting {len(queue)} URL(s) to {name}...")
                batch_size = 100 if name == "IndexNow" else 1
                for start in range(0, len(queue), batch_size):
                    batch = queue[start : start + batch_size]
                    ok, message = engine.submit(batch, site_url)
                    self._emit(f"{message}", "INFO" if ok else "WARN")
                    if ok:
                        summary["other_submitted"] += len(batch)
                        for url in batch:
                            rec = records.setdefault(url, {"url": url})
                            submitted = rec.setdefault("engines_submitted", [])
                            if name not in submitted:
                                submitted.append(name)
                            self.on_row(url, rec)
                    else:
                        summary["errors"] += 1
                    if delay:
                        time.sleep(delay)

            state["last_run"] = _now()
            state["last_full_result"] = summary
            save_state(state)
            status_word = "Stopped" if summary["stopped"] else "Done"
            self._emit(
                f"{status_word}: {summary['total']} URL(s) | "
                f"{summary['checked']} checked | {summary['indexed']} indexed | "
                f"{summary['not_indexed']} not indexed | "
                f"{summary['google_submitted']} Google submits | "
                f"{summary['other_submitted']} other submits"
            )
            self.on_status(f"{status_word} at {datetime.now().strftime('%H:%M:%S')}")
        except Exception as exc:  # noqa: BLE001
            summary["errors"] += 1
            self._emit(f"Unexpected engine error: {exc}", "ERROR")
            self.on_status("Error - see log")
        finally:
            self.on_progress(0, 0)
            self.on_done(summary)


def build_google_client(cfg: dict[str, Any], allow_interactive: bool = False) -> GoogleClient | None:
    """Create a GoogleClient from the configured auth mode, or None if not configured."""
    site_url = str(cfg.get("site_url") or "")
    if cfg.get("auth_mode") == "oauth":
        oauth_json = str(cfg.get("oauth_client_json") or "")
        if oauth_json and not Path(oauth_json).is_file():
            oauth_json = ""
        if not oauth_json and not google_client.has_embedded_oauth():
            return None
        return GoogleClient.from_oauth(oauth_json, site_url, allow_interactive=allow_interactive)
    sa_path = str(cfg.get("service_account_json") or "")
    if not sa_path or not Path(sa_path).is_file():
        return None
    return GoogleClient(sa_path, site_url)


def fetch_properties(cfg: dict[str, Any]) -> list[str]:
    client = build_google_client(cfg, allow_interactive=False)
    return client.list_properties() if client else []


def test_connection(cfg: dict[str, Any]) -> dict:
    is_oauth = cfg.get("auth_mode") == "oauth"
    try:
        client = build_google_client(cfg, allow_interactive=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": str(exc)}
    if client is None:
        msg = (
            "Click 'Connect Google' and sign in with your Google account first."
            if is_oauth
            else "Choose a valid Google service account JSON file first."
        )
        return {"ok": False, "message": msg}
    return client.test_connection()


def import_sitemap(sitemap_url: str) -> tuple[list[str], list[str]]:
    return fetch_sitemap_urls(sitemap_url)
