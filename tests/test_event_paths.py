"""Event and member IDs stay data on all four event routes."""

from unittest.mock import AsyncMock, call

import pytest

from spond.spond import Spond

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "operation", ["lookup", "update", "export", "response", "member"]
)
@pytest.mark.parametrize("bad", ["", "   ", None, 7, ".", ".."])
async def test_reject_before_login(operation, bad):
    async with Spond("test@example.invalid", "unused") as client:
        client._ensure_login = AsyncMock()
        client._bearer_request = AsyncMock()
        methods = {
            "lookup": (client.get_event, (bad,)),
            "update": (client.update_event, (bad, {})),
            "export": (client.get_event_attendance_xlsx, (bad,)),
            "response": (client.change_response, (bad, "member", {})),
            "member": (client.change_response, ("event", bad, {})),
        }
        method, args = methods[operation]
        error = ValueError
        if operation in ("lookup", "update") and bad not in (".", ".."):
            error = KeyError
        with pytest.raises(error):
            await method(*args)
        client._ensure_login.assert_not_awaited()
        client._bearer_request.assert_not_awaited()


@pytest.mark.parametrize(
    ("uid", "segment"),
    [
        ("event-1_~.a", "event-1_~.a"),
        ("a/b", "a%2Fb"),
        ("a?b=c#d", "a%3Fb%3Dc%23d"),
        ("økt 1", "%C3%B8kt%201"),
        ("%2F", "%252F"),
    ],
)
async def test_update_encodes_only_the_path(uid, segment):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        client._bearer_request = AsyncMock(return_value={"id": uid})
        result = await client.update_event(uid, {"heading": "New"})
        url = f"{client.api_url}sponds/{segment}"
        read, write = client._bearer_request.await_args_list
        assert read == call("get", url, params={"includeComments": "true"})
        assert write.args == ("post", url)
        assert write.kwargs["json"]["id"] == result["id"] == uid


async def test_response_encodes_each_id_separately():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        client._bearer_request = AsyncMock(return_value={})
        body = {"accepted": "true"}
        await client.change_response("a/b", "c#d?e%", body)
        client._bearer_request.assert_awaited_once_with(
            "put", f"{client.api_url}sponds/a%2Fb/responses/c%23d%3Fe%25", json=body
        )


async def test_export_encodes_event_id_before_suffix():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        client._bearer_request = AsyncMock(return_value=b"data")
        assert await client.get_event_attendance_xlsx("a/b#") == b"data"
        assert client._bearer_request.await_args.args == (
            "get",
            f"{client.api_url}sponds/a%2Fb%23/export",
        )
