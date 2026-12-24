"""A bounded, GET-only HTTP client for adapters (standard library only).

It never follows redirects, ignores proxy environment variables, applies one timeout to
connecting and reading, caps every body and classifies failures into
:class:`~phasyn_components.external_sources.model.ExternalSourceError` kinds.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, NoReturn

from .model import ExternalSourceError


DEFAULT_TIMEOUT_S = 10.0
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_MEDIA_BYTES = 64 * 1024 * 1024
_CHUNK = 256 * 1024
_HTTP_NOT_FOUND = 404
_ERROR_TEXT_BYTES = 2048


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


def check_base_url(url: str) -> str:
    """Accept a plain ``http(s)://host[:port][/prefix]`` address and normalise it.

    Raises:
        ExternalSourceError: ``config`` for another scheme, credentials, a query or a fragment.
    """
    text = url.strip().rstrip("/")
    parts = urllib.parse.urlsplit(text)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ExternalSourceError(
            "config",
            "外部來源位址必須是 http(s)://主機:埠，不含帳密、查詢字串或片段",
            details={"url": text[:200]},
        )
    return text


class ReadOnlyHttp:
    """GET JSON documents and binary bodies below one base address."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_json_bytes: int = MAX_JSON_BYTES,
        max_media_bytes: int = MAX_MEDIA_BYTES,
    ) -> None:
        """Validate the base address and prepare an opener without proxies or redirects."""
        if not 0 < timeout_s <= 600:  # noqa: PLR2004 - documented upper bound
            raise ExternalSourceError("config", "逾時秒數必須介於 0 與 600 之間")
        self.base_url = check_base_url(base_url)
        self.timeout_s = timeout_s
        self.max_json_bytes = max_json_bytes
        self.max_media_bytes = max_media_bytes
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )

    def get_json(self, path: str) -> Any:
        """GET ``path`` and decode a JSON body.

        Raises:
            ExternalSourceError: classified transport, status, size or decoding failure.
        """
        data, _ = self._get(path, "application/json", self.max_json_bytes)
        try:
            return json.loads(data)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ExternalSourceError(
                "invalid_response",
                "外部來源回應不是有效的 JSON",
                details={"path": path},
            ) from exc

    def get_bytes(self, path: str) -> tuple[bytes, str]:
        """GET ``path`` and return its body and media type.

        Raises:
            ExternalSourceError: classified transport, status or size failure.
        """
        return self._get(path, "*/*", self.max_media_bytes)

    def _get(self, path: str, accept: str, limit: int) -> tuple[bytes, str]:
        if not path.startswith("/") or "//" in path or ".." in path.split("/"):
            raise ExternalSourceError(
                "config", "外部來源路徑無效", details={"path": path}
            )
        url = self.base_url + path
        request = urllib.request.Request(  # noqa: S310 - scheme checked in check_base_url
            url, method="GET", headers={"Accept": accept}
        )
        try:
            with self._opener.open(request, timeout=self.timeout_s) as response:
                media_type = response.headers.get_content_type()
                body = _read_bounded(response, limit, path)
        except urllib.error.HTTPError as exc:
            _raise_status(exc, path)
        except TimeoutError as exc:
            raise _timeout(path, self.timeout_s) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError | socket.timeout):
                raise _timeout(path, self.timeout_s) from exc
            raise ExternalSourceError(
                "unavailable",
                f"無法連線到外部來源 {self.base_url}，請確認服務已啟動",
                details={"url": self.base_url, "reason": type(exc.reason).__name__},
            ) from exc
        except (ConnectionError, OSError) as exc:
            raise ExternalSourceError(
                "unavailable",
                f"與外部來源 {self.base_url} 的連線中斷",
                details={"url": self.base_url, "reason": type(exc).__name__},
            ) from exc
        return body, media_type


def _read_bounded(response: Any, limit: int, path: str) -> bytes:
    declared = response.headers.get("Content-Length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _too_large(path, limit)
    chunks: list[bytes] = []
    total = 0
    while chunk := response.read(_CHUNK):
        total += len(chunk)
        if total > limit:
            raise _too_large(path, limit)
        chunks.append(chunk)
    return b"".join(chunks)


def _raise_status(exc: urllib.error.HTTPError, path: str) -> NoReturn:
    code = ""
    message = ""
    try:
        doc = json.loads(exc.read(_ERROR_TEXT_BYTES) or b"null")
    except (OSError, ValueError):
        doc = None
    finally:
        exc.close()
    if isinstance(doc, dict):
        code = str(doc.get("code", ""))[:80]
        message = str(doc.get("message", ""))[:300]
    details = {"path": path, "status": exc.code, "remote_code": code}
    if exc.code == _HTTP_NOT_FOUND:
        raise ExternalSourceError(
            "not_found", message or "外部來源找不到這個項目", details=details
        ) from None
    raise ExternalSourceError(
        "invalid_response",
        f"外部來源回應 HTTP {exc.code}" + (f"：{message}" if message else ""),
        details=details,
    ) from None


def _timeout(path: str, timeout_s: float) -> ExternalSourceError:
    return ExternalSourceError(
        "timeout",
        f"外部來源在 {timeout_s:g} 秒內沒有回應",
        details={"path": path, "timeout_s": timeout_s},
    )


def _too_large(path: str, limit: int) -> ExternalSourceError:
    return ExternalSourceError(
        "too_large",
        "外部來源回應超過容量上限",
        details={"path": path, "limit_bytes": limit},
    )
