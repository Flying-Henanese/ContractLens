from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_fixed

from pdf_parser.errors import PdfParserError


def validate_endpoint(endpoint: str, setting: str, error_type: type[PdfParserError]) -> None:
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL:
        raise error_type(f"{setting} 必须配置为有效的 HTTP(S) 地址") from None
    if url.scheme not in {"http", "https"} or not url.host:
        raise error_type(f"{setting} 必须配置为有效的 HTTP(S) 地址")


async def post_json(
    client: httpx.AsyncClient,
    endpoint: str,
    payload: dict[str, Any],
    *,
    service: str,
    error_type: type[PdfParserError],
    timeout: float,
    retries: int,
    on_retry: Callable[[], None] | None = None,
) -> dict[str, Any]:
    retryer = AsyncRetrying(
        stop=stop_after_attempt(1 + retries),
        wait=wait_fixed(0.2),
        retry=retry_if_exception_type(httpx.TransportError),
        before_sleep=(lambda _: on_retry()) if on_retry is not None else None,
        reraise=True,
    )
    try:
        async with asyncio.timeout(timeout):
            response = await retryer(client.post, endpoint, json=payload, timeout=timeout)
    except (TimeoutError, httpx.TimeoutException):
        raise error_type(f"{service} 请求超时") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise error_type(f"{service} 请求失败") from None
    if response.status_code != 200:
        raise error_type(f"{service} 请求失败（HTTP {response.status_code}）")
    try:
        body = response.json()
    except ValueError:
        raise error_type(f"{service} 响应不是 JSON") from None
    if not isinstance(body, dict):
        raise error_type(f"{service} 响应必须是 JSON 对象")
    return body
