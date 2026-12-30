"""Offline HTTP status, response integrity and diagnostic checks."""

import asyncio
import traceback
from json import JSONDecodeError
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from spond import InvalidResponseError, SpondHTTPError
from spond.club import SpondClub
from spond.spond import Spond

pytestmark = pytest.mark.asyncio
IDENTIFIER = "PRIVATE"


def reply(client, status=200, body=None, method="get"):
    request = MagicMock()
    response = request.return_value.__aenter__.return_value
    response.status = status
    response.headers = {}
    response.content_type = "application/json"
    response.json = AsyncMock(return_value=body)
    response.read = AsyncMock(return_value=b"PRIVATE")
    response.text = AsyncMock(return_value="PRIVATE")
    setattr(client.clientsession, method, request)
    return response


def check_safe(error):
    assert "PRIVATE" not in str(error)
    assert "PRIVATE" not in repr(error)
    assert "PRIVATE" not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    ("operation", "args", "method"),
    [
        ("get_profile", (), "get"),
        ("get_groups", (), "get"),
        ("get_events", (), "get"),
        ("get_event", ("PRIVATE",), "get"),
        ("get_event_attendance_xlsx", ("PRIVATE",), "get"),
        ("get_posts", (), "get"),
        ("get_messages", (), "get"),
        ("change_response", ("PRIVATE", "member", {}), "put"),
        ("send_message", ("test", None, None, "thread"), "post"),
    ],
)
async def test_http_failure_never_reads_body(operation, args, method):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        client._auth = "chat"
        client._chat_url = "https://chat.invalid"
        response = reply(client, 503, {"message": "PRIVATE"}, method)
        with pytest.raises(SpondHTTPError) as error:
            await getattr(client, operation)(*args)
        check_safe(error.value)
        assert error.value.status == 503
        assert error.value.retry_after is None
        response.json.assert_not_awaited()
        response.text.assert_not_awaited()
        response.read.assert_not_awaited()
        getattr(client.clientsession, method).assert_called_once()


@pytest.mark.parametrize(
    ("value", "delay"),
    [
        ("0", 0),
        ("30", 30),
        ("-1", None),
        ("PRIVATE", None),
        pytest.param("1" * 5000, None, id="oversized-retry-after"),
    ],
)
async def test_rate_limit_never_replays(value, delay):
    async with SpondClub("test@example.invalid", "unused") as client:
        client.token = "token"
        client.reauthenticate_on_401 = True
        client.login = AsyncMock()
        response = reply(client, 429)
        response.headers = {"Retry-After": value}
        with pytest.raises(SpondHTTPError) as error:
            await client.get_transactions(IDENTIFIER)
        assert error.value.status == 429
        assert error.value.retry_after == delay
        check_safe(error.value)
        client.clientsession.get.assert_called_once()
        client.login.assert_not_awaited()


@pytest.mark.parametrize("body", [{"error": "PRIVATE"}, [1], "PRIVATE"])
async def test_wrong_shape_preserves_groups(body):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        client.groups = [{"id": "old"}]
        reply(client, body=body)
        with pytest.raises(InvalidResponseError) as error:
            await client.get_groups()
        check_safe(error.value)
        assert client.groups == [{"id": "old"}]


@pytest.mark.parametrize(
    "failure",
    [
        JSONDecodeError("PRIVATE", "PRIVATE", 0),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "PRIVATE"),
        aiohttp.ContentTypeError(None, (), message="PRIVATE"),
    ],
)
async def test_invalid_json_preserves_profile(failure):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        client.profile = {"id": "old"}
        reply(client).json.side_effect = failure
        with pytest.raises(InvalidResponseError) as error:
            await client.get_profile()
        check_safe(error.value)
        assert client.profile == {"id": "old"}


@pytest.mark.parametrize("where", ["enter", "read", "exit"])
async def test_timeout_is_safe_and_does_not_publish_partial_results(where):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        client.groups = [{"id": "old"}]
        response = reply(client, body=[])
        context = client.clientsession.get.return_value
        stage = {
            "enter": context.__aenter__,
            "read": response.json,
            "exit": context.__aexit__,
        }
        stage[where].side_effect = TimeoutError("PRIVATE")
        with pytest.raises(TimeoutError) as error:
            await client.get_groups()
        check_safe(error.value)
        client.clientsession.get.assert_called_once()
        assert client.groups == [{"id": "old"}]


async def test_login_transport_failure_keeps_session_open():
    async with Spond("test@example.invalid", "unused") as client:
        reply(client, method="post")
        client.clientsession.post.return_value.__aenter__.side_effect = (
            aiohttp.ClientConnectionError("PRIVATE")
        )
        with pytest.raises(aiohttp.ClientError) as error:
            await client.get_groups()
        check_safe(error.value)
        assert not client.closed
        assert client.token is None


async def test_cancellation_propagates():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        reply(client).json.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await client.get_groups()


async def test_missing_event_does_not_echo_identifier():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        reply(client, 404)
        with pytest.raises(KeyError) as error:
            await client.get_event(IDENTIFIER)
        check_safe(error.value)


async def test_mismatched_event_prevents_write():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "token"
        reply(client, body={"id": "other"})
        client.clientsession.post = MagicMock()
        with pytest.raises(InvalidResponseError):
            await client.update_event("event", {})
        client.clientsession.post.assert_not_called()
