"""Event list query parameters, without HTTP or local clock assumptions."""

from datetime import UTC, date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from spond.spond import Spond

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("argument", "parameter"),
    [
        ("min_start", "minStartTimestamp"),
        ("max_start", "maxStartTimestamp"),
        ("min_end", "minEndTimestamp"),
        ("max_end", "maxEndTimestamp"),
    ],
)
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2028, 2, 29), "2028-02-29T00:00:00.000Z"),
        (datetime(2027, 1, 1, 7, 5, 3), "2027-01-01T07:05:03.000Z"),
        (
            datetime(2027, 1, 1, 7, 5, 3, 987654, tzinfo=UTC),
            "2027-01-01T07:05:03.987Z",
        ),
        (
            datetime(2027, 1, 1, 0, 15, tzinfo=timezone(timedelta(hours=1))),
            "2026-12-31T23:15:00.000Z",
        ),
        (
            datetime(2027, 6, 30, 23, 45, tzinfo=timezone(timedelta(hours=-4))),
            "2027-07-01T03:45:00.000Z",
        ),
        (
            datetime(2027, 7, 1, 8, 45, tzinfo=timezone(timedelta(minutes=330))),
            "2027-07-01T03:15:00.000Z",
        ),
    ],
)
async def test_each_filter_in_isolation(argument, parameter, value, expected):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        client._bearer_request = AsyncMock(return_value=[])
        await client.get_events(**{argument: value})
        assert client._bearer_request.await_args.kwargs["params"] == {
            "max": "100",
            "scheduled": "False",
            parameter: expected,
        }


async def test_mixed_window_preserves_other_filters_and_caches_success():
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        events = [{"id": "event"}]
        client._bearer_request = AsyncMock(return_value=events)
        result = await client.get_events(
            group_id="group",
            subgroup_id="subgroup",
            include_scheduled=True,
            include_hidden=True,
            max_events=7,
            min_start=date(2027, 1, 11),
            max_start=datetime(2027, 1, 11, 16, 30, tzinfo=UTC),
            min_end=datetime(2027, 1, 11, 17, 30),
            max_end=datetime(2027, 1, 11, 21, tzinfo=timezone(timedelta(hours=1))),
        )
        assert client._bearer_request.await_args.kwargs["params"] == {
            "groupId": "group",
            "subGroupId": "subgroup",
            "scheduled": "True",
            "includeHidden": "true",
            "max": "7",
            "minStartTimestamp": "2027-01-11T00:00:00.000Z",
            "maxStartTimestamp": "2027-01-11T16:30:00.000Z",
            "minEndTimestamp": "2027-01-11T17:30:00.000Z",
            "maxEndTimestamp": "2027-01-11T20:00:00.000Z",
        }
        assert result is client.events is events


@pytest.mark.parametrize("value", ["PRIVATE", 0, False, []])
async def test_invalid_filter_never_requests_or_replaces_events(value):
    async with Spond("test@example.invalid", "unused") as client:
        client.token = "synthetic"
        client.events = [{"id": "previous"}]
        client._bearer_request = AsyncMock()
        with pytest.raises(TypeError, match="date or datetime") as error:
            await client.get_events(min_start=value)
        assert "PRIVATE" not in str(error.value)
        client._bearer_request.assert_not_awaited()
        assert client.events == [{"id": "previous"}]
