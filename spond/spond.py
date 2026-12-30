#!/usr/bin/env python3
"""Core Spond API client.

This module contains the `Spond` class, the main entrypoint to the
[Spond](https://spond.com/) consumer API: account profile, groups, members,
events, posts, and chats. For the separate Spond Club finance API, see
`spond.club`.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import quote
from weakref import WeakValueDictionary

from . import InvalidResponseError, JSONDict, SpondHTTPError, UnauthorizedError
from ._event_template import _EVENT_TEMPLATE
from ._http import read_list, read_object, request
from .base import _SharedLogin, _SpondBase

if TYPE_CHECKING:
    from collections.abc import Iterator


def _path_id(value: str) -> str:
    """Encode one raw ID without letting it change the route or query."""
    if not isinstance(value, str) or not value.strip() or value in (".", ".."):
        raise ValueError("Expected a nonblank ID other than '.' or '..'.")
    return quote(value, safe="")


def _list_limit(name: str, value: int) -> str:
    """Validate before login and serialize the consumer API's max parameter."""
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer.")
    return str(value)


def _check_list_size(data: list[JSONDict] | None, limit: int) -> None:
    """Reject an oversized response before replacing the previous result."""
    if data is not None and len(data) > limit:
        raise InvalidResponseError("List exceeds the requested limit.")


def _require_bool(name: str, value: object) -> None:
    """Reject ambiguous flags such as the truthy string "false"."""
    if type(value) is not bool:
        raise ValueError(f"{name} must be True or False.")


def _group_filters(
    group_id: str | None, subgroup_id: str | None = None
) -> dict[str, str]:
    """Omit only absent filters so an empty ID cannot broaden a list request."""
    params = {}
    if group_id is not None:
        if not isinstance(group_id, str) or not group_id.strip():
            raise ValueError("group_id must be a nonblank string or None.")
        params["groupId"] = group_id
    if subgroup_id is not None:
        if not isinstance(subgroup_id, str) or not subgroup_id.strip():
            raise ValueError("subgroup_id must be a nonblank string or None.")
        params["subGroupId"] = subgroup_id
    return params


