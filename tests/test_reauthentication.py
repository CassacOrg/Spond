"""Check scoped reauthentication without contacting any API."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from spond import AuthenticationError, SpondHTTPError, UnauthorizedError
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
    body = (
        {"loginToken": "new"}
        if isinstance(client, SpondClub)
        else {"accessToken": {"token": "new"}}
    )
    client.clientsession.post = MagicMock(return_value=reply(200, body))


@pytest.mark.parametrize("client_type", [Spond, SpondClub])
@pytest.mark.parametrize(
    "value", ["false", "0", "true", "", 0, 1, 1.0, None, [], {"PRIVATE": 1}]
)
async def test_reauthentication_requires_bool(client_type, value):
    async with client_type("test@example.invalid", "unused") as client:
        assert client.reauthenticate_on_401 is False
        client.token = "old"
        client.login = AsyncMock()
        for enabled in (False, True):
            client.reauthenticate_on_401 = enabled
            with pytest.raises(ValueError) as error:
                client.reauthenticate_on_401 = value
            assert str(error.value) == "reauthenticate_on_401 must be True or False."
            assert client.reauthenticate_on_401 is enabled
            assert client.token == "old"
        client.login.assert_not_called()


@pytest.mark.parametrize("client_type", [Spond, SpondClub])
async def test_disabled_reauthentication_stays_off_after_invalid_setting(client_type):
    async with client_type("test@example.invalid", "unused") as client:
        setup_client(client, reply(401))
        client.reauthenticate_on_401 = False
        with pytest.raises(ValueError):
            client.reauthenticate_on_401 = "false"
        with pytest.raises(UnauthorizedError):
            if client_type is SpondClub:
                await client.get_transactions("club-a")
            else:
                await client.get_profile()
        client.clientsession.get.assert_called_once()
        client.clientsession.post.assert_not_called()
        assert client.token is None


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
        client.clientsession.post.assert_called_once_with(
            "https://api.spond.com/club/v1/login",
            json={"email": "test@example.invalid", "password": "unused"},
            allow_redirects=False,
        )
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
        assert client._auth is client._chat_url is None


def chat_login():
    return reply(200, {"url": "https://chat.invalid", "auth": "chat-token"})


def hold_response(context):
    started = asyncio.Event()
    release = asyncio.Event()
    response = context.__aenter__.return_value

    async def wait():
        started.set()
        await release.wait()
        return response

    context.__aenter__.side_effect = wait
    return started, release


async def test_concurrent_chat_read_and_send_share_login():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(200, []))
        post = client.clientsession.post
        post.side_effect = [chat_login(), reply(200, {"id": "sent"})]
        result = await asyncio.gather(
            client.get_messages(), client.send_message("hello", chat_id="thread")
        )
        assert result == [[], {"id": "sent"}]
        assert [item.args[0] for item in post.call_args_list] == [
            f"{client.api_url}chat",
            "https://chat.invalid/messages",
        ]
        assert post.call_args.kwargs["headers"] == {"auth": "chat-token"}


async def test_failed_chat_login_is_shared_and_next_call_can_recover():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(200, []))
        post = client.clientsession.post
        post.side_effect = [reply(503), chat_login()]
        failures = await asyncio.gather(
            client.get_messages(),
            client.send_message("hello", chat_id="thread"),
            return_exceptions=True,
        )
        assert all(isinstance(error, SpondHTTPError) for error in failures)
        post.assert_called_once()
        client.clientsession.get.assert_not_called()
        assert client.token == "old"
        assert await client.get_messages() == []
        assert post.call_count == 2


async def test_cancel_one_chat_waiter_leaves_other_read_running():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(200, []))
        login = chat_login()
        started, release = hold_response(login)
        client.clientsession.post.return_value = login
        sender = asyncio.create_task(client.send_message("hello", chat_id="thread"))
        reader = asyncio.create_task(client.get_messages())
        await asyncio.wait_for(started.wait(), 2)
        sender.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sender
        release.set()
        assert await asyncio.wait_for(reader, 2) == []
        client.clientsession.post.assert_called_once()


@pytest.mark.parametrize("close", [False, True])
async def test_cancel_last_chat_waiter_or_close_cleans_up(close):
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client)
        login = chat_login()
        started, _ = hold_response(login)
        client.clientsession.post.return_value = login
        reader = asyncio.create_task(client.get_messages())
        await asyncio.wait_for(started.wait(), 2)
        if close:
            await client.close()
        else:
            reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(reader, 2)
        assert client._chat_login.task is None
        assert client._auth is client._chat_url is None
        assert client.closed is close
        client.clientsession.get.assert_not_called()


async def test_late_chat_rejection_cannot_clear_reissued_token():
    async with Spond("test@example.invalid", "unused") as client:
        late = reply(401)
        started, release = hold_response(late)
        setup_client(client, late, reply(401), reply(200, []), reply(200, []))
        client.clientsession.post.return_value = chat_login()
        client.messages = [{"id": "previous"}]
        pending = asyncio.create_task(client.get_messages())
        await asyncio.wait_for(started.wait(), 2)
        try:
            with pytest.raises(UnauthorizedError):
                await client.get_messages()
            assert client.messages == [{"id": "previous"}]
            assert await client.get_messages() == []
        finally:
            release.set()
        with pytest.raises(UnauthorizedError):
            await pending
        assert await client.get_messages() == []
        assert client.clientsession.post.call_count == 2
        assert client.clientsession.get.call_count == 4
        assert client.token == "old"


async def test_chat_forbidden_does_not_discard_session():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, reply(403), reply(200, []))
        client.clientsession.post.return_value = chat_login()
        with pytest.raises(SpondHTTPError, match="403"):
            await client.get_messages()
        assert await client.get_messages() == []
        client.clientsession.post.assert_called_once()


@pytest.mark.parametrize(
    ("factory", "path", "expected"),
    [(Spond, "core/v1/auth2/login", "core"), (SpondClub, "club/v1/login", "club")],
)
async def test_login_uses_only_the_selected_api(factory, path, expected):
    async with factory("test@example.invalid", "unused") as client:
        body = {"accessToken": {"token": "core"}, "loginToken": "club"}
        client.clientsession.post = MagicMock(return_value=reply(200, body))
        await client.login()
        client.clientsession.post.assert_called_once_with(
            f"https://api.spond.com/{path}",
            json={"email": "test@example.invalid", "password": "unused"},
            allow_redirects=False,
        )
        assert client.token == expected


@pytest.mark.parametrize(
    ("factory", "body"),
    [
        (Spond, {"loginToken": "PRIVATE"}),
        (Spond, {"accessToken": "PRIVATE", "loginToken": "PRIVATE"}),
        (SpondClub, {"accessToken": {"token": "PRIVATE"}}),
    ],
)
async def test_wrong_token_shape_is_rejected(factory, body):
    async with factory("test@example.invalid", "unused") as client:
        client.token = "old"
        client.clientsession.post = MagicMock(return_value=reply(200, body))
        with pytest.raises(AuthenticationError) as exc:
            await client.login()
        assert client.token is None
        assert "PRIVATE" not in str(exc.value)
        client.clientsession.post.assert_called_once()


@pytest.mark.parametrize(
    ("status", "token"),
    [
        (200, None),
        (200, 123),
        (200, {}),
        (200, ""),
        (200, " "),
        (200, "a b"),
        (200, "PRIVATE\r\n"),
        (200, "ø"),
        (302, "PRIVATE"),
        (401, "PRIVATE"),
        (404, "PRIVATE"),
        (503, "PRIVATE"),
    ],
)
async def test_bad_club_login_clears_token_without_fallback(status, token):
    async with SpondClub("test@example.invalid", "unused") as client:
        client.token = "previous"
        client.max_read_retries = 2
        body = {
            "loginToken": token,
            "accessToken": {"token": "PRIVATE"},
            "errorKey": "PRIVATE",
        }
        client.clientsession.post = MagicMock(return_value=reply(status, body))
        with pytest.raises(AuthenticationError) as exc:
            await client.login()
        assert "PRIVATE" not in str(exc.value)
        assert client.token is None
        client.clientsession.post.assert_called_once_with(
            "https://api.spond.com/club/v1/login",
            json={"email": "test@example.invalid", "password": "unused"},
            allow_redirects=False,
        )


async def test_cancelled_club_reader_does_not_cancel_shared_login():
    async with SpondClub("test@example.invalid", "unused") as client:
        started = asyncio.Event()
        release = asyncio.Event()

        async def login_body():
            started.set()
            await release.wait()
            return {"loginToken": "club"}

        login = reply(200)
        login.__aenter__.return_value.json.side_effect = login_body
        client.clientsession.post = MagicMock(return_value=login)
        client.clientsession.get = MagicMock(return_value=reply(200, []))
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            first = group.create_task(client.get_transactions("club-a"))
            second = group.create_task(client.get_transactions("club-b"))
            await started.wait()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            release.set()
        assert second.result() == []
        assert client.token == "club"
        client.clientsession.post.assert_called_once()
        client.clientsession.get.assert_called_once()
