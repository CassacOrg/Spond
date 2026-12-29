"""Regression tests for event updates and transaction pagination."""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from spond import InvalidResponseError
from spond.club import SpondClub
from spond.spond import Spond


def response(data, status=200):
    context = MagicMock()
    reply = context.__aenter__.return_value
    reply.status = status
    reply.headers = {}
    reply.history = ()
    reply.ok = status < 400
    reply.json = AsyncMock(return_value=data)
    return context


@pytest_asyncio.fixture
async def client():
    instance = Spond("test@example.invalid", "unused")
    instance.token = "test-token"
    try:
        yield instance
    finally:
        await instance.clientsession.close()


@pytest_asyncio.fixture
async def club():
    instance = SpondClub("test@example.invalid", "unused")
    instance.token = "test-token"
    try:
        yield instance
    finally:
        await instance.clientsession.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "old", "new"),
    [
        ("commentsDisabled", True, False),
        ("autoAccept", True, False),
        ("maxAccepted", 25, 0),
        ("description", "Training", ""),
        ("attachments", [{"id": "attachment-1"}], []),
        ("description", "Training", None),
    ],
)
async def test_event_update_preserves_explicit_values(
    client, monkeypatch, key, old, new
):
    get = MagicMock(return_value=response({"id": "event-1", key: old}))
    post = MagicMock(return_value=response({"id": "event-1"}))
    monkeypatch.setattr(client.clientsession, "get", get)
    monkeypatch.setattr(client.clientsession, "post", post)

    result = await client.update_event("event-1", {key: new})

    assert result == {"id": "event-1"}
    assert get.call_args.kwargs["params"] == {"includeComments": "true"}
    assert post.call_args.args[0] == f"{client.api_url}sponds/event-1"
    payload = post.call_args.kwargs["json"]
    assert payload["id"] == "event-1"
    assert payload[key] == (old if new is None else new)


@pytest.mark.asyncio
async def test_event_update_does_not_mutate_source_data(client, monkeypatch):
    original = {"id": "event-1", "heading": "Training", "owners": [{"id": "owner-1"}]}
    updates = {"attachments": [{"id": "attachment-1"}], "unknown": "ignored"}
    template = deepcopy(client._EVENT_TEMPLATE)
    get = MagicMock(return_value=response(original))
    post = MagicMock(return_value=response({"id": "event-1"}))
    monkeypatch.setattr(client.clientsession, "get", get)
    monkeypatch.setattr(client.clientsession, "post", post)

    await client.update_event("event-1", updates)
    payload = post.call_args.kwargs["json"]
    assert payload["heading"] == "Training"
    assert "unknown" not in payload

    payload["owners"][0]["id"] = "changed"
    payload["attachments"].clear()
    payload["location"]["address"] = "changed"
    assert original["owners"] == [{"id": "owner-1"}]
    assert updates["attachments"] == [{"id": "attachment-1"}]
    assert template == client._EVENT_TEMPLATE

    await client.update_event("event-1", {})
    assert post.call_args.kwargs["json"]["location"] == template["location"]


@pytest.mark.asyncio
async def test_transactions_preserve_page_boundary_and_skip(club, monkeypatch):
    rows = [{"id": f"tx-{i}"} for i in range(50)]
    get = MagicMock(side_effect=[response(rows[:25]), response(rows[25:])])
    monkeypatch.setattr(club.clientsession, "get", get)

    assert await club.get_transactions("club-a", skip=10, max_items=26) == rows
    assert [call.kwargs["params"] for call in get.call_args_list] == [
        {"skip": 10},
        {"skip": 35},
    ]
    for call in get.call_args_list:
        assert call.kwargs["headers"]["X-Spond-Clubid"] == "club-a"


