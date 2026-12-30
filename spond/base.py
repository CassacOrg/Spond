"""Shared base class for Spond API clients.

`_SpondBase` is the abstract parent of both `spond.spond.Spond` (consumer API)
and `spond.club.SpondClub` (Spond Club finance API). It owns the credentials,
the underlying aiohttp `ClientSession`, the access token, and the lazy login
flow used by the `require_authentication` decorator.

Not intended to be instantiated directly — use a subclass.
"""

import asyncio
import functools
import math
from abc import ABC
from collections.abc import Callable
from typing import ClassVar, Self

import aiohttp

from spond import AuthenticationError, LoginHTTPError, UnauthorizedError
from spond._http import (
    DisconnectedError,
    ReadRetries,
    TransientHTTPError,
    read_object,
    request,
    response_delay,
)

# Only known, fixed diagnostic codes may appear in login errors.
_SAFE_LOGIN_ERROR_CODES = ("twoFactorRequired", "outOfLoginAttempts")


def _is_login_lockout(result: object) -> bool:
    if not isinstance(result, dict):
        return False
    return result.get("errorKey") == "outOfLoginAttempts" or any(
        result.get(key) in (1002, "1002") for key in ("errorCode", "code")
    )


class _SharedLogin:
    """Share one in-flight handshake until its last waiter leaves."""

    def __init__(self) -> None:
        self.task: asyncio.Task[None] | None = None
        self.waiters = 0

    async def cancel(self) -> None:
        task = self.task
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def run(self, login: Callable) -> None:
        task = self.task
        if task is None or task.done():
            task = asyncio.create_task(login())
            self.task = task
            self.waiters = 0

        self.waiters += 1
        try:
            await asyncio.shield(task)
        finally:
            # A retry may already have started after a transport failure.
            if self.task is task:
                self.waiters -= 1
                if not self.waiters:
                    self.task = None
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


