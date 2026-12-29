"""Check scoped reauthentication without contacting any API."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from spond import AuthenticationError, UnauthorizedError
from spond.club import SpondClub
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


def reply(status, body=None):
    request = MagicMock()
    response = request.__aenter__.return_value
    response.status = status
    response.headers = {}
    response.history = ()
    response.ok = status < 400
    response.json = AsyncMock(return_value=body)
    response.text = AsyncMock(return_value="unavailable")
    return request


def setup_client(client, *requests):
    client.token = "old"
    client.reauthenticate_on_401 = True
    client.clientsession.get = MagicMock(side_effect=requests)
    client.clientsession.post = MagicMock(
        return_value=reply(200, {"accessToken": {"token": "new"}})
    )


async def test_default_rejects_without_retry_or_cache_change():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "old"
        client.groups = [{"id": "previous"}]
        denied = reply(401, {"error": "PRIVATE"})
        client.clientsession.get = MagicMock(return_value=denied)
        client.login = AsyncMock()
        with pytest.raises(UnauthorizedError, match="401") as error:
            await client.get_groups()
        assert isinstance(error.value, AuthenticationError)
        assert isinstance(error.value, ValueError)
        assert "PRIVATE" not in str(error.value)
        denied.__aenter__.return_value.json.assert_not_awaited()
        client.login.assert_not_awaited()
        assert client.groups == [{"id": "previous"}]
        assert client.token is None


async def test_repeated_401_stops_after_one_retry():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(401), reply(401))
        with pytest.raises(UnauthorizedError):
            await client.get_profile()
        client.clientsession.post.assert_called_once()
        assert client.clientsession.get.call_count == 2
        assert client.token is None
        assert client.profile is None


@pytest.mark.parametrize("status", [403, 429, 500, 503])
async def test_non_401_does_not_reauthenticate(status):
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(status))
        with pytest.raises(ValueError, match=str(status)):
            await client.get_posts()
        client.clientsession.post.assert_not_called()
        assert client.token == "old"


async def test_redirected_401_does_not_reauthenticate():
    async with Spond("test@example.invalid", "unused") as client:
        denied = reply(401)
        denied.__aenter__.return_value.history = (object(),)
        setup_client(client, denied)
        with pytest.raises(UnauthorizedError):
            await client.get_events()
        client.clientsession.post.assert_not_called()
        assert client.token == "old"


async def test_rejected_login_does_not_retry():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(401))
        client.clientsession.post.return_value = reply(401, {"message": "PRIVATE"})
        with pytest.raises(AuthenticationError) as error:
            await client.get_groups()
        assert "PRIVATE" not in str(error.value)
        client.clientsession.post.assert_called_once()
        client.clientsession.get.assert_called_once()
        assert client.closed


async def test_late_401_does_not_discard_reissued_token():
    async with Spond("test@example.invalid", "unused") as client:
        late = reply(401)
        started = asyncio.Event()
        release = asyncio.Event()

        async def wait_for_login(*args):
            started.set()
            await release.wait()

        late.__aexit__.side_effect = wait_for_login
        setup_client(client, late, reply(401), reply(200, []), reply(200, []))
        # Even a server returning the same token represents a new login.
        client.clientsession.post.return_value = reply(
            200, {"accessToken": {"token": "old"}}
        )
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            slow = group.create_task(client.get_groups())
            await started.wait()
            assert await client.get_groups() == []
            release.set()
        assert slow.result() == []
        client.clientsession.post.assert_called_once()
        assert client.token == "old"


async def test_club_retries_only_current_page_and_keeps_club_header():
    async with SpondClub("test@example.invalid", "unused") as client:
        setup_client(
            client, reply(200, [{"id": 1}]), reply(401), reply(200, [{"id": 2}])
        )
        result = await client.get_transactions("club-a", skip=7, max_items=2)
        assert result == [{"id": 1}, {"id": 2}]
        calls = client.clientsession.get.call_args_list
        assert [c.kwargs["params"]["skip"] for c in calls] == [7, 8, 8]
        assert all(c.kwargs["headers"]["X-Spond-Clubid"] == "club-a" for c in calls)
        assert [c.kwargs["headers"]["Authorization"] for c in calls] == [
            "Bearer old",
            "Bearer old",
            "Bearer new",
        ]


async def test_club_limits_retry_across_pages():
    async with SpondClub("test@example.invalid", "unused") as client:
        setup_client(client, reply(401), reply(200, [{"id": 1}]), reply(401))
        client.transactions = [{"id": "previous"}]
        with pytest.raises(UnauthorizedError):
            await client.get_transactions("club-a")
        client.clientsession.post.assert_called_once()
        assert client.transactions == [{"id": "previous"}]


@pytest.mark.parametrize("status", [401, 307, 308])
async def test_event_write_is_never_replayed(status):
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(200, {"id": "e"}))
        client.clientsession.post.return_value = reply(status)
        with pytest.raises(ValueError):
            await client.update_event("e", {"heading": "synthetic"})
        client.clientsession.get.assert_called_once()
        client.clientsession.post.assert_called_once()
        assert client.clientsession.post.call_args.kwargs["allow_redirects"] is False


async def test_chat_401_does_not_replay_or_clear_bearer():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client)
        client._auth = "chat-token"
        client._chat_url = "https://chat.invalid"
        client.clientsession.post.return_value = reply(401)
        with pytest.raises(UnauthorizedError):
            await client.send_message("test", chat_id="thread")
        client.clientsession.post.assert_called_once()
        assert client.token == "old"