@pytest.mark.asyncio
async def test_transactions_stop_at_empty_page(club, monkeypatch):
    rows = [{"id": f"tx-{i}"} for i in range(60)]
    get = MagicMock(
        side_effect=[
            response(rows[:25]),
            response(rows[25:50]),
            response(rows[50:]),
            response([]),
        ]
    )
    monkeypatch.setattr(club.clientsession, "get", get)

    assert await club.get_transactions("club-a") == rows
    assert [call.kwargs["params"] for call in get.call_args_list] == [
        None,
        {"skip": 25},
        {"skip": 50},
        {"skip": 60},
    ]


@pytest.mark.asyncio
async def test_transactions_are_isolated_per_call(club, monkeypatch):
    first = [{"id": "a-1"}]
    second = [{"id": "b-1"}]
    get = MagicMock(side_effect=[response(first), response(second), response(first)])
    monkeypatch.setattr(club.clientsession, "get", get)

    a = await club.get_transactions("club-a", max_items=1)
    b = await club.get_transactions("club-b", max_items=1)
    again = await club.get_transactions("club-a", max_items=1)

    assert a == again == first
    assert b == second
    assert a is not again
    assert club.transactions == first


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
async def test_transaction_failure_does_not_publish_partial_data(
    club, monkeypatch, status
):
    previous = [{"id": "previous"}]
    club.transactions = previous
    failure = response({"error": "failed"}, status)
    get = MagicMock(side_effect=[response([{"id": "partial"}]), failure])
    monkeypatch.setattr(club.clientsession, "get", get)

    with pytest.raises(ValueError, match=str(status)):
        await club.get_transactions("club-a")

    assert club.transactions is previous
    failure.__aenter__.return_value.json.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, {"error": "unexpected"}, ["not an object"]])
async def test_transactions_reject_invalid_page(club, monkeypatch, data):
    monkeypatch.setattr(
        club.clientsession, "get", MagicMock(return_value=response(data))
    )

    with pytest.raises(ValueError, match="list of transactions"):
        await club.get_transactions("club-a")

    assert club.transactions is None


@pytest.mark.asyncio
async def test_empty_transactions_replace_previous_result(club, monkeypatch):
    club.transactions = [{"id": "previous"}]
    monkeypatch.setattr(club.clientsession, "get", MagicMock(return_value=response([])))

    assert await club.get_transactions("club-b") == []
    assert club.transactions == []