def _event_timestamp(value: datetime | date) -> str:
    """Serialize an event filter in UTC without using the host time zone."""
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            instant = value.replace(tzinfo=UTC)
        else:
            instant = value.astimezone(UTC)
    elif isinstance(value, date):
        instant = datetime.combine(value, datetime.min.time(), tzinfo=UTC)
    else:
        raise TypeError("Event time filters require a date or datetime.")
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Spond(_SpondBase):
    """Async client for the Spond consumer API.

    Authentication happens lazily on the first API call (via the
    `require_authentication` decorator inherited from `spond.base._SpondBase`);
    you do not need to call `login()` explicitly.

    Several `get_*` methods cache their last response on the instance
    (`self.groups`, `self.events`, `self.posts`, `self.messages`,
    `self.profile`). This lets lookup helpers like `get_group(uid)` and
    `get_person(user)` avoid re-fetching when called repeatedly. To force a
    refresh, set the relevant attribute to `None` and call the `get_*` method
    again, or call the underlying `get_*s()` method directly.

    Use an async context or close the client in a finally block.

    ```python
    s = Spond(username="...", password="...")
    try:
        groups = await s.get_groups()
        ...
    finally:
        await s.close()
    ```

    Example
    -------
    ```python
    import asyncio
    from spond import spond

    async def main():
        async with spond.Spond("me@example.invalid", "secret") as s:
            groups = await s.get_groups() or []
            for g in groups:
                print(g["name"])

    asyncio.run(main())
    ```
    """

    _API_BASE_URL: ClassVar = "https://api.spond.com/core/v1/"
    _EVENT_TEMPLATE: ClassVar = _EVENT_TEMPLATE
    _EVENT: ClassVar = "event"
    _GROUP: ClassVar = "group"

    def __init__(self, username: str, password: str) -> None:
        """Construct a Spond client.

        The credentials are stored on the instance and used to obtain an access
        token on the first authenticated call. An aiohttp `ClientSession` is
        opened immediately. Use `async with` or call `await s.close()` when
        finished to avoid leaking the session.

        Parameters
        ----------
        username : str
            Spond account email address.
        password : str
            Spond account password. For accounts with 2FA enabled, login will
            currently fail — Spond's TOTP flow is not yet supported.
        """
        super().__init__(username, password, self._API_BASE_URL)
        self._event_update_locks: WeakValueDictionary[str, asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._chat_login = _SharedLogin()
        self._chat_generation = 0
        self._chat_url = None
        self._auth = None
        self.groups: list[JSONDict] | None = None
        self.events: list[JSONDict] | None = None
        self.posts: list[JSONDict] | None = None
        self.messages: list[JSONDict] | None = None
        self.profile: JSONDict | None = None

    async def close(self) -> None:
        """Cancel any pending chat handshake before closing the client."""
        try:
            await self._chat_login.cancel()
        finally:
            self._chat_url = self._auth = None
            await super().close()

    async def _login_chat(self) -> None:
        """Exchange the bearer token for a separate chat session."""
        api_chat_url = f"{self.api_url}chat"
        result = await self._bearer_request("post", api_chat_url)
        url, auth = result.get("url"), result.get("auth")
        if not isinstance(url, str) or not url or not isinstance(auth, str) or not auth:
            raise InvalidResponseError("Invalid chat login response.")
        self._chat_generation += 1
        self._chat_url, self._auth = url, auth

    async def _chat_request(self, method, path, reader, **kwargs):
        """Send once, retiring only the chat session rejected by the server."""
        if not self._auth:
            await self._chat_login.run(self._login_chat)
        if not self._auth or not self._chat_url:
            raise UnauthorizedError("Chat session unavailable.")

        generation = self._chat_generation
        async with request(
            self.clientsession,
            method,
            f"{self._chat_url}{path}",
            headers={"auth": self._auth},
            allow_redirects=False,
            attempt_timeout=self.request_timeout,
            **kwargs,
        ) as response:
            if response.status == 401:
                # A late rejection must not invalidate a newer handshake,
                # even when the server issues the same token again.
                if self._chat_generation == generation:
                    self._chat_url = self._auth = None
                raise UnauthorizedError("Chat request rejected (HTTP 401).")
            return await reader(response)

    @_SpondBase.require_authentication
    async def get_profile(self) -> JSONDict:
        """Retrieve the authenticated user's profile.

        The profile dict includes at least the user's `id`, `firstName`, and
        `lastName`, plus contact details and account preferences. The full
        response is cached on `self.profile`.

        Returns
        -------
        JSONDict
            The profile object as returned by the Spond API.
        """
        url = f"{self._API_BASE_URL}profile"
        data = await self._bearer_request("get", url)
        if not data.get("id"):
            raise InvalidResponseError("Missing profile identifier.")
        self.profile = data
        return data

    @_SpondBase.require_authentication
    async def get_groups(self) -> list[JSONDict] | None:
        """Retrieve every group the authenticated user is a member of.

        Each group dict includes a `members` list, with each member dict
        containing `id`, `firstName`, `lastName`, and (for child profiles
        managed by another account) a nested `guardians` list of the same
        shape. The full response is cached on `self.groups` and reused by
        `get_group(uid)` and `get_person(user)`.

        Returns
        -------
        list[JSONDict] or None
            A list of groups, each represented as a dictionary. `None` if the
            account has no groups at all.
        """
        url = f"{self.api_url}groups/"
        data = await self._bearer_request("get", url, reader=read_list)
        self.groups = data
        return data

    @_SpondBase.require_authentication
    async def get_group(self, uid: str) -> JSONDict:
        """Look up a single group by its unique id.

        Searches the cached `self.groups` (populated by `get_groups()` on
        first call). To force a refresh, set `self.groups = None` first.

        Parameters
        ----------
        uid : str
            UID of the group.

        Returns
        -------
        JSONDict
            The group's details, with the same shape as elements returned by
            `get_groups()`.

        Raises
        ------
        KeyError
            If no group with the given id is found (or the user has no groups).
        """
        return await self._get_entity(self._GROUP, uid)

    @_SpondBase.require_authentication
    async def get_person(self, user: str) -> JSONDict:
        """Look up a member or guardian by any of several identifiers.

        Searches every member of every cached group (and each member's
        `guardians` list). The first match wins. The cache `self.groups` is
        populated by `get_groups()` if empty.

        Parameters
        ----------
        user : str
            Identifier to match against. Accepted forms:

            - the member's `id`
            - the member's email (exact match)
            - first and last name joined by a single space
              (e.g. `"Ola Thoresen"`)
            - the member's `profile.id` (different from `id` for child profiles)

        Returns
        -------
        JSONDict
            The first matching member or guardian dict. Shape matches the
            entries in a group's `members` list from `get_groups()`.

        Raises
        ------
        KeyError
            If no match is found across any group or guardian.
        """
        if not self.groups:
            await self.get_groups()
        for group in self.groups or []:
            for person in self._group_people(group):
                if self._match_person(person, user):
                    return person
        raise KeyError("Person not found.")

    @staticmethod
    def _group_people(group: JSONDict) -> Iterator[JSONDict]:
        """Visit each member followed by their guardians in response order."""
        members = group.get("members")
        if not isinstance(members, list):
            raise InvalidResponseError("Invalid group member list.")
        for member in members:
            if not isinstance(member, dict):
                raise InvalidResponseError("Invalid group member.")
            yield member
            guardians = member.get("guardians")
            if guardians is None:
                continue
            if not isinstance(guardians, list):
                raise InvalidResponseError("Invalid guardian list.")
            for guardian in guardians:
                if not isinstance(guardian, dict):
                    raise InvalidResponseError("Invalid guardian.")
                yield guardian

    @staticmethod
    def _match_person(person: JSONDict, match_str: str) -> bool:
        """Return True if `match_str` matches any of the person's identifiers.

        Used internally by `get_person` to scan group members and guardians.
        See `get_person` for the list of accepted identifier forms.

        Parameters
        ----------
        person : JSONDict
            A member or guardian dict from a group's `members` list.
        match_str : str
            The identifier to test against.

        Returns
        -------
        bool
            True on first matching identifier; False otherwise.
        """
        if not isinstance(match_str, str) or not match_str.strip():
            return False
        profile = person.get("profile")
        first = person.get("firstName")
        last = person.get("lastName")
        return (
            person.get("id") == match_str
            or person.get("email") == match_str
            or (isinstance(profile, dict) and profile.get("id") == match_str)
            or (
                isinstance(first, str)
                and isinstance(last, str)
                and first + " " + last == match_str
            )
        )

    async def _chat_recipient(self, user: str, group_uid: str) -> str:
        """Resolve one distinct profile in the requested group before sending."""
        if not all(isinstance(key, str) and key.strip() for key in (user, group_uid)):
            raise ValueError("A recipient and group identifier are required.")
        if not self.groups:
            await self.get_groups()
        groups = [g for g in self.groups or [] if g.get("id") == group_uid]
        if not groups:
            raise KeyError("Group not found.")
        if len(groups) != 1:
            raise InvalidResponseError("Duplicate group identifier.")

        recipient = None
        for person in self._group_people(groups[0]):
            if not self._match_person(person, user):
                continue
            profile = person.get("profile")
            uid = profile.get("id") if isinstance(profile, dict) else None
            if not isinstance(uid, str) or not uid.strip():
                raise InvalidResponseError("Missing recipient profile identifier.")
            if recipient is not None and recipient != uid:
                raise ValueError("Ambiguous chat recipient. Specify a unique ID.")
            recipient = uid
        if recipient is None:
            raise KeyError("Recipient not found in group.")
        return recipient

    @_SpondBase.require_authentication
    async def _fetch_filtered_list(
        self, url: str, params: dict[str, str]
    ) -> list[JSONDict] | None:
        """Authenticate only after the caller has validated the filters."""
        return await self._bearer_request("get", url, reader=read_list, params=params)

    async def get_posts(
        self,
        group_id: str | None = None,
        max_posts: int = 20,
        include_comments: bool = True,
    ) -> list[JSONDict] | None:
        """
        Retrieve posts from group walls.

        Posts are announcements/messages posted to group walls, as opposed to
        chat messages or events.

        Parameters
        ----------
        group_id : str, optional
            Filter by group. Uses `groupId` API parameter.
        max_posts : int, optional
            Positive integer limit on the number of posts returned.
            For performance reasons, defaults to 20.
            Uses `max` API parameter.
        include_comments : bool, optional
            Include comments on posts.
            Defaults to True.
            Uses `includeComments` API parameter.

        Returns
        -------
        list[JSONDict] or None
            A list of posts, each represented as a dictionary, or None if no
            posts are available.

        Raises
        ------
        ValueError
            A filter or limit is invalid, or the request fails.
        InvalidResponseError
            The response contains more than `max_posts` posts.
        """
        _require_bool("include_comments", include_comments)
        url = f"{self.api_url}posts/"
        params: dict[str, str] = {
            "type": "PLAIN",
            "max": _list_limit("max_posts", max_posts),
            "includeComments": str(include_comments).lower(),
        }
        params.update(_group_filters(group_id))

        data = await self._fetch_filtered_list(url, params)
        _check_list_size(data, max_posts)
        self.posts = data
        return data

    async def get_messages(self, max_chats: int = 100) -> list[JSONDict] | None:
        """Retrieve recent chats (one-to-one and group conversations).

        "Chats" here refers to the in-app direct/group messaging feature, not
        comments on events or posts. Uses Spond's separate chat-server host
        and chat token (handled internally by `_login_chat`).

        The full response is cached on `self.messages`.

        Parameters
        ----------
        max_chats : int, optional
            Positive integer limit on the number of chats. Defaults to 100.
            Uses the `max` API parameter.

        Returns
        -------
        list[JSONDict] or None
            A list of chat objects ordered by most recent activity. `None` if
            the account has no chats.

        Raises
        ------
        ValueError
            The limit is invalid, or the request fails.
        InvalidResponseError
            The response contains more than `max_chats` chats.
        """
        limit = _list_limit("max_chats", max_chats)
        data = await self._fetch_chats(limit)
        _check_list_size(data, max_chats)
        self.messages = data
        return data

    @_SpondBase.require_authentication
    async def _fetch_chats(self, limit: str) -> list[JSONDict] | None:
        return await self._chat_request(
            "get", "/chats/", read_list, params={"max": limit}
        )

    async def _post_message(self, data: JSONDict) -> JSONDict:
        return await self._chat_request("post", "/messages", read_object, json=data)

    @_SpondBase.require_authentication
    async def _continue_chat(self, chat_id: str, text: str) -> JSONDict:
        """Append a text message to an existing chat thread.

        Internal helper used by `send_message` when called with `chat_id`.
        Performs the lazy chat-server login (`_login_chat`) on first use.

        Parameters
        ----------
        chat_id : str
            Identifier of the existing chat to continue.
        text : str
            Message body to send.

        Returns
        -------
        JSONDict
            The Spond API response for the send operation.
        """
        data = {"chatId": chat_id, "text": text, "type": "TEXT"}
        return await self._post_message(data)

    @_SpondBase.require_authentication
    async def send_message(
        self,
        text: str,
        user: str | None = None,
        group_uid: str | None = None,
        chat_id: str | None = None,
    ) -> JSONDict:
        """Send a chat message, either continuing an existing thread or
        starting a new one.

        Two calling patterns:

        - **Continue an existing chat**: pass `chat_id` (the recipient and
          group context are inferred from the existing thread). `user` and
          `group_uid` are ignored.
        - **Start a new chat**: pass both `user` (the recipient) and
          `group_uid` (the group context the chat belongs to). The identifier
          must resolve to one distinct profile within that group.

        Parameters
        ----------
        text : str
            Message body to send.
        user : str, optional
            Recipient identifier when starting a new chat. Accepts the same
            forms as `get_person()`: member id, email, full name, or
            profile id. Required when `chat_id` is not given.
        group_uid : str, optional
            UID of the group that scopes the new chat. Required when `chat_id`
            is not given.
        chat_id : str, optional
            Identifier of an existing chat to continue. When provided,
            `user` and `group_uid` are not consulted.

        Returns
        -------
        JSONDict
            The Spond API response for the send operation.

        Raises
        ------
        ValueError
            Missing or ambiguous recipient, missing group identifier, or
            unusable membership data.
        KeyError
            The group or recipient was not found in the selected scope.
        """
        if chat_id is not None:
            return await self._continue_chat(chat_id, text)
        if group_uid is None or user is None:
            raise ValueError(
                "send_message requires either chat_id (to continue an existing "
                "chat) or both user and group_uid (to start a new one)."
            )

        user_uid = await self._chat_recipient(user, group_uid)
        data = {
            "text": text,
            "type": "TEXT",
            "recipient": user_uid,
            "groupId": group_uid,
        }
        return await self._post_message(data)

    async def get_events(
        self,
        group_id: str | None = None,
        subgroup_id: str | None = None,
        include_scheduled: bool = False,
        include_hidden: bool = False,
        max_end: datetime | date | None = None,
        min_end: datetime | date | None = None,
        max_start: datetime | date | None = None,
        min_start: datetime | date | None = None,
        max_events: int = 100,
    ) -> list[JSONDict] | None:
        """Retrieve events visible to the authenticated user.

        Filters can narrow by group/subgroup, by start/end timestamp window,
        and by visibility (scheduled, hidden). The full response is cached on
        `self.events`.

        Timezone-aware datetimes are converted to UTC. Naive datetimes
        are interpreted as UTC and dates mean midnight UTC. Fractional
        seconds are truncated to milliseconds. A direct lookup with
        `get_event(uid)` is independent of these filters and the cache.

        Parameters
        ----------
        group_id : str, optional
            Restrict to events belonging to this group. Uses `groupId` API
            parameter.
        subgroup_id : str, optional
            Restrict to events within this subgroup. Uses `subGroupId` API
            parameter.
        include_scheduled : bool, optional
            Include scheduled events (events whose invitations are queued to be
            sent in the future).
            Defaults to False for performance reasons.
            Uses `scheduled` API parameter.
        include_hidden : bool, optional
            Include hidden events.
            Uses `includeHidden` API parameter.
            'includeHidden' filter is only available inside a group.
        max_end : datetime or date, optional
            Only include events which end before or at this datetime.
            Uses `maxEndTimestamp` API parameter; relates to `endTimestamp` event
            attribute.
        min_end : datetime or date, optional
            Only include events which end after or at this datetime.
            Uses `minEndTimestamp` API parameter; relates to `endTimestamp` event
            attribute.
        max_start : datetime or date, optional
            Only include events which start before or at this datetime.
            Uses `maxStartTimestamp` API parameter; relates to `startTimestamp` event
            attribute.
        min_start : datetime or date, optional
            Only include events which start after or at this datetime.
            Uses `minStartTimestamp` API parameter; relates to `startTimestamp` event
            attribute.
        max_events : int, optional
            Positive integer limit on the number of events returned.
            For performance reasons, defaults to 100.
            Uses `max` API parameter.

        Returns
        -------
        list[JSONDict] or None
             A list of events, each represented as a dictionary, or None if no events
             are available.

        Raises
        ------
        ValueError
            A filter or limit is invalid, or the request fails.
        InvalidResponseError
            The response contains more than `max_events` events.
        """
        _require_bool("include_scheduled", include_scheduled)
        _require_bool("include_hidden", include_hidden)
        url = f"{self.api_url}sponds/"
        params = {
            "max": _list_limit("max_events", max_events),
            "scheduled": str(include_scheduled),
        }
        for key, value in (
            ("maxEndTimestamp", max_end),
            ("maxStartTimestamp", max_start),
            ("minEndTimestamp", min_end),
            ("minStartTimestamp", min_start),
        ):
            if value is not None:
                params[key] = _event_timestamp(value)
        params.update(_group_filters(group_id, subgroup_id))
        if include_hidden:
            params["includeHidden"] = "true"

        data = await self._fetch_filtered_list(url, params)
        _check_list_size(data, max_events)
        self.events = data
        return data

    def _event_url(self, uid: str) -> str:
        """Keep the lookup and update KeyError contract for missing IDs."""
        if not isinstance(uid, str) or not uid.strip():
            raise KeyError("Event not found.")
        return f"{self.api_url}sponds/{_path_id(uid)}"

    async def get_event(self, uid: str) -> JSONDict:
        """Look up a single event by its unique id.

        Fetches the event directly from the API, so any event the account can
        see is reachable, including scheduled events and those outside
        `get_events()`'s default `max_events` window. Does not read or update
        `self.events`.

        Parameters
        ----------
        uid : str
            UID of the event.

        Returns
        -------
        JSONDict
            The event's details, with the same shape as elements returned by
            `get_events()`.

        Raises
        ------
        KeyError
            If `uid` is blank or no event with that id exists.
        ValueError
            If the ID is a dot segment or the API returns any other error.
        """
        return await self._get_entity(self._EVENT, uid)

    async def update_event(self, uid: str, updates: JSONDict) -> JSONDict:
        """Update an existing event by merging changes into the current state.

        The client copies the requested changes, fetches the current event
        and merges the writable fields. It sends the result to `sponds/{uid}`.
        Overlapping updates to the same event on this client run in order.
        Other clients can still change the event between the read and write.

        Parameters
        ----------
        uid : str
            UID of the event to update.
        updates : JSONDict
            Mapping of keys to new values. Only keys present in
            `_EVENT_TEMPLATE` are honoured. A value of `None` leaves the
            existing field unchanged. An explicit event ID must match
            `uid`. The following call changes the description alone.

            ```python
            await s.update_event(uid, {"description": "New description"})
            ```

        Returns
        -------
        JSONDict
            The updated event returned by the server.

        Raises
        ------
        KeyError
            The event ID is missing or the event was not found.
        ValueError
            The target is a dot segment or the supplied ID conflicts with it.
        InvalidResponseError
            The server returned an unexpected event. If this occurs after
            the POST, check the event before submitting another update.
        """
        url = self._event_url(uid)
        supplied_id = updates.get("id")
        if supplied_id is not None and supplied_id != uid:
            raise ValueError("Event update ID must match the target.")

        # Snapshot nested values before waiting for another update or login.
        changes = {
            key: deepcopy(updates[key])
            for key in self._EVENT_TEMPLATE
            if key != "id" and updates.get(key) is not None
        }
        changes["id"] = uid
        # Keep the lock alive while holding or waiting for it. Once idle, the
        # registry need not retain the ID. The GET must be inside the lock.
        lock = self._event_update_locks.setdefault(uid, asyncio.Lock())
        async with lock:
            event = await self._fetch_event_by_uid(uid, url)
            base_event = deepcopy(self._EVENT_TEMPLATE)
            for key in base_event:
                if key in changes:
                    base_event[key] = changes[key]
                elif event.get(key) is not None:
                    base_event[key] = deepcopy(event[key])

            result = await self._bearer_request("post", url, json=base_event)
            if result.get("id") != uid:
                raise InvalidResponseError(
                    "Event update unconfirmed. Check the event before retrying."
                )
            return result

    async def get_event_attendance_xlsx(self, uid: str) -> bytes:
        """Download the attendance report for an event as XLSX bytes.

        Thin wrapper around Spond's own "Export attendance history" feature
        in the web UI. The columns and format are determined by Spond, not by
        this library — for example, the export does not include member ids.
        For a customisable CSV alternative built from `get_event()` data,
        see `examples/attendance.py`.

        Parameters
        ----------
        uid : str
            UID of the event whose attendance report to fetch.

        Returns
        -------
        bytes
            Raw XLSX file contents. Typically written directly to disk:

            ```python
            import pathlib

            data = await s.get_event_attendance_xlsx(uid)
            pathlib.Path("attendance.xlsx").write_bytes(data)
            ```
        """
        url = f"{self.api_url}sponds/{_path_id(uid)}/export"
        return await self._fetch_export(url)

    @_SpondBase.require_authentication
    async def _fetch_export(self, url: str) -> bytes:
        async def _read_export(r) -> bytes:
            if r.content_type in ("application/json", "text/html", "text/plain"):
                raise InvalidResponseError("Unexpected attendance export format.")
            data = await r.read()
            if not data:
                raise InvalidResponseError("Empty attendance export.")
            return data

        return await self._bearer_request("get", url, reader=_read_export)

    async def change_response(self, uid: str, user: str, payload: JSONDict) -> JSONDict:
        """Update a single member's response (accept/decline) for an event.

        Useful for managing attendance on someone else's behalf (e.g. a coach
        accepting on behalf of a player who can't reach the app). The caller
        must have permission on the event.

        Parameters
        ----------
        uid : str
            UID of the event.
        user : str
            UID of the member whose response to change. Note: this is the
            *member's* id (as seen in `group["members"][i]["id"]`), not the
            authenticated user's id.
        payload : JSONDict
            The response body. Common shapes:

            - `{"accepted": "true"}` — accept the invitation
            - `{"accepted": "false"}` — decline (Spond may also accept a
              `"declineMessage"` field with a reason)

        Returns
        -------
        JSONDict
            The event's `responses` object with the updated id lists
            (`acceptedIds`, `declinedIds`, `unansweredIds`, etc.).
        """
        url = f"{self.api_url}sponds/{_path_id(uid)}/responses/{_path_id(user)}"
        return await self._put_response(url, payload)

    @_SpondBase.require_authentication
    async def _put_response(self, url: str, payload: JSONDict) -> JSONDict:
        return await self._bearer_request("put", url, json=payload)

    async def _get_entity(self, entity_type: str, uid: str) -> JSONDict:
        """Internal lookup helper shared by `get_event` and `get_group`.

        Events are fetched directly by uid. Groups are looked up in
        `self.groups`, triggering a fetch via `get_groups()` if the cache is
        empty, then linearly scanned for a matching `id`. Raises `KeyError`
        cleanly (rather than `TypeError`) when the cache remains empty after
        the fetch attempt — `get_groups()` may legitimately return `None` if
        the account has no groups available.

        Parameters
        ----------
        entity_type : str
            One of `self._EVENT` (`"event"`) or `self._GROUP` (`"group"`).
        uid : str
            UID of the entity to find.

        Returns
        -------
        JSONDict
            The matching entity dict.

        Raises
        ------
        KeyError
            No entity with that id was found.
        ValueError
            The event fetch failed with a non-404 API error.
        NotImplementedError
            `entity_type` is something other than `"event"` or `"group"`.
        """
        if entity_type == self._EVENT:
            # Direct fetch by uid, so this is not constrained by
            # `get_events()`'s default `max_events` cap or its
            # `include_scheduled=False` filter.
            return await self._fetch_event_by_uid(uid, self._event_url(uid))
        if entity_type == self._GROUP:
            if not self.groups:
                await self.get_groups()
            entities = self.groups
        else:
            errmsg = f"Entity type '{entity_type}' is not supported."
            raise NotImplementedError(errmsg)

        errmsg = "Group not found."
        if not entities:
            raise KeyError(errmsg)

        for entity in entities:
            if entity["id"] == uid:
                return entity
        raise KeyError(errmsg)

    @_SpondBase.require_authentication
    async def _fetch_event_by_uid(self, uid: str, url: str) -> JSONDict:
        """Fetch a single event from the singular endpoint.

        `includeComments=true` makes the response shape match a list-endpoint
        element (the singular endpoint otherwise omits the `comments` field).
        """
        params = {"includeComments": "true"}
        try:
            event = await self._bearer_request("get", url, params=params)
        except SpondHTTPError as error:
            if error.status == 404:
                raise KeyError("Event not found.") from None
            raise
        if event.get("id") != uid:
            raise InvalidResponseError("Unexpected event identifier.")
        return event
