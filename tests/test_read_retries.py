"""Offline tests of per-attempt deadlines and bounded bearer reads."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, call, patch

import aiohttp
import pytest
from multidict import CIMultiDict

from spond import AuthenticationError, InvalidResponseError, SpondHTTPError
from spond.club import SpondClub
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


def reply(status=200, body=None, delay=None):
    context = MagicMock()
    response = context.__aenter__.return_value
    response.history = ()
    response.status = status
    response.headers = CIMultiDict()
    if delay is not None:
        response.headers.add("Retry-After", delay)
    response.json = AsyncMock(return_value=body)
    return context


@pytest.mark.parametrize("kind", [Spond, SpondClub])
async def test_defaults_and_limits(kind):
    async with kind("user", "unused") as client:
        assert client.request_timeout is None
        assert client.max_read_retries == 0
        for seconds in (0, -1, True, "5", float("nan"), float("inf"), 86401):
            with pytest.raises(ValueError):
                client.request_timeout = seconds
        for limit in (-1, 4, True, "2", 1.5):
            with pytest.raises(ValueError):
                client.max_read_retries = limit
        client.request_timeout = 1.5
        client.request_timeout = None
        assert client.request_timeout is None


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_bounded_backoff_and_cache(status):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.profile = {"id": "old"}
        client.max_read_retries = 3
        get = MagicMock(side_effect=[reply(status) for _ in range(4)])
        client.clientsession.get = get
        with (
            patch("spond._http.asyncio.sleep") as sleep,
            pytest.raises(SpondHTTPError) as caught,
        ):
            await client.get_profile()
        assert caught.value.status == status
        assert get.call_count == 4
        assert sleep.await_args_list == [call(1), call(2), call(4)]
        assert client.profile == {"id": "old"}


@pytest.mark.parametrize(
    ("delay", "seconds"),
    [
        ("0", 0),
        ("30", 30),
        ("Thu, 01 Jan 1970 00:00:12 GMT", 2),
        ("Thu, 01 Jan 1970 00:00:01 GMT", 0),
    ],
)
async def test_server_delay_and_release(delay, seconds):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.max_read_retries = 1
        first = reply(503, delay=delay)
        second = reply(body={"id": "new"})
        client.clientsession.get = MagicMock(side_effect=[first, second])

        async def wait(duration):
            assert duration == seconds
            first.__aexit__.assert_awaited_once()

        with (
            patch("spond._http.time.time", return_value=10.25),
            patch("spond._http.asyncio.sleep", side_effect=wait) as sleep,
        ):
            assert await client.get_profile() == {"id": "new"}
        sleep.assert_awaited_once_with(seconds)


@pytest.mark.parametrize(
    "delay",
    [
        "31",
        "-1",
        "invalid",
        "",
        pytest.param("9" * 5000, id="oversized-retry-after"),
        "duplicate",
    ],
)
async def test_unusable_or_excessive_delay_stops(delay):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.max_read_retries = 2
        response = reply(429, delay="1" if delay == "duplicate" else delay)
        if delay == "duplicate":
            response.__aenter__.return_value.headers.add("Retry-After", "2")
        client.clientsession.get = MagicMock(return_value=response)
        with (
            patch("spond._http.asyncio.sleep") as sleep,
            pytest.raises(SpondHTTPError),
        ):
            await client.get_profile()
        sleep.assert_not_awaited()
        client.clientsession.get.assert_called_once()


@pytest.mark.parametrize("enabled", [False, True])
async def test_deadline_in_response_body(enabled):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.request_timeout = 0.05
        client.max_read_retries = int(enabled)
        first = reply()
        first.__aenter__.return_value.json.side_effect = asyncio.Event().wait
        get = MagicMock(side_effect=[first, reply(body={"id": "new"})])
        client.clientsession.get = get
        with patch("spond._http.asyncio.sleep") as sleep:
            if enabled:
                assert await client.get_profile() == {"id": "new"}
                sleep.assert_awaited_once_with(1)
            else:
                with pytest.raises(TimeoutError, match="Spond request timed out"):
                    await client.get_profile()
                sleep.assert_not_awaited()
        first.__aexit__.assert_awaited_once()
        assert get.call_count == 1 + int(enabled)


@pytest.mark.parametrize(
    "error", [ConnectionResetError, aiohttp.ServerDisconnectedError]
)
async def test_disconnect_then_success(error):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.max_read_retries = 1
        get = MagicMock(side_effect=[error("PRIVATE"), reply(body=[])])
        client.clientsession.get = get
        with patch("spond._http.asyncio.sleep"):
            assert await client.get_groups() == []
        assert get.call_count == 2


@pytest.mark.parametrize(
    ("result", "error", "limit"),
    [
        (reply(503), SpondHTTPError, 0),
        (reply(403), SpondHTTPError, 3),
        (reply(body="bad"), InvalidResponseError, 3),
        (aiohttp.ClientConnectionError("PRIVATE"), aiohttp.ClientError, 3),
    ],
)
async def test_no_retry_by_default_or_for_permanent_errors(result, error, limit):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.max_read_retries = limit
        client.clientsession.get = MagicMock(side_effect=[result])
        with pytest.raises(error) as caught:
            await client.get_profile()
        assert "PRIVATE" not in str(caught.value)
        client.clientsession.get.assert_called_once()


@pytest.mark.parametrize(
    ("method", "name", "args", "error"),
    [
        ("post", "login", (), AuthenticationError),
        ("post", "_login_chat", (), SpondHTTPError),
        ("post", "send_message", ("text", None, None, "thread"), SpondHTTPError),
        ("put", "change_response", ("event", "member", {}), SpondHTTPError),
        ("get", "get_messages", (), SpondHTTPError),
    ],
)
async def test_never_repeat_login_writes_or_chat(method, name, args, error):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client._auth = "chat"
        client._chat_url = "https://chat.invalid"
        client.max_read_retries = 3
        send = MagicMock(side_effect=[reply(503, delay="0")])
        setattr(client.clientsession, method, send)
        with pytest.raises(error):
            await getattr(client, name)(*args)
        send.assert_called_once()


async def test_pagination_shares_budget_and_preserves_previous_result():
    async with SpondClub("user", "unused") as client:
        client.token = "token"
        client.max_read_retries = 1
        client.transactions = [{"id": "old"}]
        pages = [reply(503, delay="0"), reply(body=[{"id": "new"}]), reply(503)]
        get = MagicMock(side_effect=pages)
        client.clientsession.get = get
        with pytest.raises(SpondHTTPError):
            await client.get_transactions("club", skip=5)
        offsets = [item.kwargs["params"]["skip"] for item in get.call_args_list]
        assert offsets == [5, 5, 6]
        assert client.transactions == [{"id": "old"}]


async def test_401_does_not_reset_transient_budget():
    async with Spond("user", "unused") as client:
        client.token = "old"
        client.max_read_retries = 1
        client.reauthenticate_on_401 = True
        login = reply(body={"accessToken": {"token": "new"}})
        client.clientsession.post = MagicMock(side_effect=[login])
        get = MagicMock(side_effect=[reply(429, delay="0"), reply(401), reply(503)])
        client.clientsession.get = get
        with pytest.raises(SpondHTTPError, match="503"):
            await client.get_profile()
        client.clientsession.post.assert_called_once()
        assert get.call_count == 3
        assert client.token == "new"


@pytest.mark.parametrize("cancel", [True, False])
async def test_stop_during_backoff(cancel):
    async with Spond("user", "unused") as client:
        client.token = "token"
        client.max_read_retries = 1
        client.clientsession.get = MagicMock(side_effect=[reply(503)])

        async def stop(_):
            if cancel:
                raise asyncio.CancelledError
            await client.close()

        with (
            patch("spond._http.asyncio.sleep", side_effect=stop),
            pytest.raises(asyncio.CancelledError if cancel else SpondHTTPError),
        ):
            await client.get_profile()
        client.clientsession.get.assert_called_once()
