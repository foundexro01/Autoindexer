"""Official Google Search Console & Indexing API client (OAuth + service account)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials as OAuthCredentials
from google_auth_oauthlib.flow import InstalledAppFlow

from .config import APP_DIR

INSPECT_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
INDEXING_SCOPE = "https://www.googleapis.com/auth/indexing"
EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
# Google adds "openid" when userinfo.email is granted; request it explicitly so
# oauthlib's scope-change check and token reloading both stay consistent.
OAUTH_SCOPES = [INSPECT_SCOPE, INDEXING_SCOPE, EMAIL_SCOPE, "openid"]
DEFAULT_TOKEN_FILE = APP_DIR / "oauth_token.json"

INSPECT_URL = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
INDEXING_URL = "https://indexing.googleapis.com/v3/urlNotifications:publish"
GSC_SITES_URL = "https://www.googleapis.com/webmasters/v3/sites"
USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GSC_INSPECT_PAGE = "https://search.google.com/search-console/inspect"


def app_resource(relative: str) -> Path:
    """Locate a bundled resource both in source runs and inside a PyInstaller EXE."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    candidate = base / relative
    if candidate.is_file():
        return candidate
    src = Path(__file__).resolve().parents[1] / relative
    return src if src.is_file() else candidate


EMBEDDED_OAUTH_CLIENT = app_resource("assets/oauth_client.json")


def has_embedded_oauth() -> bool:
    return EMBEDDED_OAUTH_CLIENT.is_file()


def gsc_inspect_link(site_url: str, url: str) -> str:
    return (
        f"{GSC_INSPECT_PAGE}"
        f"?resource_id={quote(site_url, safe='')}"
        f"&url={quote(url, safe='')}"
    )


def _friendly_error(status: int, message: str) -> str:
    low = message.lower()
    if status == 403:
        if "jobposting" in low or "broadcast" in low:
            return (
                "Google Indexing API restricted to JobPosting/BroadcastEvent pages; "
                "use 'Request Indexing' in Search Console for this URL"
            )
        if "insufficient authentication scopes" in low:
            return "Google credentials missing the required API scope"
        if "you do not own this site" in low or "not part of this property" in low:
            return (
                "You do not own this site (403). Check the exact siteUrl, or if Search Console "
                "rejected adding your service account with 'email not found', switch Auth method "
                "to 'OAuth sign-in' in Settings (Google-side bug with new service accounts)"
            )
        if "does not have permission" in low or "not authorized" in low:
            return "Google account is not authorized for this site / API (enable Indexing API in GCP)"
        return f"403 Forbidden: {message}"
    if status == 429:
        return "Google rate limit reached (429) - retry later"
    if status == 404:
        return "404: Search Console property not found - check the exact siteUrl (e.g. https://example.com/)"
    return f"HTTP {status}: {message}"


