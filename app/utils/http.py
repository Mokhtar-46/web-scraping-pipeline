from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, Optional

import requests


DEFAULT_TIMEOUT = 20
DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


class HttpRequestError(RuntimeError):
    def __init__(self, url: str, message: str):
        super().__init__(f"{message} (url={url})")
        self.url = url


def _build_headers(user_agent: Optional[str], extra_headers: Optional[Dict[str, str]]) -> Dict[str, str]:
    headers = {
        "User-Agent": user_agent or DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if extra_headers:
        headers.update(extra_headers)
    return headers


def http_get(
    url: str,
    timeout: Optional[int] = None,
    user_agent: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    logger: Optional[logging.Logger] = None,
    stream: bool = False,
) -> requests.Response:
    resolved_timeout = timeout or DEFAULT_TIMEOUT
    final_headers = _build_headers(user_agent, headers)
    try:
        response = requests.get(url, timeout=resolved_timeout, headers=final_headers, stream=stream)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise HttpRequestError(url, f"HTTP request failed: {exc}") from exc

    if logger:
        size = response.headers.get("Content-Length")
        byte_count = size if size is not None else len(response.content)
        logger.debug("HTTP GET %s | status=%s | bytes=%s", url, response.status_code, byte_count)
    return response


def fetch_html(
    url: str,
    timeout: Optional[int] = None,
    user_agent: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    logger: Optional[logging.Logger] = None,
    min_length: int = 200,
) -> str:
    response = http_get(url, timeout, user_agent, headers, logger)
    text = response.text
    if min_length and len(text) < min_length:
        raise HttpRequestError(url, f"HTML payload too small ({len(text)} chars)")
    return text


def download_binary(
    url: str,
    dest_path: Path,
    timeout: Optional[int] = None,
    user_agent: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
    logger: Optional[logging.Logger] = None,
    min_bytes: int = 1_024,
    expected_content_type: Optional[str] = None,
) -> Path:
    response = http_get(url, timeout, user_agent, headers, logger)
    content = response.content
    if expected_content_type:
        content_type = response.headers.get("Content-Type", "").lower()
        if expected_content_type.lower() not in content_type:
            raise HttpRequestError(url, f"Unexpected content type: {content_type}")
    if min_bytes and len(content) < min_bytes:
        raise HttpRequestError(url, f"Binary payload too small ({len(content)} bytes)")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(content)
    return dest_path
