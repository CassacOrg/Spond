"""Offline checks for group-scoped chat recipients."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from spond import InvalidResponseError
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


def person(uid):
    return {
        "id": f"member-{uid}",
        "email": "shared@example.invalid",
        "firstName": "Example",
        "lastName": "Person",
        "profile": {"id": f"profile-{uid}"},
    }


def setup_client(client, members):
    client.token = "synthetic"
    client.groups = [
        {"id": "other", "members": [person("other")]},
        {"id": "chosen", "members": members},
    ]
    client._login_chat = AsyncMock()
    client._post_message = AsyncMock(return_value={"id": "sent"})


@pytest.mark.parametrize(
    "identifier",
    ["member-one", "profile-one", "shared@example.invalid", "Example Person"],
)
@pytest.mark.parametrize("guardian", [False, True])
async def test_new_chat_uses_only_requested_group(identifier, guardian):
    async with Spond("test@example.invalid", "unused") as client:
        target = person("one")
        members = [{"guardians": [target]}] if guardian else [target]
        setup_client(client, members)
        original = deepcopy(client.groups)
        result = await client.send_message("hello", identifier, "chosen")
        assert result == {"id": "sent"}
        client._post_message.assert_awaited_once_with(
            {
                "groupId": "chosen",
                "recipient": "profile-one",
                "text": "hello",
                "type": "TEXT",
            }
        )
        assert client.groups == original


async def test_repeated_guardian_links_resolve_one_profile():
    async with Spond("test@example.invalid", "unused") as client:
        guardian = person("one")
        other_link = {**guardian, "id": "second-link"}
        setup_client(client, [{"guardians": [guardian]}, {"guardians": [other_link]}])
        await client.send_message("hello", "Example Person", "chosen")
        client._post_message.assert_awaited_once()
        assert client._post_message.await_args.args[0]["recipient"] == "profile-one"


@pytest.mark.parametrize(
    ("identifier", "group", "error"),
    [
        ("Example Person", "chosen", ValueError),
        ("shared@example.invalid", "chosen", ValueError),
        ("member-other", "chosen", KeyError),
        ("profile-other", "chosen", KeyError),
        ("Example Person", "missing", KeyError),
        ("", "chosen", ValueError),
        ("  ", "chosen", ValueError),
        ("member-one", " ", ValueError),
    ],
)
async def test_unresolved_recipient_stops_before_chat(identifier, group, error):
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, [person("one"), {"guardians": [person("two")]}])
        with pytest.raises(error) as caught:
            await client.send_message("PRIVATE", identifier, group)
        assert "PRIVATE" not in str(caught.value)
        assert identifier.strip() == "" or identifier not in str(caught.value)
        client._login_chat.assert_not_awaited()
        client._post_message.assert_not_awaited()


@pytest.mark.parametrize(
    "members",
    [
        None,
        [{}, None],
        [{"guardians": {}}],
        [{"guardians": [None]}],
        [{"id": "target"}],
        [{"id": "target", "profile": None}],
        [{"id": "target", "profile": {"id": " "}}],
        [{"id": "target", "profile": {"id": 42}}],
        [{"id": "target", "profile": {"id": "ok"}}, {"id": "target"}],
    ],
)
async def test_bad_membership_data_cannot_trigger_send(members):
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, members)
        with pytest.raises(InvalidResponseError):
            await client.send_message("hello", "target", "chosen")
        client._login_chat.assert_not_awaited()
        client._post_message.assert_not_awaited()


async def test_duplicate_group_identifier_is_rejected():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, [person("one")])
        client.groups.append({"id": "chosen", "members": [person("two")]})
        with pytest.raises(InvalidResponseError):
            await client.send_message("hello", "member-one", "chosen")
        client._post_message.assert_not_awaited()


async def test_get_person_still_returns_first_global_match():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, [person("one")])
        assert await client.get_person("Example Person") == person("other")


async def test_existing_chat_skips_recipient_lookup():
    async with Spond("test@example.invalid", "unused") as client:
        setup_client(client, [])
        client.groups = None
        client.get_groups = AsyncMock()
        await client.send_message("hello", "unknown", "missing", chat_id="thread")
        client.get_groups.assert_not_awaited()
        client._post_message.assert_awaited_once_with(
            {"chatId": "thread", "text": "hello", "type": "TEXT"}
        )
