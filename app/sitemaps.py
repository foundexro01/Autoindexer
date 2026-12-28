"""Sitemap.xml / sitemapindex reader and URL list utilities."""

from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

import requests

MAX_SITEMAP_BYTES = 40 * 1024 * 1024  # 40 MB guard
MAX_URLS = 50_000
MAX_DEPTH = 3


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def normalize_url(raw: str) -> str | None:
    url = (raw or "").strip()
    if not url or "#" in url:
        return None
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return url


def dedupe(urls: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        clean = normalize_url(url)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def load_url_file(path: str) -> list[str]:
    """Read URLs from a .txt / .csv file (one per line or comma/semicolon separated)."""
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    parts = re.split(r"[\r\n,;]+", text)
    return dedupe(parts)


def fetch_sitemap_urls(
    sitemap_url: str,
    session: requests.Session | None = None,
    max_urls: int = MAX_URLS,
) -> tuple[list[str], list[str]]:
    """Fetch a sitemap (following <sitemapindex> up to MAX_DEPTH).

    Returns (urls, errors).
    """
    sess = session or requests.Session()
    sess.headers.setdefault("User-Agent", "AutoIndexer/1.0 (+https://search.google.com/search-console)")
    urls: list[str] = []
    errors: list[str] = []
    visited: set[str] = set()

    def walk(target: str, depth: int) -> None:
        if depth > MAX_DEPTH or target in visited or len(urls) >= max_urls:
            return
        visited.add(target)
        try:
            response = sess.get(target, timeout=25)
            response.raise_for_status()
            content = response.content
            if content[:2] == b"\x1f\x8b":  # gzip magic (some servers omit Content-Encoding)
                content = gzip.decompress(content)
            if len(content) > MAX_SITEMAP_BYTES:
                errors.append(f"Sitemap too large (>40 MB): {target}")
                return
            root = ET.fromstring(content)
        except Exception as exc:  # noqa: BLE001 - report any network/XML problem cleanly
            errors.append(f"{target}: {exc}")
            return

        root_tag = _local_name(root.tag)
        children = list(root)
        if root_tag == "sitemapindex":
            for node in children:
                if _local_name(node.tag) != "sitemap":
                    continue
                for child in node:
                    if _local_name(child.tag) == "loc" and child.text:
                        walk(child.text.strip(), depth + 1)
                        if len(urls) >= max_urls:
                            return
        elif root_tag == "urlset":
            for node in children:
                if _local_name(node.tag) != "url":
                    continue
                for child in node:
                    if _local_name(child.tag) == "loc" and child.text:
                        clean = normalize_url(child.text)
                        if clean:
                            urls.append(clean)
                            if len(urls) >= max_urls:
                                return
        else:
            errors.append(f"Unknown sitemap root <{root_tag}>: {target}")

    walk(sitemap_url.strip(), 1)
    return dedupe(urls), errors