class _SpondBase(ABC):
    """Abstract base for Spond API clients.

    Subclasses provide the API base URL via the third constructor argument
    and inherit lazy authentication, the `auth_headers` property, the
    `require_authentication` decorator, and the `login()` flow.
    """

    _LOGIN_PATH: ClassVar[str] = "auth2/login"
    _TOKEN_PATH: ClassVar[tuple[str, ...]] = ("accessToken", "token")

    def __init__(self, username: str, password: str, api_url: str) -> None:
        """Initialise credentials and open the aiohttp session.

        Parameters
        ----------
        username : str
            Spond account email address.
        password : str
            Spond account password.
        api_url : str
            Base URL for the API family this client targets (consumer or
            club). Must end with a trailing slash so relative paths can be
            concatenated.
        """
        self.username = username
        self.password = password
        self.api_url = api_url
        self.clientsession = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar())
        self.token = None
        self._bearer_login = _SharedLogin()
        self._login_generation = 0
        self._reauthenticate_on_401 = False
        self._request_timeout: float | None = None
        self._max_read_retries = 0

    @property
    def reauthenticate_on_401(self) -> bool:
        """Allow one automatic login retry on a rejected bearer GET."""
        return self._reauthenticate_on_401

    @reauthenticate_on_401.setter
    def reauthenticate_on_401(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("reauthenticate_on_401 must be True or False.")
        self._reauthenticate_on_401 = enabled

    @property
    def request_timeout(self) -> float | None:
        """Optional additional deadline in seconds per HTTP attempt."""
        return self._request_timeout

    @request_timeout.setter
    def request_timeout(self, seconds: float | None) -> None:
        if seconds is not None and (
            type(seconds) not in (int, float)
            or not 0 < seconds <= 86400
            or not math.isfinite(seconds)
        ):
            raise ValueError("request_timeout must be in (0, 86400] or None.")
        self._request_timeout = seconds

    @property
    def max_read_retries(self) -> int:
        """Number of extra transient read attempts, from zero to three."""
        return self._max_read_retries

    @max_read_retries.setter
    def max_read_retries(self, count: int) -> None:
        if type(count) is not int or not 0 <= count <= 3:
            raise ValueError("max_read_retries must be an integer from 0 to 3.")
        self._max_read_retries = count

    @property
    def closed(self) -> bool:
        """Whether the underlying HTTP session is closed."""
        return self.clientsession.closed

    async def close(self) -> None:
        """Stop any shared automatic login and close the HTTP session.

        Safe to call repeatedly, including after a rejected automatic login.
        Finish other API requests before closing the client.
        """
        try:
            await self._bearer_login.cancel()
        finally:
            if not self.closed:
                await self.clientsession.close()

    async def __aenter__(self) -> Self:
        """Enter the client context without logging in."""
        if self.closed:
            raise RuntimeError("Session is closed")
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        """Close the client without suppressing the caller's exception."""
        await self.close()

    @property
    def auth_headers(self) -> dict:
        """Headers required for authenticated requests: JSON content-type plus
        a Bearer token from `self.token`."""
        return {
            "content-type": "application/json",
            "Authorization": f"Bearer {self.token}",
        }

    @staticmethod
    def require_authentication(func: Callable):
        """Share one automatic login across concurrent calls on this client.

        Rejected logins close the session. LoginHTTPError leaves it open.
        Calls with an existing token and explicit login() calls are unchanged.
        """

        @functools.wraps(func)
        async def wrapper(self, *args, **kwargs):
            if not self.token:
                await self._ensure_login()
            return await func(self, *args, **kwargs)

        return wrapper

    async def _bearer_request(
        self,
        method,
        url,
        *,
        reader=read_object,
        extra_headers=None,
        retry=True,
        retries=None,
        **kwargs,
    ):
        """Read and release each response before retrying a bearer GET."""
        if method != "get":
            kwargs["allow_redirects"] = False
        can_retry = method == "get" and retry and self.reauthenticate_on_401
        if retries is None:
            retries = ReadRetries(self.max_read_retries)
        while True:
            token = self.token
            generation = self._login_generation
            if not token:
                raise UnauthorizedError("No usable access token (HTTP 401).")
            headers = {**(extra_headers or {}), **self.auth_headers}
            try:
                async with request(
                    self.clientsession,
                    method,
                    url,
                    headers=headers,
                    attempt_timeout=self.request_timeout,
                    **kwargs,
                ) as response:
                    if response.status != 401:
                        return await reader(response)
                    if response.history:
                        raise UnauthorizedError("Redirect target returned HTTP 401.")
            except (TransientHTTPError, TimeoutError, DisconnectedError) as error:
                if method != "get" or self.closed or not await retries.wait(error):
                    raise
                if self.closed:
                    raise
                continue

            # Release the response before login, even with a one-slot connector.
            # A late rejection must not invalidate a more recent login.
            current = generation == self._login_generation
            if current and self.token == token:
                self.token = None
            if not can_retry or self.closed:
                raise UnauthorizedError("Access token rejected (HTTP 401).")
            can_retry = False
            if not self.token:
                task = self._bearer_login.task
                if not current and (not task or task.done()):
                    raise UnauthorizedError("Access token rejected (HTTP 401).")
                await self._ensure_login()

    async def _ensure_login(self) -> None:
        """Wait for the shared login without cancelling another caller's work."""
        await self._bearer_login.run(self._lazy_login)

    async def _lazy_login(self) -> None:
        """Share authentication and session cleanup across concurrent callers."""
        try:
            await self.login()
        except LoginHTTPError:
            # A later caller may try again on this session.
            raise
        except AuthenticationError:
            await self.clientsession.close()
            raise

    async def login(self) -> None:
        """Authenticate against the Spond API and store the access token on
        `self.token`. Called automatically by the `require_authentication`
        decorator; rarely needs to be called explicitly.

        Raises
        ------
        LoginHTTPError
            For HTTP 408, 5xx or 429 without an explicit lockout. The session stays open.
        AuthenticationError
            If login is rejected or the response does not contain a usable token.
        """
        self._login_generation += 1
        self.token = None
        login_url = f"{self.api_url}{self._LOGIN_PATH}"
        data = {"email": self.username, "password": self.password}
        async with request(
            self.clientsession,
            "post",
            login_url,
            login=True,
            attempt_timeout=self.request_timeout,
            json=data,
            allow_redirects=False,
        ) as r:
            status = r.status
            if status == 408 or 500 <= status < 600:
                raise LoginHTTPError(status, response_delay(r))
            try:
                login_result = await r.json()
            except (aiohttp.ContentTypeError, ValueError, RecursionError):
                if status == 429:
                    raise LoginHTTPError(status, response_delay(r)) from None
                raise AuthenticationError(
                    f"Login failed (HTTP {status}). Invalid JSON response."
                ) from None
            if status == 429:
                # An explicit lockout must still stop automatic logins.
                if _is_login_lockout(login_result):
                    raise AuthenticationError(
                        "Login failed (HTTP 429). outOfLoginAttempts"
                    )
                raise LoginHTTPError(status, response_delay(r))
        self.token = self._extract_access_token(login_result, status=status)

    @classmethod
    def _extract_access_token(cls, login_result: object, *, status: int = 200) -> str:
        """Validate the bearer token at the client-specific login response path.

        Core expects `accessToken.token` and Club expects `loginToken`.
        Never fall back to the other client's field.

        Parameters
        ----------
        login_result : object
            Parsed JSON body from the login endpoint.
        status : int
            HTTP status of the login response.

        Returns
        -------
        str
            The bearer-token string.

        Raises
        ------
        AuthenticationError
            The response is malformed or doesn't carry a usable token (e.g.
            wrong credentials, account locked, 2FA required).
        """
        if isinstance(login_result, dict):
            if 200 <= status < 300:
                token = login_result
                for key in cls._TOKEN_PATH:
                    token = token.get(key) if isinstance(token, dict) else None
                if (
                    isinstance(token, str)
                    and token
                    and token.isascii()
                    and token.isprintable()
                    and " " not in token
                ):
                    return token
            code = login_result.get("errorKey")
            if isinstance(code, str) and code in _SAFE_LOGIN_ERROR_CODES:
                raise AuthenticationError(f"Login failed (HTTP {status}). {code}")
        raise AuthenticationError(
            f"Login failed (HTTP {status}). No usable access token."
        )
