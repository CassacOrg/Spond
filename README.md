# Spond SDK · CassacOrg

This is the [CassacOrg fork](https://github.com/CassacOrg/Spond) of
[Ola Thoresen's unofficial Spond library](https://github.com/Olen/Spond).
It keeps the v1 Python imports for Core and Club.

See the [changelog](CHANGELOG.md) for upgrade notes and changes since the fork.

## Install the CassacOrg fork

Use Git and Python 3.11 or later. Copy the full 40-character commit ID from
the [commit history](https://github.com/CassacOrg/Spond/commits/main/)
after checking that the tests passed for that revision. Replace the
placeholder below and run these commands outside the source checkout
in a new directory (Linux or macOS).

```sh
export SPOND_COMMIT='<full commit ID>'
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "spond @ git+https://github.com/CassacOrg/Spond.git@${SPOND_COMMIT}"
python -m pip check
```

Verify the source recorded by pip in the same shell. This also checks that
Python imports the installed SDK. No Spond credentials are needed.

```sh
python -I - <<'PY'
import json
import os
from importlib.metadata import distribution
from inspect import getfile
from pathlib import Path
from spond.spond import Spond

dist = distribution("spond")
source = json.loads(dist.read_text("direct_url.json") or "{}")
vcs = source.get("vcs_info", {})
if (source.get("url") != "https://github.com/CassacOrg/Spond.git"
        or vcs.get("vcs") != "git"
        or vcs.get("commit_id") != os.environ["SPOND_COMMIT"]):
    raise SystemExit("Unexpected SDK source or commit")
if Path(getfile(Spond)).resolve() != dist.locate_file("spond/spond.py").resolve():
    raise SystemExit("Unexpected SDK import path")
print(dist.version, source["url"], vcs["commit_id"])
PY
```

Both projects use the distribution name `spond`. A plain `pip install spond`
selects the package index. Keep the full Git reference in your project's
requirements and use a fresh environment when switching revisions.

### Versioning

In `1.2.1+cassacorg.1`, `1.2.1` is the upstream base and `cassacorg.1`
identifies our first downstream build series. Increment the local number
for each new downstream release on that base. Multiple commits can share a
version during development. The commit ID identifies the exact SDK source.
Lock dependencies separately if you need to reproduce the entire environment.

### Requirements

- Python 3.11 or later
- `aiohttp` 3.14.4 or later

This fork follows the minimum in [Olen/Spond #276](https://github.com/Olen/Spond/pull/276).
It includes fixes to HTTP parsing and response handling described in the
[aiohttp changelog](https://docs.aiohttp.org/en/stable/changes.html).
If your application pins an older version, update the constraint and resolve
your dependencies again. CI runs the SDK tests with both the normal Poetry
resolution and the minimum version on Python 3.11 through 3.15. Each job
checks that Poetry uses the requested Python version before running the tests.

The separate **Latest dependencies** workflow checks for breakage between
commits. Every Monday at 05:17 UTC it resolves fresh versions within the
declared constraints on Python 3.15, lists the installed packages, runs
`pip check` and tests the SDK. It also runs on PRs that change the workflow.
To rerun it, choose **Actions → Latest dependencies → Run workflow**.
Any lock file changes stay on the runner. Dependabot and regular CI are unchanged.

## Usage

You need a username and password from Spond

### Example code

```
import asyncio
from spond import spond

username = 'my@mail.invalid'
password = 'Pa55worD'
group_id = 'C9DC791FFE63D7914D6952BE10D97B46'  # fake 

async def main():
    async with spond.Spond(username=username, password=password) as s:
        group = await s.get_group(group_id)
        print(group['name'])

asyncio.run(main())

```

### Client lifetime

Both `Spond` and `SpondClub` open an HTTP session when constructed. Use
`async with` inside the running event loop to close it on normal exit,
exceptions and cancellation. Entering the context does not log in.

For a long-lived client, finish requests before shutdown and call
`await client.close()` in a `finally` block. Closing stops a pending shared
login and cancels its waiting calls. Repeated closes are safe. Existing code
using `await client.clientsession.close()` still works. Check `client.closed`
to inspect the session state and create a new client after closing.

### Core and Club login

`Spond` posts to `/core/v1/auth2/login` and reads `accessToken.token`.
`SpondClub` posts to `/club/v1/login` and reads `loginToken`, following
[Olen/Spond #273](https://github.com/Olen/Spond/pull/273). This replaces
the old Club `auth2/login` route. Keep tokens on their respective clients.
Each client uses the same route for initial login and reauthentication.
Neither follows login redirects or resends credentials to an alternate route.

### Rejected access tokens

A direct HTTP 401 on a bearer request invalidates the rejected token.
By default the SDK raises `spond.UnauthorizedError` immediately. A later
authenticated call can log in lazily as usual. This exception is both
an `AuthenticationError` and a `ValueError`. A 403 does not trigger login.

To allow one automatic retry of a read, set
`client.reauthenticate_on_401 = True` on either client. This can send the
stored credentials to the normal login endpoint again. Concurrent callers
share the login. A second 401 stops the read. Transaction pagination retries
only the current page, with one retry budget for the entire call.

Use Python booleans for `reauthenticate_on_401`. The default is `False`.
Earlier versions treated nonempty strings such as `"false"` and `"0"` as
permission to log in again. Assigning a non-boolean now raises `ValueError`
and leaves the previous setting unchanged. To turn retries off, assign
`False` explicitly.

Only direct bearer GETs qualify. The SDK never replays POSTs, PUTs or
chat messages for authentication and refuses redirects on writes.
A preliminary read in an event update can retry before the first write.
Check the outcome of an interrupted write before manually repeating it.

This policy responds to server rejections. It does not infer token expiry
from the client clock or use a refresh-token endpoint.

### Chat sessions

Concurrent reads and sends on one client share a single chat login.
Each caller still makes its own request. Cancelling one waiter leaves
the login running for the others. Closing the client cancels it.

If the chat server returns HTTP 401, the SDK discards the rejected chat
session and raises `UnauthorizedError`. The bearer token and the last
successful message list are preserved. The next explicit chat call can
establish a fresh session. A delayed rejection from the old session cannot
clear the new one. The SDK never automatically resends a message.

### Timeouts and bounded read retries

Both clients keep the session timeout and perform zero extra transient
attempts by default. Configure each client before use.

```python
client.request_timeout = 10.0
client.max_read_retries = 2
```

- `request_timeout` adds a deadline per HTTP attempt, including reading
  the response. It applies to login, chat and writes too. Use a positive
  number of seconds up to 86400, or `None` to remove the extra deadline.
  A shorter session timeout still applies. Use an outer `asyncio.timeout`
  to bound a complete operation including waits and pagination.
- `max_read_retries` allows 0 to 3 extra attempts for bearer GETs after
  a timeout, connection reset, server disconnect or HTTP 408, 429, 500,
  502, 503 or 504. Transaction pages share this budget. Only the current
  page is repeated. The optional 401 replay has its own separate limit.
- The SDK waits 1, 2 then 4 seconds when no Retry-After header is present.
  A single header with 1–9 ASCII digits or a standard GMT HTTP date
  (IMF-fixdate) overrides the delay. A past date means zero seconds.
  An invalid, repeated or longer-than-30-second delay stops retries.
- Login, chat and writes never use this retry policy. Cancellation and
  invalid response data propagate immediately. The limits count SDK
  attempts. The HTTP library may reconnect internally on a stale connection.

### HTTP errors and diagnostics

For API and chat requests, handle these errors before using the result.

| Condition | Exception |
| --- | --- |
| HTTP 401 | `UnauthorizedError` with the retry rules above |
| Missing event (404) | `KeyError` |
| Other unsuccessful HTTP status | `SpondHTTPError` with numeric `status` |
| Unusable JSON or unexpected response shape | `InvalidResponseError` |
| Timeout | `TimeoutError` |
| Other aiohttp transport failure | `aiohttp.ClientError` |

Both `SpondHTTPError` and `InvalidResponseError` inherit from `ValueError`.
For transient HTTP statuses, `error.retry_after` gives the requested delay in
seconds when the header is usable. Otherwise it is `None`.

### Login failures

For both Core and Club, catch `spond.LoginHTTPError` **before**
`AuthenticationError` or `SpondHTTPError`. It inherits from both for
compatibility. It carries the numeric `status` and a validated `retry_after`
delay in seconds when available.

| Login outcome | Automatic login (including reauthentication) | Explicit `login()` |
| --- | --- | --- |
| HTTP 408, 5xx or 429 without a lockout | `LoginHTTPError`, session stays open | Same |
| Rejected credentials, explicit 429 lockout or unusable token | `AuthenticationError`, session closes | `AuthenticationError`, session stays open |

A failed login clears the bearer token. The client ignores 408 and 5xx
response bodies. On 429 it checks for an explicit lockout (`outOfLoginAttempts`
or code `1002`) and never accepts a token. No login is replayed. A later
call on an open client can start a new login. Respect rate limits before
making that call.
Use `async with` or close the client in `finally` even after a login error.
A 401 on an already authenticated request follows the separate rules above.

Normal error messages omit server bodies and request URLs. Avoid logging
request objects, exception internals or tracebacks that include local variables.
After a timeout or invalid response to a write, check the outcome before
repeating the operation.

## Key methods

### List limits

Use positive Python integers for `max_events` (default 100), `max_posts`
(default 20) and `max_chats` (default 100). Earlier versions forwarded
invalid limits to the server. Zero, negative numbers, booleans, strings,
floats and `None` now raise `ValueError` before login or any request.

If the server returns more items than requested, the SDK raises
`InvalidResponseError` without returning a partial list. Both errors leave
the previous cached result intact. This check runs after decoding the
response and does not limit download size. Spond Club transactions still
use a separate full-page threshold.

### get_groups()

Get details of all your group memberships and all members of those groups.

### get_events()

Retrieve up to 100 events by default. Use `max_events` to change the limit.
Other filters include `group_id`, `subgroup_id`, `include_scheduled` and
`include_hidden`.

For `get_events()` and `get_posts()`, omit `group_id` or pass `None` to
request a list without a group filter. The same rule applies to
`subgroup_id` on events. Supply a nonblank string to filter the request.
Empty strings previously dropped the filter silently. Blank strings and
non-string IDs now raise `ValueError` before login or any request, leaving
the previous result intact.

Use Python booleans (`True` or `False`) for `include_scheduled` and
`include_hidden`. Both default to `False`. Earlier versions treated the
string `"false"` as a request to include hidden events. Strings, numbers
and `None` now raise `ValueError` before login or any request and leave
the previous result intact.

The four time filters (`min_start`, `max_start`, `min_end`, `max_end`) accept
Python dates and datetimes. Use timezone-aware datetimes for local times.
The client converts them to UTC and truncates fractional seconds to
milliseconds. Naive datetimes are interpreted as UTC on every machine.
A plain date still means midnight UTC. Earlier versions silently replaced
the time of every datetime with midnight UTC.

```python
from datetime import datetime
from zoneinfo import ZoneInfo

oslo = ZoneInfo("Europe/Oslo")
events = await client.get_events(
    min_start=datetime(2027, 1, 11, 17, 30, tzinfo=oslo),
    max_start=datetime(2027, 1, 11, 20, 0, tzinfo=oslo),
)
```

This example sends start bounds of `16:30` and `19:00` UTC on 11 January.
A direct lookup via `get_event(uid)` is independent of the list filters.

### Event and member IDs

Pass raw IDs to `get_event`, `update_event`, `get_event_attendance_xlsx`
and `change_response`. The client encodes each ID as one URL path segment.
For example, `a/b` becomes `a%2Fb` in the URL. Supplying `a%2Fb` instead
would refer to a different ID. JSON bodies keep the original values.

IDs must be nonblank strings other than `.` and `..`. Invalid IDs fail
before login with `ValueError`. A blank or non-string event ID in
`get_event` or `update_event` raises `KeyError` instead.

### update_event(uid, updates)

The event ID in `uid` determines the target. Omit `updates["id"]`, set it to
`None` or supply the same ID. A conflicting ID raises `ValueError` before
any request. The SDK copies the supplied writable values before waiting for
another update, login or the event lookup. Explicit values such as `False`,
`0`, `""` and `[]` are preserved.

Overlapping `update_event` calls for the same event on one client run in
order. Each call reads the event after the preceding call finishes. For
example, changing the heading and then the description keeps both changes
when the server returns the updated heading. If both calls set the same
field, the later update takes precedence. Other event IDs can proceed
independently. This does not coordinate separate clients or other writers.

The fetched event and the update response must both identify the target.
A missing or different ID raises `InvalidResponseError`. If the POST was
sent, the change may already have been applied, even after cancellation.
Fetch the event with `await client.get_event(uid)` and check the result
before trying again.
The SDK never automatically repeats the POST.

### get_person()
Get a member's details.

### get_messages(max_chats=100)
Get up to 100 recent chats by default. Use `max_chats` to change the limit.

### send_message(text, user=None, group_uid=None, chat_id=None)
Send a message with content `text`.
An existing `chat_id` takes precedence and skips recipient lookup.
It must be a nonblank string. An invalid ID raises `ValueError` without
falling back to the supplied recipient. Omit `chat_id` or pass `None`
to start a new chat. The client checks the required identifiers for
type and blank values before login or any other HTTP request.
For a new chat, supply both `user` and `group_uid`. Only members and guardians
in that group are considered. Use a profile ID or member ID when possible.
Exact email and full name matches also work.

Unlike `get_person()`, which returns the first match across groups, a new chat
requires one distinct profile. Multiple entries for the same guardian profile
count once. A missing group or recipient raises `KeyError`. Ambiguous matches
raise `ValueError` and a missing profile ID raises `InvalidResponseError`.
These checks happen before chat login or message submission.

The lookup uses the client's cached groups. Call `await client.get_groups()`
first if membership may have changed.

### get_event_attendance_xlsx()
Get Excel attendance report for a single event, available via the web client.

### change_response()
Change a member's response for an event (e.g. accept/decline)

### get_posts()
Retrieve posts from group walls. Use `group_id` to select a group, following
the same rules as `get_events()`. Set `include_comments` to `True` (the
default) or `False`. Other values raise `ValueError` before login or any
request and leave the previous result intact.

### get_profile()
Retrieve information connected to the user's account.

### SpondClub.get_transactions(club_id, skip=None, max_items=100)

Use a positive integer for `max_items` and either `None` or a non-negative
integer for `skip`. Booleans, floats and numeric strings are rejected.
Invalid arguments raise `ValueError` before login or any page request and
leave the previous result intact. Earlier versions could fetch a full page
even when `max_items` was zero or negative.

The SDK returns full pages in server order. For example, a limit of 26
can return 50 rows when the server sends pages of 25.

Each row must have an integer or nonblank string `id`. The SDK compares IDs
by type and value within a single call, including the entire last page.
If any ID is missing, invalid or repeated, the call raises `InvalidResponseError`
and leaves `client.transactions` at its previous successful value. Discard
the failed export and fetch again from the original offset. Removing duplicates
alone could hide rows skipped when page boundaries moved.

This check detects repeated IDs. It cannot detect every missing row or
guarantee a snapshot while transactions are changing on the server.

## Example scripts

The following scripts are included in `examples/`.  Some of the scripts might require additional packages to be installed (csv, ical etc).

Rename the file `config.py.sample` to `config.py` and add your username and password to the file before running the samples.

### ical.py
Generates an ics-file of upcoming events.

### groups.py
Generates a json-file for each group you are a member of.

### attendance.py &lt;-f from_date&gt; &lt;-t to_date&gt; [-a]
Generates a csv-file for each event between `from_date` and `to_date` with attendance status of all organizers.  The optional parameter `-a` also includes all members that has been invited.

### transactions.py
Generates a csv-file for transactions / payments appeared in [Spond Club](https://www.spond.com/spond-club-overview/) > Finance > Payments.

### manual_test_functions.py
Demonstrates most `get...()` methods.

## AsyncIO
[Asyncio](https://docs.python.org/3/library/asyncio.html) might seem intimidating in the beginning, but for basic stuff, it is quite easy to follow the examples above, and just remeber to prefix functions that use the API with `async def ...` and to `await` all API-calls and all calls to said functions.

[This article](https://realpython.com/async-io-python/) will give a nice introduction to both why, when and how to use asyncio in projects.

## API documentation

[Olen's documentation](https://olen.github.io/Spond/) covers upstream.
To browse the API for this fork, run these commands from its checkout:

```shell
poetry install
poetry run pdoc --docformat numpy ./spond
```

A browser tab opens at `http://localhost:8080` with a searchable, navigable
view of all public modules, classes, and methods, and a "View Source" link
next to each one. Pages update automatically when the docstrings change.

To generate static HTML instead:

```shell
poetry run pdoc --docformat numpy -o docs/ ./spond
```

The `--docformat numpy` flag parses NumPy-style `Parameters`, `Returns`, and
`Raises` sections as structured lists — omit it and the param list renders as
one flat paragraph.

The leading `./` is important when developing inside the repo — without it,
pdoc would document the *installed* `spond` package from `site-packages`
rather than your local checkout.

## Contributing

### Keeping a PR up to date with `main`

Add the `updateme` label to a PR targeting `main` and a GitHub Actions workflow will automatically merge `main` into the PR branch every time `main` advances. This is opt-in: PRs without the label are left alone.

Limitations:
- Only acts on PRs whose base branch is `main`. PRs targeting other branches are ignored even with the label.
- Only works for PRs from branches in this repository. PRs from forks cannot be pushed to via the workflow's token and will be skipped (the workflow logs which PRs it skipped).
- If `gh pr update-branch` fails for a given PR (merge conflict, branch protection rule, transient API error, etc.), that PR is skipped for this run and the failure is logged. The label stays on, so the next push to `main` will retry automatically.
