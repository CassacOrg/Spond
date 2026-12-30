"""Offline checks for event identity before and after an update."""

from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock

import pytest

from spond import InvalidResponseError
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


def reply(body):
    context = MagicMock()
    response = context.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value=body)
    return context


@pytest.mark.parametrize("supplied", ["PRIVATE-other", "", False, 0, [], {}])
async def test_conflict_prevents_login_read_and_write(supplied):
    async with Spond("user", "unused") as client:
        client._ensure_login = AsyncMock()
        client._bearer_request = AsyncMock()
        with pytest.raises(ValueError, match="must match") as error:
            await client.update_event("PRIVATE-target", {"id": supplied})
        assert "PRIVATE" not in str(error.value)
        client._ensure_login.assert_not_awaited()
        client._bearer_request.assert_not_awaited()


@pytest.mark.parametrize("target", [None, "", "  ", 1])
async def test_invalid_target_prevents_lookup(target):
    async with Spond("user", "unused") as client:
        client._fetch_event_by_uid = AsyncMock()
        with pytest.raises(KeyError):
            await client.update_event(target, {"heading": "Example"})
        client._fetch_event_by_uid.assert_not_awaited()


@pytest.mark.parametrize("identity", [{}, {"id": None}, {"id": "event"}])
async def test_target_is_fixed_and_explicit_values_survive(identity):
    async with Spond("user", "unused") as client:
        client.token = "synthetic"
        before = {"id": "event", "heading": "Old", "maxAccepted": 3}
        after = {"id": "event", "updated": "synthetic"}
        client.clientsession.get = MagicMock(return_value=reply(before))
        client.clientsession.post = MagicMock(return_value=reply(after))
        changes = {
            **identity,
            "heading": None,
            "maxAccepted": 0,
            "description": "",
            "commentsDisabled": False,
            "attachments": [],
            "unknown": "ignored",
        }
        original = deepcopy(changes)
        result = await client.update_event("event", changes)
        assert result == after
        client.clientsession.post.assert_called_once()
        sent = client.clientsession.post.call_args
        assert sent.args[0] == f"{client.api_url}sponds/event"
        data = sent.kwargs["json"]
        assert data["id"] == "event"
        assert data["heading"] == "Old"
        assert data["maxAccepted"] == 0
        assert data["commentsDisabled"] is False
        assert data["description"] == ""
        assert data["attachments"] == []
        assert "unknown" not in data
        assert changes == original
        assert before["maxAccepted"] == 3


@pytest.mark.parametrize(
    "response",
    [{}, {"id": None}, {"id": ""}, {"id": "PRIVATE-other"}, {"id": 1}],
)
async def test_unconfirmed_update_is_not_repeated(response):
    async with Spond("user", "unused") as client:
        client.token = "synthetic"
        client.max_read_retries = 3
        client.reauthenticate_on_401 = True
        client.events = [{"id": "previous"}]
        client.clientsession.get = MagicMock(return_value=reply({"id": "PRIVATE-id"}))
        client.clientsession.post = MagicMock(return_value=reply(response))
        with pytest.raises(InvalidResponseError, match="unconfirmed") as error:
            await client.update_event("PRIVATE-id", {"heading": "PRIVATE-text"})
        assert "PRIVATE" not in str(error.value)
        client.clientsession.get.assert_called_once()
        client.clientsession.post.assert_called_once()
        assert client.events == [{"id": "previous"}]


async def test_nested_changes_are_copied_before_lazy_login():
    async with Spond("user", "unused") as client:
        changes = {"id": "event", "attachments": [{"id": "first"}]}

        async def login():
            changes["id"] = "other"
            changes["attachments"][0]["id"] = "second"
            client.token = "synthetic"

        client.login = AsyncMock(side_effect=login)
        client.clientsession.get = MagicMock(return_value=reply({"id": "event"}))
        client.clientsession.post = MagicMock(return_value=reply({"id": "event"}))
        await client.update_event("event", changes)
        client.login.assert_awaited_once()
        client.clientsession.post.assert_called_once()
        sent = client.clientsession.post.call_args.kwargs["json"]
        assert sent["id"] == "event"
        assert sent["attachments"] == [{"id": "first"}]
