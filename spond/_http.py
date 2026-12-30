"""Shared HTTP status, transport and response checks."""

import asyncio
import math
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from email.utils import format_datetime, parsedate_to_datetime

import aiohttp

from spond import InvalidResponseError, JSONDict, SpondHTTPError


class TransientHTTPError(SpondHTTPError):
    """A response eligible for a bounded read retry."""


class DisconnectedError(aiohttp.ClientError):
    """The connection was reset or the server disconnected."""


def _retry_after(value: str) -> int | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if len(value) <= 9 and value.isascii() and value.isdigit():
        return int(value)
    if len(value) != 29 or not value.endswith(" GMT"):
        return None
    try:
        date = parsedate_to_datetime(value)
        if format_datetime(date, usegmt=True) != value:
            return None
        return max(0, math.ceil(date.timestamp() - time.time()))
    except (ValueError, OverflowError, OSError):
        return None


def response_delay(response: aiohttp.ClientResponse) -> int | None:
    headers = response.headers
    if "Retry-After" not in headers:
        return None
    if hasattr(headers, "getall") and len(headers.getall("Retry-After")) != 1:
        return None
    return _retry_after(headers["Retry-After"])


def _check_status(response: aiohttp.ClientResponse) -> None:
    status = response.status
    if 200 <= status < 300 or status == 401:
        # The calling client handles bearer and chat authentication separately.
        return
    if status in (408, 429, 500, 502, 503, 504):
        delay = response_delay(response)
        if "Retry-After" in response.headers and delay is None:
            raise SpondHTTPError(status)
        if response.history:
            raise SpondHTTPError(status, delay)
        raise TransientHTTPError(status, delay)
    raise SpondHTTPError(status)


class ReadRetries:
    """One budget per operation, including all transaction pages."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    async def wait(self, error: Exception) -> bool:
        if self.used >= self.limit:
            return False
        delay = error.retry_after if isinstance(error, TransientHTTPError) else None
        if delay is None:
            delay = 2**self.used
        if delay > 30:
            # Never shorten a delay requested by the server.
            return False
        self.used += 1
        await asyncio.sleep(delay)
        return True


@asynccontextmanager
async def request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    login=False,
    attempt_timeout: float | None = None,
    **kwargs,
) -> AsyncIterator[aiohttp.ClientResponse]:
    """Keep server text, headers and request URLs out of normal diagnostics."""
    try:
        async with (
            asyncio.timeout(attempt_timeout),
            getattr(session, method)(url, **kwargs) as response,
        ):
            if not login:
                _check_status(response)
            yield response
    except TimeoutError:
        raise TimeoutError("Spond request timed out.") from None
    except (aiohttp.ServerDisconnectedError, ConnectionResetError):
        raise DisconnectedError("Spond connection interrupted.") from None
    except (aiohttp.ClientError, OSError):
        raise aiohttp.ClientError("Spond transport failed.") from None


async def _json(response: aiohttp.ClientResponse):
    if response.content_length == 0:
        raise InvalidResponseError("Empty JSON response.")
    try:
        return await response.json()
    except (aiohttp.ContentTypeError, ValueError, RecursionError):
        raise InvalidResponseError("Invalid JSON response.") from None


async def read_object(response: aiohttp.ClientResponse) -> JSONDict:
    data = await _json(response)
    if not isinstance(data, dict):
        raise InvalidResponseError("Expected a JSON object.")
    return data


async def read_list(
    response: aiohttp.ClientResponse, *, transactions: bool = False
) -> list[JSONDict] | None:
    data = await _json(response)
    if data is None and not transactions:
        return None
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        if transactions:
            raise InvalidResponseError("Expected a list of transactions.")
        raise InvalidResponseError("Expected a list of JSON objects.")
    return data
