from __future__ import annotations

import asyncio
import json
import ssl
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, AsyncGenerator, Callable, Dict, Optional

import httpx

from core_ai.types import StreamEvent

HARD_ERROR_MAX_RETRIES = 3

_NON_RETRYABLE_STREAM_ERROR_CODES = {
    "authentication_error",
    "billing_error",
    "billing_hard_limit_reached",
    "content_policy_violation",
    "context_length_exceeded",
    "failed_precondition",
    "insufficient_quota",
    "invalid_argument",
    "invalid_prompt",
    "invalid_request_error",
    "not_found",
    "not_found_error",
    "permission_denied",
    "permission_error",
    "request_too_large",
    "unauthenticated",
}

_SSL_MAC_MARKERS = (
    "bad record mac",
    "bad_record_mac",
    "decryption failed or bad record mac",
    "mac verify failure",
    "sslv3 alert bad record mac",
)

_RETRYABLE_HTTP_STATUSES = {408, 409, 429}
_PAYLOAD_TOO_LARGE_STATUSES = {400, 413, 422}
_CONTEXT_EXCEEDED_MARKERS = (
    "context length",
    "context limit",
    "context size",
    "context window",
    "context_length_exceeded",
    "input is too long",
    "input token count",
    "maximum context",
    "maximum prompt length",
    "prompt is too long",
    "too many tokens",
)
_PAYLOAD_TOO_LARGE_MARKERS = (
    *_CONTEXT_EXCEEDED_MARKERS,
    "entity too large",
    "payload too large",
    "request too large",
)


STREAM_END: Dict[str, Any] = {"type": "[DONE]"}


class ProviderAuthError(RuntimeError):
    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class RequestTooLargeError(httpx.HTTPStatusError):
    """The provider refused the request for its size.

    ``context_exceeded`` is true when the model's context window is the reason,
    and false when the body has too many bytes, usually because of images.
    """

    def __init__(self, response: httpx.Response, *, context_exceeded: bool = False,
                 detail: str = "") -> None:
        super().__init__(
            f"Request too large for the provider. Reduce the input and try again. {detail}".rstrip(),
            request=response.request,
            response=response,
        )
        self.status_code = response.status_code
        self.context_exceeded = context_exceeded


class RetryableStreamError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        retry_after: Optional[float] = None,
        reason: str = "stream_error",
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.reason = reason


def is_retryable_http_status(status: int) -> bool:
    return status in _RETRYABLE_HTTP_STATUSES or status >= 500


def payload_too_large(response: httpx.Response) -> bool:
    if response.status_code == 413:
        return True
    if response.status_code not in _PAYLOAD_TOO_LARGE_STATUSES:
        return False
    detail = _error_text(response)
    return any(marker in detail for marker in _PAYLOAD_TOO_LARGE_MARKERS)


def raise_if_request_too_large(response: httpx.Response) -> None:
    if payload_too_large(response):
        raise RequestTooLargeError(response, context_exceeded=_exceeds_context(_error_text(response)))


def is_ssl_mac_error(exc: BaseException) -> bool:
    for item in _exception_chain(exc):
        message = str(item).lower()
        if any(marker in message for marker in _SSL_MAC_MARKERS):
            return True
        if isinstance(item, ssl.SSLError) and "mac" in message:
            return True
    return False


def apply_refreshed_credentials(provider: Any, refreshed: Any) -> bool:
    if not isinstance(refreshed, dict):
        return False
    api_key = str(refreshed.get("api_key") or "")
    try:
        current = str(provider.api_key or "")
    except AttributeError:
        current = ""
    if not api_key or api_key == current:
        return False
    provider.api_key = api_key
    headers = refreshed.get("extra_headers")
    if isinstance(headers, dict):
        provider.extra_headers = {str(key): str(value) for key, value in headers.items()}
    base_url = refreshed.get("base_url")
    if isinstance(base_url, str) and base_url.strip() and "base_url" in vars(provider):
        provider.base_url = base_url.rstrip("/")
    return True


def is_auth_failure(exc: BaseException) -> bool:
    for item in _exception_chain(exc):
        if isinstance(item, ProviderAuthError):
            return True
        status = _http_status(item)
        if status in {401, 403}:
            return True
        message = str(item).lower()
        if any(
            marker in message
            for marker in (
                "invalid or expired credentials",
                "invalid api key",
                "invalid token",
                "token expired",
                "token is expired",
                "token has expired",
                "expired token",
                "access token expired",
                "no auth context",
            )
        ):
            return True
    return False


def is_retryable(exc: BaseException) -> bool:
    if is_ssl_mac_error(exc):
        return True
    if any(isinstance(item, ssl.SSLError) for item in _exception_chain(exc)):
        return True
    if isinstance(exc, RetryableStreamError):
        return True
    if isinstance(exc, httpx.TransportError):
        return True
    if is_auth_failure(exc):
        return False
    status = _http_status(exc)
    if status is None:
        return False
    return is_retryable_http_status(status)


