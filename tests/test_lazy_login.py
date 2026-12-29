"""Concurrency guarantees for automatic login on one client."""

import asyncio
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from spond import AuthenticationError
from spond.base import _SpondBase


class Client(_SpondBase):
    def __init__(self):
        super().__init__("test@example.invalid", "unused", "https://api.invalid/")
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stopped = asyncio.Event()
        self.attempts = 0
        self.calls = []
        self.failure = None

    async def login(self):
        self.attempts += 1
        self.started.set()
        try:
            await self.release.wait()
            if self.failure:
                raise self.failure
            self.token = "synthetic"
        finally:
            self.stopped.set()

    @_SpondBase.require_authentication
    async def read(self, value):
        self.calls.append(value)
        return self.token, value


@pytest_asyncio.fixture
async def client():
    instance = Client()
    try:
        yield instance
    finally:
        await instance.clientsession.close()


@pytest.mark.asyncio
async def test_share_login_and_preserve_each_call(client):
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        calls = [group.create_task(client.read(i)) for i in range(8)]
        await client.started.wait()
        assert client.calls == []
        client.release.set()

    assert [call.result() for call in calls] == [("synthetic", i) for i in range(8)]
    assert sorted(client.calls) == list(range(8))
    assert await client.read(8) == ("synthetic", 8)
    assert client.attempts == 1


@pytest.mark.asyncio
async def test_existing_token_skips_login(client):
    client.token = "existing"
    client.release.set()
    assert await client.read(1) == ("existing", 1)
    assert client.attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [AuthenticationError, TimeoutError])
async def test_share_failure_and_close_only_on_rejection(client, failure, monkeypatch):
    close = AsyncMock(wraps=client.clientsession.close)
    monkeypatch.setattr(client.clientsession, "close", close)
    client.failure = failure()
    async with asyncio.timeout(5):
        calls = asyncio.gather(
            *(client.read(i) for i in range(8)), return_exceptions=True
        )
        await client.started.wait()
        client.release.set()
        results = await calls

    assert all(isinstance(result, failure) for result in results)
    assert client.attempts == 1
    assert client.token is None
    assert client.calls == []
    if failure is AuthenticationError:
        close.assert_awaited_once()
        assert client.clientsession.closed
    else:
        close.assert_not_awaited()
        client.failure = None
        assert await client.read(9) == ("synthetic", 9)
        assert client.attempts == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [0, 1])
async def test_one_cancelled_caller_leaves_login_running(client, cancelled):
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        calls = [group.create_task(client.read(i)) for i in range(2)]
        await client.started.wait()
        calls[cancelled].cancel()
        with pytest.raises(asyncio.CancelledError):
            await calls[cancelled]
        assert not client.stopped.is_set()
        client.release.set()

    assert calls[1 - cancelled].result() == ("synthetic", 1 - cancelled)
    assert client.calls == [1 - cancelled]
    assert client.attempts == 1


@pytest.mark.asyncio
async def test_last_cancellation_stops_login_and_allows_retry(client):
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        calls = [group.create_task(client.read(i)) for i in range(2)]
        await client.started.wait()
        for call in calls:
            call.cancel()

    assert all(call.cancelled() for call in calls)
    assert client.stopped.is_set()
    assert client.token is None
    assert client.calls == []
    client.release.set()
    assert await client.read(2) == ("synthetic", 2)
    assert client.attempts == 2


@pytest.mark.asyncio
async def test_clients_do_not_block_each_other(client):
    other = Client()
    try:
        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            first = group.create_task(client.read(1))
            await client.started.wait()
            other.release.set()
            assert await other.read(2) == ("synthetic", 2)
            assert not first.done()
            client.release.set()
        assert first.result() == ("synthetic", 1)
        assert client.attempts == other.attempts == 1
    finally:
        await other.clientsession.close()
