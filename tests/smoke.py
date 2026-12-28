"""Offline smoke tests (no Google account or network required)."""

from __future__ import annotations

import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config, engine, google_client, sitemaps  # noqa: E402
from app.google_client import GoogleClient  # noqa: E402
from app.ui import AutoIndexerApp  # noqa: E402
from tkinter import Tk  # noqa: E402


class FakeResponse:
    def __init__(self, content: bytes = b"", status: int = 200):
        self.content = content
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_sitemap_and_files():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "urls.txt"
        p.write_text("https://example.com/a\nhttps://example.com/b\nnot-a-url\n", encoding="utf-8")
        assert sitemaps.load_url_file(str(p)) == ["https://example.com/a", "https://example.com/b"]

    class FakeSession:
        def __init__(self):
            self.headers = {}

        def get(self, url, timeout=25):
            if "index" in url:
                return FakeResponse(
                    b"<sitemapindex><sitemap><loc>https://example.com/s1.xml</loc></sitemap></sitemapindex>"
                )
            return FakeResponse(
                b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                b"<url><loc>https://example.com/one</loc></url>"
                b"<url><loc>https://example.com/two</loc></url></urlset>"
            )

    urls, errors = sitemaps.fetch_sitemap_urls("https://example.com/sitemap_index.xml", FakeSession())
    assert urls == ["https://example.com/one", "https://example.com/two"], (urls, errors)
    assert not errors


def test_engine_flow():
    cfg = dict(config.DEFAULT_CONFIG)
    cfg["auth_mode"] = "service_account"
    cfg["urls"] = ["https://example.com/ok", "https://example.com/missing"]
    cfg["service_account_json"] = "fake.json"
    cfg["site_url"] = "https://example.com/"
    cfg["request_delay"] = 0.0
    cfg["enable_indexnow"] = True
    cfg["indexnow_key"] = "testkey123456789"

    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / "config.json"
        state_path = Path(tmp) / "state.json"
        log_path = Path(tmp) / "autoindexer.log"
        with (
            patch.object(config, "CONFIG_FILE", cfg_path),
            patch.object(config, "STATE_FILE", state_path),
            patch.object(config, "LOG_FILE", log_path),
            patch.object(engine, "save_state", lambda s: config.save_state(s)),
            patch.object(engine, "load_state", config.load_state),
        ):
            class FakeClient:
                def __init__(self, sa, site):
                    pass

                def inspect(self, url):
                    indexed = url.endswith("/ok")
                    return {
                        "ok": True, "indexed": indexed,
                        "coverage": "Indexed, submitted and sitemap" if indexed
                        else "Discovered - currently not indexed",
                        "verdict": "PASS" if indexed else "NEUTRAL",
                        "details": "fetch: SUCCESSFUL", "error": "",
                    }

                def submit(self, url):
                    return {"ok": True, "message": "Submitted"}

            class FakeIndexNow:
                def __init__(self, key, endpoint="", site_url=""):
                    pass

                def submit(self, urls, site_url=""):
                    return True, f"IndexNow: {len(urls)} accepted"

            rows = {}
            summary = {}
            eng = engine.IndexerEngine(
                cfg,
                on_log=lambda *a: None,
                on_status=lambda *a: None,
                on_progress=lambda *a: None,
                on_row=lambda url, rec: rows.__setitem__(url, rec),
                on_done=lambda s: summary.update(s),
            )
            with (
                patch.object(engine, "GoogleClient", FakeClient),
                patch.dict(engine.ENGINES, {"indexnow": FakeIndexNow}),
                patch.object(Path, "is_file", return_value=True),
            ):
                eng.run()

            assert summary["checked"] == 2, summary
            assert summary["indexed"] == 1, summary
            assert summary["not_indexed"] == 1, summary
            assert summary["google_submitted"] == 1, summary
            assert rows["https://example.com/ok"]["indexed"] is True
            assert rows["https://example.com/missing"]["indexed"] is False
            assert "IndexNow" in rows["https://example.com/missing"]["engines_submitted"]
            assert "IndexNow" not in rows["https://example.com/ok"]["engines_submitted"]


def test_oauth_client_loading():
    cfg = dict(config.DEFAULT_CONFIG)
    cfg["auth_mode"] = "oauth"
    cfg["oauth_client_json"] = ""
    with patch.object(google_client, "has_embedded_oauth", return_value=False):
        assert engine.build_google_client(cfg) is None
        res = engine.test_connection(cfg)
        assert not res["ok"] and "sign in" in res["message"].lower()

    class FakeCreds:
        valid = True
        expired = False
        refresh_token = None
        token = {"account_email": "owner@gmail.com"}

    with tempfile.TemporaryDirectory() as tmp:
        oauth_json = Path(tmp) / "client.json"
        oauth_json.write_text("{}", encoding="utf-8")
        cfg["oauth_client_json"] = str(oauth_json)
        cfg["site_url"] = "https://blog.foundexro.in/"
        token_file = Path(tmp) / "oauth_token.json"
        token_file.write_text("{}", encoding="utf-8")
        with (
            patch.object(google_client, "DEFAULT_TOKEN_FILE", token_file),
            patch.object(
                google_client.OAuthCredentials, "from_authorized_user_file", return_value=FakeCreds()
            ),
        ):
            client = engine.build_google_client(cfg)
        assert isinstance(client, GoogleClient)
        assert client.auth_mode == "oauth"
        assert client.service_account_email == "owner@gmail.com"
        assert client._get_inspect_session() is client._get_indexing_session()
        assert "openid" in google_client.OAUTH_SCOPES

        # Embedded OAuth client (one-click public sign-in, no user JSON needed)
        cfg["oauth_client_json"] = ""
        embedded = Path(tmp) / "oauth_client.json"
        embedded.write_text('{"installed": {"client_id": "x.apps.googleusercontent.com"}}',
                            encoding="utf-8")
        with (
            patch.object(google_client, "EMBEDDED_OAUTH_CLIENT", embedded),
            patch.object(google_client, "DEFAULT_TOKEN_FILE", token_file),
            patch.object(
                google_client.OAuthCredentials, "from_authorized_user_file", return_value=FakeCreds()
            ),
        ):
            assert google_client.has_embedded_oauth()
            assert isinstance(engine.build_google_client(cfg), GoogleClient)
            assert isinstance(engine.fetch_properties(cfg), list)


def test_ui_startup():
    root = Tk()
    root.withdraw()
    app = AutoIndexerApp(root)
    root.update_idletasks()
    app.log("Smoke test OK", "OK")
    app._update_step_labels()
    app.cmb_filter.set("Not indexed")
    app.refresh_table()
    root.update_idletasks()
    root.destroy()


if __name__ == "__main__":
    test_sitemap_and_files()
    print("sitemap/file parsing: OK")
    test_engine_flow()
    print("engine flow: OK")
    test_oauth_client_loading()
    print("OAuth client loading: OK")
    test_ui_startup()
    print("GUI startup: OK")
