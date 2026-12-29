"""Client session ownership and compatibility for both API families."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from spond import AuthenticationError
from spond.club import SpondClub
from spond.spond import Spond

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("factory", [Spond, SpondClub])
async def test_context_is_lazy_and_closes_once(factory, monkeypatch):
    client = factory("test@example.invalid", "unused")
    session = client.clientsession
    close = AsyncMock(wraps=session.close)
    monkeypatch.setattr(session, "close", close)
    async with client as active:
        assert active is client
        assert not active.closed
        assert active.token is None
        assert active.clientsession is session

    assert client.closed and session.closed
    await client.close()
    close.assert_awaited_once()
    with pytest.raises(RuntimeError, match="closed"):
        await client.__aenter__()


@pytest.mark.parametrize("factory", [Spond, SpondClub])
async def test_context_propagates_exception(factory):
    error = ValueError("synthetic failure")
    with pytest.raises(ValueError) as exc:
        async with factory("test@example.invalid", "unused") as client:
            raise error
    assert exc.value is error
    assert client.closed


@pytest.mark.parametrize("factory", [Spond, SpondClub])
async def test_explicit_and_legacy_close(factory):
    first = factory("test@example.invalid", "unused")
    second = factory("test@example.invalid", "unused")
    await first.close()
    assert first.clientsession.closed
    assert not second.closed
    await second.clientsession.close()
    assert second.closed
    await second.close()


async def test_cancelled_context_closes_session():
    client = Spond("test@example.invalid", "unused")
    entered = asyncio.Event()

    async def use_client():
        async with client:
            entered.set()
            await asyncio.Event().wait()

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        caller = group.create_task(use_client())
        await entered.wait()
        caller.cancel()
    assert caller.cancelled()
    assert client.closed


async def test_close_drains_shared_login(monkeypatch):
    client = Spond("test@example.invalid", "unused")
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def login():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(client, "login", login)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        callers = [group.create_task(client.get_groups()) for _ in range(2)]
        await started.wait()
        await client.close()
        assert stopped.is_set()
        assert client.closed
    assert all(caller.cancelled() for caller in callers)


async def test_rejected_automatic_login_closes_only_once(monkeypatch):
    client = Spond("test@example.invalid", "unused")
    close = AsyncMock(wraps=client.clientsession.close)
    monkeypatch.setattr(client.clientsession, "close", close)
    monkeypatch.setattr(client, "login", AsyncMock(side_effect=AuthenticationError))
    with pytest.raises(AuthenticationError):
        async with client:
            await client.get_groups()
    assert client.closed
    close.assert_awaited_once()
