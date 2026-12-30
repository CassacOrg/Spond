"""Distinguish HTTP login failures while preserving automatic rejection cleanup."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from multidict import CIMultiDict

from spond import AuthenticationError, LoginHTTPError, SpondHTTPError
from spond.club import SpondClub
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


def response(status, body):
    context = MagicMock()
    reply = context.__aenter__.return_value
    reply.status = status
    reply.history = ()
    reply.headers = CIMultiDict()
    reply.json = AsyncMock(return_value=body)
    return context


@pytest.mark.parametrize("factory", [Spond, SpondClub])
@pytest.mark.parametrize("status", [408, 429, 500, 501, 502, 503, 504, 599])
async def test_http_failure_ignores_token_and_never_replays(factory, status):
    async with factory("test@example.invalid", "unused") as client:
        client.token = "previous"
        client.max_read_retries = 3
        failure = response(
            status,
            {
                "accessToken": {"token": "PRIVATE"},
                "loginToken": "PRIVATE",
                "errorKey": "twoFactorRequired",
            },
        )
        client.clientsession.post = MagicMock(return_value=failure)
        with pytest.raises(LoginHTTPError) as caught:
            await client.login()
        error = caught.value
        assert isinstance(error, AuthenticationError)
        assert isinstance(error, SpondHTTPError)
        assert error.status == status
        assert error.retry_after is None
        assert str(error) == f"Request failed (HTTP {status})."
        assert client.token is None and not client.closed
        if status == 429:
            failure.__aenter__.return_value.json.assert_awaited_once()
        else:
            failure.__aenter__.return_value.json.assert_not_awaited()
        failure.__aexit__.assert_awaited_once()
        client.clientsession.post.assert_called_once()


@pytest.mark.parametrize(
    ("values", "delay"),
    [(["0"], 0), (["46"], 46), (["PRIVATE"], None), (["3", "3"], None)],
)
async def test_login_delay_is_advisory_only(values, delay):
    async with Spond("test@example.invalid", "unused") as client:
        failure = response(429, {})
        for value in values:
            failure.__aenter__.return_value.headers.add("Retry-After", value)
        client.clientsession.post = MagicMock(return_value=failure)
        client.clientsession.get = MagicMock()
        client.max_read_retries = 3
        with pytest.raises(LoginHTTPError) as caught:
            await client.get_groups()
        assert caught.value.retry_after == delay
        assert "PRIVATE" not in str(caught.value)
        assert not client.closed
        client.clientsession.post.assert_called_once()
        client.clientsession.get.assert_not_called()


@pytest.mark.parametrize("factory", [Spond, SpondClub])
@pytest.mark.parametrize("status", [200, 302, 400, 401, 403])
async def test_rejected_or_malformed_automatic_login_closes(factory, status):
    async with factory("test@example.invalid", "unused") as client:
        failure = response(status, {"message": "PRIVATE"})
        client.clientsession.post = MagicMock(return_value=failure)
        with pytest.raises(AuthenticationError) as caught:
            if factory is SpondClub:
                await client.get_transactions("club")
            else:
                await client.get_groups()
        assert not isinstance(caught.value, LoginHTTPError)
        assert "PRIVATE" not in str(caught.value)
        assert client.closed and client.token is None
        client.clientsession.post.assert_called_once()


async def test_second_page_reauthentication_failure_keeps_previous_transactions():
    async with SpondClub("test@example.invalid", "unused") as client:
        client.token = "expired"
        client.reauthenticate_on_401 = True
        client.max_read_retries = 3
        previous = [{"id": "previous"}]
        client.transactions = previous
        client.clientsession.get = MagicMock(
            side_effect=[response(200, [{"id": "partial"}]), response(401, {})]
        )
        client.clientsession.post = MagicMock(return_value=response(503, {}))
        with pytest.raises(LoginHTTPError) as caught:
            await client.get_transactions("club")
        assert caught.value.status == 503
        assert client.transactions is previous
        assert not client.closed and client.token is None
        assert client.clientsession.get.call_count == 2
        client.clientsession.post.assert_called_once()


@pytest.mark.parametrize("factory", [Spond, SpondClub])
@pytest.mark.parametrize(
    "lockout",
    [{"errorKey": "outOfLoginAttempts"}, {"errorCode": 1002}, {"code": "1002"}],
)
async def test_explicit_lockout_stops_automatic_login(factory, lockout):
    async with factory("test@example.invalid", "unused") as client:
        failure = response(429, {**lockout, "message": "PRIVATE"})
        client.clientsession.post = MagicMock(return_value=failure)
        with pytest.raises(AuthenticationError, match="outOfLoginAttempts") as caught:
            if factory is SpondClub:
                await client.get_transactions("club")
            else:
                await client.get_groups()
        assert not isinstance(caught.value, LoginHTTPError)
        assert "PRIVATE" not in str(caught.value)
        assert client.closed and client.token is None
        client.clientsession.post.assert_called_once()


async def test_rate_limit_with_invalid_json_preserves_status():
    async with Spond("test@example.invalid", "unused") as client:
        failure = response(429, None)
        failure.__aenter__.return_value.json.side_effect = ValueError("PRIVATE")
        client.clientsession.post = MagicMock(return_value=failure)
        with pytest.raises(LoginHTTPError) as caught:
            await client.get_groups()
        assert caught.value.status == 429
        assert not client.closed
        assert "PRIVATE" not in str(caught.value)
        client.clientsession.post.assert_called_once()