class GoogleClient:
    """Thin wrapper around URL Inspection API and Indexing API."""

    def __init__(
        self,
        service_account_json: str,
        site_url: str,
        oauth_credentials: OAuthCredentials | None = None,
    ):
        self.service_account_json = service_account_json
        self.site_url = site_url.strip()
        self._inspect_session: AuthorizedSession | None = None
        self._indexing_session: AuthorizedSession | None = None
        self.service_account_email = ""
        self.project_id = ""
        self.auth_mode = "service_account"
        if oauth_credentials is not None:
            self.auth_mode = "oauth"
            self.service_account_email = (
                oauth_credentials.token.get("account_email", "")
                if isinstance(oauth_credentials.token, dict)
                else ""
            ) or "OAuth Google account"
            session = AuthorizedSession(oauth_credentials)
            self._inspect_session = session
            self._indexing_session = session

    @classmethod
    def from_oauth(
        cls,
        oauth_client_json: str,
        site_url: str,
        token_file: str | Path | None = None,
        allow_interactive: bool = True,
    ) -> "GoogleClient":
        """Load or create OAuth credentials from a Desktop client JSON or bundled client.

        Opens the user's browser for sign-in on first use and saves the token locally.
        """
        os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
        token_path = Path(token_file or DEFAULT_TOKEN_FILE)
        creds: OAuthCredentials | None = None
        if token_path.is_file():
            try:
                creds = OAuthCredentials.from_authorized_user_file(str(token_path), OAUTH_SCOPES)
            except Exception:  # noqa: BLE001 - corrupt token -> sign in again
                creds = None
        if creds and creds.valid:
            return cls("", site_url, oauth_credentials=creds)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            cls._attach_email(creds)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(creds.to_json(), encoding="utf-8")
            return cls("", site_url, oauth_credentials=creds)
        if not allow_interactive:
            raise RuntimeError("Google sign-in required. Click 'Connect Google' in the app.")
        client_path = Path(oauth_client_json) if oauth_client_json else EMBEDDED_OAUTH_CLIENT
        if client_path.is_file():
            flow = InstalledAppFlow.from_client_secrets_file(str(client_path), OAUTH_SCOPES)
        elif has_embedded_oauth():
            config = json.loads(EMBEDDED_OAUTH_CLIENT.read_text(encoding="utf-8"))
            cfg = config.get("installed") or config.get("web") or config
            flow = InstalledAppFlow.from_client_config(cfg, OAUTH_SCOPES)
        else:
            raise RuntimeError("No Google OAuth client found. Add one in Advanced settings.")
        creds = flow.run_local_server(port=0, open_browser=True, prompt="consent")
        cls._attach_email(creds)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")
        return cls("", site_url, oauth_credentials=creds)

    def list_properties(self) -> list[str]:
        """Return the Search Console properties this Google account has access to."""
        try:
            response = self._get_inspect_session().get(GSC_SITES_URL, timeout=25)
            if response.status_code >= 400:
                return []
            data = response.json()
            return sorted(
                entry.get("siteUrl", "")
                for entry in data.get("siteEntry", [])
                if entry.get("siteUrl")
            )
        except Exception:  # noqa: BLE001
            return []


    def _credentials(self, scope: str):
        creds = service_account.Credentials.from_service_account_file(
            self.service_account_json, scopes=[scope]
        )
        if not self.service_account_email:
            self.service_account_email = getattr(creds, "service_account_email", "")
            self.project_id = getattr(creds, "project_id", "") or ""
        return creds

    def _get_inspect_session(self) -> AuthorizedSession:
        if self._inspect_session is None:
            self._inspect_session = AuthorizedSession(self._credentials(INSPECT_SCOPE))
        return self._inspect_session

    def _get_indexing_session(self) -> AuthorizedSession:
        if self._indexing_session is None:
            self._indexing_session = AuthorizedSession(self._credentials(INDEXING_SCOPE))
        return self._indexing_session

    def inspect(self, url: str) -> dict:
        """Check Google's index status for a URL via URL Inspection API.

        Returns dict: ok, indexed (bool|None), coverage, verdict, details, error.
        """
        result = {
            "ok": False,
            "indexed": None,
            "coverage": "",
            "verdict": "",
            "details": "",
            "error": "",
        }
        if not self.site_url:
            result["error"] = "Search Console property (siteUrl) is empty"
            return result
        try:
            session = self._get_inspect_session()
            response = session.post(
                INSPECT_URL,
                json={"inspectionUrl": url, "siteUrl": self.site_url},
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"Connection error: {exc}"
            return result

        if response.status_code >= 400:
            try:
                msg = response.json().get("error", {}).get("message", response.text[:300])
            except ValueError:
                msg = response.text[:300]
            result["error"] = _friendly_error(response.status_code, msg)
            if "quota" in result["error"].lower():
                result["error"] += " (URL Inspection API: 2,000 calls/day per property)"
            return result

        try:
            payload = response.json()
            status = (
                payload.get("inspectionResult", {})
                .get("indexStatusResult", {})
            )
        except ValueError:
            result["error"] = "Invalid JSON from URL Inspection API"
            return result

        coverage = status.get("coverageState", "Unknown")
        verdict = status.get("verdict", "")
        indexed = coverage.lower().startswith("indexed") and "not indexed" not in coverage.lower()
        bits = [coverage]
        if status.get("pageFetchState"):
            bits.append(f"fetch: {status['pageFetchState']}")
        if status.get("robotsTxtState"):
            bits.append(f"robots: {status['robotsTxtState']}")
        google_c = status.get("googleCanonical", "")
        user_c = status.get("userDeclaredCanonical", "")
        if google_c and user_c and google_c != user_c:
            bits.append("canonical differs from Google's choice")
        if status.get("lastCrawlTime"):
            bits.append(f"crawled: {status['lastCrawlTime'][:10]}")

        result.update(
            ok=True,
            indexed=indexed,
            coverage=coverage,
            verdict=verdict,
            details=" | ".join(bits),
        )
        return result

    def submit(self, url: str) -> dict:
        """Attempt automatic indexing via Google Indexing API (URL_UPDATED)."""
        result = {"ok": False, "message": ""}
        try:
            session = self._get_indexing_session()
            response = session.post(
                INDEXING_URL,
                json={"url": url, "type": "URL_UPDATED"},
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001
            result["message"] = f"Connection error: {exc}"
            return result

        if response.status_code >= 400:
            try:
                msg = response.json().get("error", {}).get("message", response.text[:300])
            except ValueError:
                msg = response.text[:300]
            result["message"] = _friendly_error(response.status_code, msg)
            return result

        result["ok"] = True
        result["message"] = "Submitted to Google Indexing API"
        return result

    @staticmethod
    def _attach_email(creds: OAuthCredentials) -> None:
        """Best-effort fetch of the signed-in Google email so the UI can display it."""
        try:
            resp = AuthorizedSession(creds).get(USERINFO_URL, timeout=10)
            if resp.status_code < 400:
                email = resp.json().get("email", "")
                if email and isinstance(creds.token, dict):
                    creds.token["account_email"] = email
        except Exception:  # noqa: BLE001
            pass

    def test_connection(self) -> dict:
        """Verify credentials and URL Inspection access."""
        out: dict = {"ok": False, "message": "", "email": "", "inspect": {}}
        label = "OAuth credentials" if self.auth_mode == "oauth" else "service account JSON"
        try:
            self._get_inspect_session()
            out["email"] = self.service_account_email
        except Exception as exc:  # noqa: BLE001
            out["message"] = f"Could not load {label}: {exc}"
            return out
        try:
            self._get_indexing_session()
        except Exception as exc:  # noqa: BLE001
            out["message"] = f"Indexing API credentials error: {exc}"
            return out

        if not self.site_url:
            out["message"] = (
                f"Credentials OK ({self.service_account_email}). "
                "Enter the Search Console property to test URL Inspection."
            )
            out["ok"] = True
            return out

        inspection = self.inspect(self.site_url)
        out["inspect"] = inspection
        if inspection["ok"]:
            out["ok"] = True
            out["message"] = (
                f"Connected as {self.service_account_email}\n"
                f"URL Inspection API OK - property: {self.site_url}\n"
                f"Homepage status: {inspection['coverage']}"
            )
        else:
            hint = (
                "Click 'Sign in with Google' again and use the Google account that owns "
                "the Search Console property."
                if self.auth_mode == "oauth"
                else "Enable 'Google Search Console API' in Google Cloud and add the service "
                     "account email as an Owner in Search Console. If Google says "
                     "'email not found', use 'OAuth sign-in' instead (known Google bug)."
            )
            out["message"] = (
                f"Credentials loaded ({self.service_account_email}), "
                f"but URL Inspection failed: {inspection['error']}\n{hint}"
            )
        return out