@pytest.mark.asyncio
async def test_concurrent_transaction_calls(club, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed_page():
        entered.set()
        await release.wait()
        return [{"id": "a-1"}]

    a_page = response(None)
    a_page.__aenter__.return_value.json = AsyncMock(side_effect=delayed_page)
    get = MagicMock(side_effect=[a_page, response([{"id": "b-1"}])])
    monkeypatch.setattr(club.clientsession, "get", get)

    a = asyncio.create_task(club.get_transactions("club-a", max_items=1))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        b = await club.get_transactions("club-b", max_items=1)
    finally:
        release.set()
        result = await a

    assert result == [{"id": "a-1"}]
    assert b == [{"id": "b-1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_row",
    [
        {},
        {"id": None},
        {"id": ""},
        {"id": "  "},
        {"id": True},
        {"id": False},
        {"id": 1.5},
        {"id": []},
        {"id": {}},
    ],
)
async def test_invalid_transaction_id_stops_pagination(club, monkeypatch, bad_row):
    previous = [{"id": "previous"}]
    club.transactions = previous
    get = MagicMock(side_effect=[response([{"id": 0}]), response([bad_row])])
    monkeypatch.setattr(club.clientsession, "get", get)
    with pytest.raises(InvalidResponseError, match="Invalid transaction identifier"):
        await club.get_transactions("club-a")
    assert club.transactions is previous
    assert get.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("uid", ["PRIVATE-id", 0, 42])
async def test_duplicate_in_first_page_is_not_retried(club, monkeypatch, uid):
    club.max_read_retries = 3
    rows = [{"id": uid, "name": "PRIVATE-name"}, {"id": uid}]
    get = MagicMock(side_effect=[response(rows)])
    monkeypatch.setattr(club.clientsession, "get", get)
    with pytest.raises(InvalidResponseError, match="Duplicate") as error:
        await club.get_transactions("PRIVATE-club", max_items=1)
    assert "PRIVATE" not in str(error.value)
    assert club.transactions is None
    get.assert_called_once()


@pytest.mark.asyncio
async def test_overlap_at_end_of_last_page_rejects_whole_result(club, monkeypatch):
    previous = [{"id": "previous"}]
    club.transactions = previous
    rows = [{"id": f"tx-{i}"} for i in range(50)]
    rows[-1] = {**rows[0], "paymentName": "changed"}
    get = MagicMock(side_effect=[response(rows[:25]), response(rows[25:])])
    monkeypatch.setattr(club.clientsession, "get", get)
    with pytest.raises(InvalidResponseError, match="Duplicate"):
        await club.get_transactions("club-a", skip=7, max_items=26)
    assert [item.kwargs["params"]["skip"] for item in get.call_args_list] == [7, 32]
    assert club.transactions is previous
    assert previous == [{"id": "previous"}]


@pytest.mark.asyncio
async def test_nonadjacent_duplicate_and_fresh_call(club, monkeypatch):
    first = [{"id": 1}]
    second = [{"id": 2}]
    get = MagicMock(
        side_effect=[
            response(first),
            response(second),
            response(first),
            response(first),
        ]
    )
    monkeypatch.setattr(club.clientsession, "get", get)
    with pytest.raises(InvalidResponseError, match="Duplicate"):
        await club.get_transactions("club-a")
    assert await club.get_transactions("club-a", max_items=1) == first
    assert get.call_count == 4


@pytest.mark.asyncio
async def test_distinct_transaction_ids_keep_order_and_values(club, monkeypatch):
    rows = [{"id": uid, "paymentName": "same"} for uid in (1, "1", "01", "A", "a")]
    original = deepcopy(rows)
    get = MagicMock(side_effect=[response(rows), response(rows)])
    monkeypatch.setattr(club.clientsession, "get", get)
    for club_id in ("club-a", "club-b"):
        assert await club.get_transactions(club_id, max_items=1) == original
    assert rows == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("argument", "value"),
    [
        ("max_items", 0),
        ("max_items", -1),
        ("max_items", False),
        ("max_items", True),
        ("max_items", 1.5),
        ("max_items", float("nan")),
        ("max_items", float("inf")),
        ("max_items", None),
        ("max_items", "PRIVATE"),
        ("skip", -1),
        ("skip", False),
        ("skip", True),
        ("skip", 1.0),
        ("skip", "PRIVATE"),
    ],
)
async def test_invalid_pagination_before_login(club, monkeypatch, argument, value):
    previous = [{"id": "prior"}]
    club.transactions = previous
    club.token = None
    login = AsyncMock(side_effect=AssertionError("Unexpected login"))
    get = MagicMock(side_effect=AssertionError("Unexpected request"))
    monkeypatch.setattr(club, "login", login)
    monkeypatch.setattr(club.clientsession, "get", get)

    with pytest.raises(ValueError, match=argument) as error:
        await club.get_transactions("PRIVATE-club", **{argument: value})

    assert "PRIVATE" not in str(error.value)
    assert club.transactions is previous
    assert not club.closed
    login.assert_not_called()
    get.assert_not_called()


@pytest.mark.asyncio
async def test_zero_offset_and_minimum_threshold(club, monkeypatch):
    rows = [{"id": i} for i in range(25)]
    get = MagicMock(return_value=response(rows))
    monkeypatch.setattr(club.clientsession, "get", get)

    result = await club.get_transactions("club-a", skip=0, max_items=1)

    assert result == rows
    assert club.transactions is result
    get.assert_called_once()
    assert get.call_args.kwargs["params"] == {"skip": 0}
