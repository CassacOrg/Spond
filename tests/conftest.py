"""Catch leaked client sessions at test teardown, independently of GC timing."""

from functools import wraps

import aiohttp
import pytest
import pytest_asyncio


@pytest_asyncio.fixture(autouse=True)
async def check_client_sessions(monkeypatch):
    sessions = []
    original = aiohttp.ClientSession.__init__

    @wraps(original)
    def track(session, *args, **kwargs):
        original(session, *args, **kwargs)
        sessions.append(session)

    monkeypatch.setattr(aiohttp.ClientSession, "__init__", track)
    yield

    leaked = [session for session in sessions if not session.closed]
    for session in leaked:
        await session.close()
    if leaked:
        pytest.fail(f"Test left {len(leaked)} aiohttp client session(s) open")
