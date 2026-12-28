"""Non-Google search engine adapters (IndexNow federation + Bing Webmaster API).

The registry makes it straightforward to add more engines later: implement
submit(urls, site_url) and register it in ENGINES.
"""

from __future__ import annotations

import secrets
from typing import Callable, Protocol
from urllib.parse import quote, urlparse

import requests


class SearchEngine(Protocol):
    name: str

    def submit(self, urls: list[str], site_url: str = "") -> tuple[bool, str]:
        ...


def generate_indexnow_key() -> str:
    """IndexNow keys are 8-128 lowercase alphanumeric / hyphen characters."""
    return secrets.token_hex(8)


class IndexNowEngine:
    """Submits to IndexNow ( Bing, Yandex, Seznam, Yep, Brave, DuckDuckGo, ... )."""

    name = "IndexNow (Bing, Yandex, ...)"
    DEFAULT_ENDPOINT = "https://api.indexnow.org/IndexNow"

    def __init__(self, key: str, endpoint: str = DEFAULT_ENDPOINT):
        self.key = key.strip()
        self.endpoint = endpoint.strip() or self.DEFAULT_ENDPOINT

    @staticmethod
    def key_file_name(key: str) -> str:
        return f"{key}.txt"

    @staticmethod
    def key_location(host: str, key: str) -> str:
        return f"https://{host}/{key}.txt"

    def submit(self, urls: list[str], site_url: str = "") -> tuple[bool, str]:
        if not self.key:
            return False, "IndexNow key is empty"
        if not urls:
            return True, "Nothing to submit"

        by_host: dict[str, list[str]] = {}
        for url in urls:
            host = urlparse(url).netloc.lower()
            if host:
                by_host.setdefault(host, []).append(url)

        errors: list[str] = []
        accepted = 0
        for host, host_urls in by_host.items():
            # IndexNow accepts up to 10,000 URLs per request; keep requests small.
            for start in range(0, len(host_urls), 100):
                batch = host_urls[start : start + 100]
                payload = {
                    "host": host,
                    "key": self.key,
                    "keyLocation": self.key_location(host, self.key),
                    "urlList": batch,
                }
                try:
                    response = requests.post(
                        self.endpoint, json=payload, timeout=25,
                        headers={"User-Agent": "AutoIndexer/1.0"},
                    )
                    if 200 <= response.status_code < 300:
                        accepted += len(batch)
                    else:
                        errors.append(
                            f"{response.status_code} for {host}: {response.text[:200]}"
                        )
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{host}: {exc}")

        if errors:
            return accepted > 0, f"IndexNow: {accepted} accepted; errors: '; '.join(errors)"
        return True, f"IndexNow: {accepted} URL(s) accepted (HTTP 200)"


class BingWebmasterEngine:
    """Official Bing Webmaster Tools URL Submission API (10,000 URLs/day)."""

    name = "Bing Webmaster API"
    ENDPOINT = "https://ssl.bing.com/webmaster/api.svc/json/SubmitUrl"

    def __init__(self, api_key: str, site_url: str = ""):
        self.api_key = api_key.strip()
        self.site_url = site_url.strip()

    def submit(self, urls: list[str], site_url: str = "") -> tuple[bool, str]:
        if not self.api_key:
            return False, "Bing API key is empty"
        target_site = self.site_url or site_url
        if not target_site:
            return False, "Bing API requires the site URL (e.g. https://example.com/)"

        endpoint = f"{self.ENDPOINT}?apikey={quote(self.api_key, safe='')}"
        ok_count = 0
        errors: list[str] = []
        for url in urls:
            try:
                response = requests.post(
                    endpoint,
                    json={"siteUrl": target_site, "url": url},
                    timeout=20,
                    headers={"User-Agent": "AutoIndexer/1.0"},
                )
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                message = data.get("Message") or data.get("ExceptionMessage") or ""
                if response.status_code < 400 and not message:
                    ok_count += 1
                else:
                    errors.append(f"{url}: {response.status_code} {message or response.text[:150]}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url}: {exc}")
        if errors:
            return ok_count > 0, f"Bing: {ok_count} accepted; errors: '; '.join(errors[:5])"
        return True, f"Bing Webmaster API: {ok_count} URL(s) accepted"


ENGINES: dict[str, Callable[..., SearchEngine]] = {
    "indexnow": lambda key, endpoint="", site_url="": IndexNowEngine(key, endpoint),
    "bing_api": lambda key, endpoint="", site_url="": BingWebmasterEngine(key, site_url),
}
