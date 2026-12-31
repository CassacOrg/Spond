"""Exercise the example clients without credentials, optional packages or network."""

import asyncio
import runpy
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from spond.club import SpondClub
from spond.spond import Spond

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
pytestmark = pytest.mark.asyncio


@pytest.fixture
def example(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    config = SimpleNamespace(
        username="test@example.invalid", password="unused", club_id="c"
    )
    monkeypatch.setitem(sys.modules, "config", config)
    monkeypatch.setitem(
        sys.modules, "ics", SimpleNamespace(Calendar=SimpleNamespace, Event=object)
    )
    event = {"id": "e", "heading": "Training", "startTimestamp": "2027-01-01"}
    for method, result in {
        "get_profile": {"id": "p", "firstName": "A", "lastName": "B"},
        "get_groups": [],
        "get_events": [event],
        "get_messages": [],
        "get_posts": [],
        "get_event": event,
        "get_event_attendance_xlsx": b"example",
    }.items():
        monkeypatch.setattr(Spond, method, AsyncMock(return_value=result))

    def load(name):
        path = EXAMPLES / f"{name}.py"
        monkeypatch.setattr(sys, "argv", [str(path)])
        return runpy.run_path(str(path))["main"]

    return load


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
@pytest.mark.parametrize(
    ("script", "client", "method"),
    [
        ("attendance", Spond, "get_events"),
        ("groups", Spond, "get_groups"),
        ("ical", Spond, "get_events"),
        ("manual_test_functions", Spond, "get_profile"),
        ("manual_test_functions", SpondClub, "get_transactions"),
        ("transactions", SpondClub, "get_transactions"),
    ],
)
async def test_example_closes_on_error(
    example, monkeypatch, script, client, method, error
):
    failure = error()
    request = AsyncMock(side_effect=failure)
    monkeypatch.setattr(client, method, request)
    main = example(script)
    with pytest.raises(error) as raised:
        await main()
    assert raised.value is failure
    request.assert_awaited_once()
    # The shared check_client_sessions fixture verifies all real sessions at teardown.


async def test_empty_transactions(example, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(SpondClub, "get_transactions", AsyncMock(return_value=[]))
    await example("transactions")()
    assert "No transactions found." in capsys.readouterr().out
    assert not (tmp_path / "exports").exists()
