# CassacOrg/Spond changelog

This log covers the CassacOrg fork of [Olen/Spond](https://github.com/Olen/Spond).
The first entry describes changes since the [v1.2.1 starting point](https://github.com/CassacOrg/Spond/commit/51bca88edde0d22b6eac3fe81e3ab1b2dd8bf1ff).

## 1.2.1+cassacorg.1 — 2027-01-01

This is the first CassacOrg release. The distribution and Python import
name remain `spond`. [Install from a full Git commit ID](README.md#install-the-cassacorg-fork)
to select the exact revision of this fork.

### Upgrading from 1.2.1

- Python 3.11 or later is still required. The minimum `aiohttp` version
  rises from 3.13.0 to 3.14.4. Update any older dependency pins.
- Use actual booleans for list flags and `reauthenticate_on_401`, positive
  integers for list limits and nonblank strings for group filters. Omit
  unused filters or pass `None`. Invalid values now raise `ValueError`
  before the request.
- Pass raw event and member IDs. The client encodes each as a single URL
  path segment. Pre-encoded IDs can select a different record.
- Check date filters that relied on midnight. Event queries now preserve
  the time of day to millisecond precision. Aware datetimes convert to UTC,
  naive datetimes are interpreted as UTC and dates still mean midnight UTC.
- For a new chat, supply `user` and `group_uid`. The recipient must resolve
  to one distinct profile in that group. An explicit invalid `chat_id`
  raises `ValueError` even when a recipient is supplied.

### Login, sessions and errors

- Both clients support `async with` and `await client.close()`. Concurrent
  requests on one client share automatic login. Chat has its own session.
- Club now uses `/club/v1/login` and `loginToken`. Core keeps
  `/core/v1/auth2/login` and `accessToken.token`. Update login fixtures
  that assumed both clients used the same response.
- Catch `LoginHTTPError` before `AuthenticationError` to distinguish
  temporary HTTP failures from rejected credentials. API calls report
  rejected tokens through `UnauthorizedError` and invalid response data
  through `InvalidResponseError`.
- Set `request_timeout` to limit individual HTTP attempts. Extra retries
  for transient bearer GET failures (`max_read_retries`) and one login
  retry on a bearer GET after HTTP 401 (`reauthenticate_on_401`) are
  separate options. Both default to off. The SDK never automatically
  resends writes or chat messages.

### Events and data integrity

- `update_event` preserves explicit values such as `False`, `0`, `""`
  and `[]`. It checks the requested ID against the fetched event and the
  update response. Overlapping updates to the same event run in order
  on one client. Other clients can still change the event concurrently.
- If a write times out or its response cannot be verified, check the
  server state before trying again. The change may already have applied.
- Event, post and chat lists reject oversized results. Club transactions
  still return full pages and can exceed `max_items`. Use a positive integer
  for `max_items` and a non-negative integer or `None` for `skip`.
- A missing, invalid or duplicate transaction ID aborts the export and
  preserves the last successful result. Restart from the original offset
  if a page fails.

See the [SDK guide](README.md#usage) for examples and exception handling.
