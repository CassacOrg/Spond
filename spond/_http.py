"""Shared HTTP status, transport and response checks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiohttp

from spond import InvalidResponseError, JSONDict, SpondHTTPError


def _check_status(response: aiohttp.ClientResponse) -> None:
    status = response.status
    if 200 <= status < 300 or status == 401:
        # The calling client handles bearer and chat authentication separately.
        return
    delay = None
    if status == 429:
        value = response.headers.get("Retry-After", "")
        if (
            isinstance(value, str)
            and len(value) <= 9
            and value.isascii()
            and value.isdigit()
        ):
            delay = int(value)
    raise SpondHTTPError(status, delay)


@asynccontextmanager
async def request(
    session: aiohttp.ClientSession, method: str, url: str, *, login=False, **kwargs
) -> AsyncIterator[aiohttp.ClientResponse]:
    """Keep server text, headers and request URLs out of normal diagnostics."""
    try:
        async with getattr(session, method)(url, **kwargs) as response:
            if not login:
                _check_status(response)
            yield response
    except TimeoutError:
        raise TimeoutError("Spond request timed out.") from None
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
