"""Unofficial Python SDK for the Spond API.

The main entry point is `spond.spond.Spond` for general account/event/group/
messaging access, and `spond.club.SpondClub` for the Spond Club finance API.
"""

from typing import Any, TypeAlias

JSONDict: TypeAlias = dict[str, Any]
"""Simple alias for type hinting `dict`s that can be passed to/from JSON-handling functions."""


class AuthenticationError(Exception):
    """Raised when login to the Spond API fails.

    Typical causes:

    - Incorrect username/password.
    - 2FA enabled on the account (the library does not currently support
      Spond's TOTP flow).
    - The account has hit Spond's login rate limit (`outOfLoginAttempts`).
    - The Spond login API has changed shape and the response no longer
      contains an `accessToken`.

    The exception message includes the HTTP status and, when recognised,
    a fixed diagnostic code. Arbitrary response text and other fields
    are omitted to avoid leaking credentials or personal information.
    """

    pass


class UnauthorizedError(AuthenticationError, ValueError):
    """A protected request returned HTTP 401.

    Also a ValueError for callers that handle HTTP status errors that way.
    The rejected response body is never included in this error.
    """


class SpondHTTPError(ValueError):
    """Unsuccessful API response with a numeric status and optional delay."""

    def __init__(self, status: int, retry_after: int | None = None) -> None:
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"Request failed (HTTP {status}).")


class LoginHTTPError(SpondHTTPError, AuthenticationError):
    """Login returned HTTP 408, 5xx or 429 without an explicit lockout.

    Catch this before AuthenticationError to distinguish an HTTP failure
    from a rejected login. The SDK never repeats this request automatically.
    """


class InvalidResponseError(ValueError):
    """A successful response could not be used as the expected data type."""
