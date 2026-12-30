"""Control scheduling at the GET and POST boundaries of an event update."""

import asyncio
import gc
from contextlib import asynccontextmanager
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from spond import InvalidResponseError
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def paused_update(stage, *, wrong_id=False):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    event = {"id": "event", "heading": "Old"}

    async def request(method, url, **kwargs):
        calls.append(method)
        if method == stage and not entered.is_set():
            entered.set()
            await release.wait()
            if wrong_id:
                return {"id": "other"}
        if method == "post":
            event.update(kwargs["json"])
        return deepcopy(event)

    async with asyncio.timeout(5), Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        client._bearer_request = request
        first = asyncio.create_task(client.update_event("event", {"heading": "First"}))
        try:
            await entered.wait()
            yield client, first, release, calls
        finally:
            release.set()
            await asyncio.gather(first, return_exceptions=True)


async def queue_update(client, changes):
    started = asyncio.Event()

    async def run():
        started.set()
        return await client.update_event("event", changes)

    task = asyncio.create_task(run())
    await started.wait()
    return task


@pytest.mark.parametrize("stage", ["get", "post"])
async def test_waiters_take_snapshots_and_reread_in_order(stage):
    async with paused_update(stage) as (client, first, release, calls):
        changes = {"attachments": [{"id": "before"}], "maxAccepted": 0}
        second = await queue_update(client, changes)
        changes["attachments"][0]["id"] = "after"
        third = await queue_update(client, {"heading": "Third"})
        assert calls == (["get"] if stage == "get" else ["get", "post"])
        release.set()
        one, two, three = await asyncio.gather(first, second, third)
        assert one["heading"] == two["heading"] == "First"
        assert three["heading"] == "Third"
        assert three["attachments"] == [{"id": "before"}]
        assert three["maxAccepted"] == 0
        assert calls == ["get", "post"] * 3


async def test_cancelled_waiter_never_reads_or_writes():
    async with paused_update("post") as (client, first, release, calls):
        second = await queue_update(client, {"heading": "Cancelled"})
        third = await queue_update(client, {"description": "Last"})
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert calls == ["get", "post"]
        release.set()
        await first
        result = await third
        assert result["heading"] == "First"
        assert result["description"] == "Last"
        assert calls == ["get", "post"] * 2


@pytest.mark.parametrize("stage", ["get", "post"])
async def test_cancelled_owner_releases_waiter_without_retry(stage):
    async with paused_update(stage) as (client, first, _, calls):
        second = await queue_update(client, {"heading": "Next"})
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await second)["heading"] == "Next"
        assert calls == (["get"] if stage == "get" else ["get", "post"]) + [
            "get",
            "post",
        ]


@pytest.mark.parametrize("stage", ["get", "post"])
async def test_identity_error_releases_waiter_without_retry(stage):
    async with paused_update(stage, wrong_id=True) as (client, first, release, calls):
        second = await queue_update(client, {"heading": "Next"})
        release.set()
        with pytest.raises(InvalidResponseError):
            await first
        assert (await second)["heading"] == "Next"
        assert calls == (["get"] if stage == "get" else ["get", "post"]) + [
            "get",
            "post",
        ]


async def test_another_client_does_not_wait_for_the_same_id():
    async with (
        paused_update("post") as (_, first, release, _calls),
        Spond("other@example.invalid", "unused") as other,
    ):
        other.token = "other"
        other._bearer_request = AsyncMock(return_value={"id": "event"})
        await other.update_event("event", {"heading": "Independent"})
        assert other._bearer_request.await_count == 2
        assert not first.done()
        release.set()
        await first


async def test_finished_updates_do_not_retain_all_event_ids():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        for number in range(20):
            uid = f"event-{number}"
            client._bearer_request = AsyncMock(return_value={"id": uid})
            await client.update_event(uid, {"heading": "New"})
        gc.collect()
        assert not client._event_update_locks
