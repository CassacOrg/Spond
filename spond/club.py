"""Client for the Spond Club finance API.

Spond Club is the paid administration tier sold to clubs/teams alongside the
free consumer app. It exposes a separate API (`api.spond.com/club/v1/`) for
finance-flavoured data such as transactions/payments. Use the `SpondClub`
class for this API and `spond.spond.Spond` for everything else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from . import InvalidResponseError, SpondHTTPError
from ._http import ReadRetries, read_list
from .base import _SpondBase

if TYPE_CHECKING:
    from . import JSONDict


class SpondClub(_SpondBase):
    """Async client for the Spond Club finance API.

    Club uses its own login endpoint and bearer token with the same account
    credentials. The user must belong to at least one Spond Club
    organisation and the `club_id` passed to each method must be one they
    have access to. The `club_id` here is distinct from the consumer-API
    `groupId`.

    Example
    -------
    ```python
    import asyncio
    from spond import club

    async def main():
        async with club.SpondClub("me@example.invalid", "secret") as sc:
            txs = await sc.get_transactions(club_id="ABCD1234...", max_items=50)
            for t in txs:
                print(t["paidAt"], t["paymentName"], t["paidByName"])

    asyncio.run(main())
    ```
    """

    _API_BASE_URL: ClassVar = "https://api.spond.com/club/v1/"

    _LOGIN_PATH: ClassVar[str] = "login"
    _TOKEN_PATH: ClassVar[tuple[str, ...]] = ("loginToken",)

    def __init__(self, username: str, password: str) -> None:
        """Construct a Spond Club client.

        Parameters
        ----------
        username : str
            Spond account email. Same credentials as the consumer API; the
            account must have access to at least one Spond Club organisation
            for the API calls to return data.
        password : str
            Spond account password.
        """
        super().__init__(username, password, self._API_BASE_URL)
        self.transactions: list[JSONDict] | None = None

    async def get_transactions(
        self, club_id: str, skip: int | None = None, max_items: int = 100
    ) -> list[JSONDict]:
        """Retrieve transactions/payments for a Spond Club.

        Spond's transactions endpoint returns at most 25 records per request,
        so this method paginates internally (by advancing `skip`) until
        either `max_items` is reached or the server returns an empty page.

        Each call fetches its own result. `self.transactions` holds the last
        successful result, regardless of club. Failed calls do not replace it.

        Every row must have an integer or nonblank string `id` unique within
        this call. Overlapping pages can indicate that offsets have shifted.
        Check the full page, including rows beyond the requested threshold.
        See `examples/transactions.py` for a usage example.

        Parameters
        ----------
        club_id : str
            Identifier for the club. Note that this is **different** from the
            `groupId` used elsewhere in the Spond API — find it in the URL
            of the Spond Club web UI.
        skip : int, optional
            Pagination cursor (number of records to skip). Must be a
            non-negative integer when supplied. Normally left as
            `None`; the method advances it between requests.
        max_items : int, optional
            Stop fetching once at least this many transactions are
            accumulated. Must be a positive integer. Defaults to 100.
            The final list may be slightly longer than `max_items` since the
            server returns pages of 25.

        Returns
        -------
        list[JSONDict]
            Transactions retrieved by this call. Empty list if the club has
            no transactions.
        Raises
        ------
        ValueError
            Invalid pagination arguments are rejected before login. A page
            with a non-200 status or unexpected JSON shape also raises this error.
        InvalidResponseError
            A transaction ID is missing, invalid or repeated.
        """
        if skip is not None and (type(skip) is not int or skip < 0):
            raise ValueError("skip must be a non-negative integer or None.")
        if type(max_items) is not int or max_items < 1:
            raise ValueError("max_items must be a positive integer.")
        return await self._fetch_transactions(club_id, skip, max_items)

    @_SpondBase.require_authentication
    async def _fetch_transactions(
        self, club_id: str, skip: int | None, max_items: int
    ) -> list[JSONDict]:
        transactions: list[JSONDict] = []
        seen_ids: set[str | int] = set()
        url = f"{self.api_url}transactions"
        generation = self._login_generation
        retries = ReadRetries(self.max_read_retries)

        async def _read_page(r):
            if r.status != 200:
                raise SpondHTTPError(r.status)
            return await read_list(r, transactions=True)

        while True:
            params = None if skip is None else {"skip": skip}
            page = await self._bearer_request(
                "get",
                url,
                extra_headers={"X-Spond-Clubid": club_id},
                params=params,
                retry=generation == self._login_generation,
                reader=_read_page,
                retries=retries,
            )

            if not page:
                break

            for row in page:
                uid = row.get("id")
                if type(uid) is not int and not (isinstance(uid, str) and uid.strip()):
                    raise InvalidResponseError("Invalid transaction identifier.")
                if uid in seen_ids:
                    raise InvalidResponseError("Duplicate transaction identifier.")
                seen_ids.add(uid)

            transactions.extend(page)
            if len(transactions) >= max_items:
                break
            skip = (skip or 0) + len(page)

        self.transactions = transactions
        return transactions