def retry_reason_for(exc: BaseException) -> str:
    if is_ssl_mac_error(exc):
        return "ssl_mac_error"
    if any(isinstance(item, ssl.SSLError) for item in _exception_chain(exc)):
        return "ssl_error"
    if isinstance(exc, RetryableStreamError):
        return exc.reason
    status = _http_status(exc)
    if status == 429:
        return "rate_limit"
    if status is not None and (status >= 500 or status in {408, 409}):
        return "server_error"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    return "connection_error"


def retry_after(response: httpx.Response, attempt: int) -> float:
    value = response.headers.get("retry-after")
    if value:
        try:
            return max(float(value), 0.0)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(
                    (retry_at - datetime.now(timezone.utc)).total_seconds(),
                    0.0,
                )
            except (TypeError, ValueError, OverflowError):
                pass
    return float(min(2 ** (attempt - 1), 60))


async def stream_with_retries(
    factory: Callable[[], AsyncGenerator[StreamEvent, None]],
    *,
    max_retries: int = HARD_ERROR_MAX_RETRIES,
) -> AsyncGenerator[StreamEvent, None]:
    attempt = 0
    while True:
        yielded_output = False
        try:
            async for event in factory():
                if event.type not in {"retry", "done"}:
                    yielded_output = True
                yield event
            return
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                raise_if_request_too_large(exc.response)
            if not is_retryable(exc) or attempt >= max_retries:
                raise
            attempt += 1
            delay = _retry_delay(exc, attempt)
            yield StreamEvent(
                type="retry",
                retry_after=delay,
                retry_attempt=attempt,
                retry_reason=retry_reason_for(exc),
                retry_resets_stream=yielded_output,
            )
            await asyncio.sleep(delay)


async def iter_sse_json(response: httpx.Response) -> AsyncGenerator[Dict[str, Any], None]:
    done = False
    async for line in response.aiter_lines():
        if done:
            continue
        line = line.strip()
        if not line.startswith("data: "):
            continue
        raw = line[6:]
        if raw == "[DONE]":
            done = True
            yield STREAM_END
            continue
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            event_type = str(data.get("type") or "").lower()
            nested_response = data.get("response") or {}
            nested_error = (
                nested_response.get("error")
                if isinstance(nested_response, dict)
                else None
            )
            if (
                data.get("error")
                or nested_error
                or event_type == "error"
                or event_type.endswith(".failed")
            ):
                _raise_stream_error(data, response)
            yield data


def _error_text(response: httpx.Response) -> str:
    try:
        return (response.text or "").lower()
    except httpx.ResponseNotRead:
        return ""


def _exceeds_context(detail: str) -> bool:
    return any(marker in detail for marker in _CONTEXT_EXCEEDED_MARKERS)


def _exception_chain(exc: BaseException) -> tuple[BaseException, ...]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return tuple(chain)


def _http_status(exc: BaseException) -> Optional[int]:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    return None


def _raise_stream_error(data: Dict[str, Any], http_response: httpx.Response) -> None:
    response = data.get("response") or {}
    if not isinstance(response, dict):
        response = {}
    error = data.get("error") or response.get("error") or {}
    if not isinstance(error, dict):
        error = {"message": error}

    code_value = error.get("code") or data.get("code")
    status_value = error.get("status") or data.get("status")
    error_type_value = error.get("type") or data.get("error_type")
    identifiers = {
        str(value).lower()
        for value in (code_value, status_value, error_type_value)
        if value is not None
    }
    message = str(
        error.get("message")
        or data.get("message")
        or response.get("message")
        or "Provider stream error"
    )
    if _exceeds_context(" ".join((*identifiers, message)).lower()):
        raise RequestTooLargeError(http_response, context_exceeded=True, detail=message)

    numeric_status: Optional[int] = None
    for value in (code_value, status_value):
        try:
            numeric_status = int(value)
        except (TypeError, ValueError):
            continue
        break

    retryable_status = numeric_status in _RETRYABLE_HTTP_STATUSES or (
        numeric_status is not None and numeric_status >= 500
    )
    terminal_status = (
        numeric_status is not None
        and 400 <= numeric_status < 500
        and not retryable_status
    )
    if terminal_status or identifiers & _NON_RETRYABLE_STREAM_ERROR_CODES:
        raise RuntimeError(message)
    raise RetryableStreamError(message)


def _retry_delay(exc: BaseException, attempt: int) -> float:
    if isinstance(exc, RetryableStreamError) and exc.retry_after is not None:
        return exc.retry_after
    if isinstance(exc, httpx.HTTPStatusError):
        return retry_after(exc.response, attempt)
    return float(min(2 ** (attempt - 1), 60))
