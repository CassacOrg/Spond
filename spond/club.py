"""Client for the Spond Club finance API.

Spond Club is the paid administration tier sold to clubs/teams alongside the
free consumer app. It exposes a separate API (`api.spond.com/club/v1/`) for
finance-flavoured data such as transactions/payments. Use the `SpondClub`
class for this API and `spond.spond.Spond` for everything else.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from .base import _SpondBase

if TYPE_CHECKING:
    from . import JSONDict


class SpondClub(_SpondBase):
    """Async client for the Spond Club finance API.

    Authentication is shared with the consumer API — the same email/password
    credentials work, but the user must belong to at least one Spond Club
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

    @_SpondBase.require_authentication
    async def get_transactions(
        self, club_id: str, skip: int | None = None, max_items: int = 100
    ) -> list[JSONDict]:
        """Retrieve transactions/payments for a Spond Club.

        Spond's transactions endpoint returns at most 25 records per request,
        so this method paginates internally (by advancing `skip`) until
        either `max_items` is reached or the server returns an empty page.

        Each call fetches its own result. `self.transactions` holds the last
        successful result, regardless of club. Failed calls do not replace it.

        Each transaction dict typically includes at least `id`, `paidAt`,
        `paymentName`, and `paidByName`. See `examples/transactions.py` for
        a usage example.

        Parameters
        ----------
        club_id : str
            Identifier for the club. Note that this is **different** from the
            `groupId` used elsewhere in the Spond API — find it in the URL
            of the Spond Club web UI.
        skip : int, optional
            Pagination cursor (number of records to skip). Normally left as
            `None`; the method advances it between requests.
        max_items : int, optional
            Stop fetching once at least this many transactions are
            accumulated. Defaults to 100. The final list may be slightly
            longer than `max_items` since the server returns pages of 25.

        Returns
        -------
        list[JSONDict]
            Transactions retrieved by this call. Empty list if the club has
            no transactions.
        Raises
        ------
        ValueError
            A page returned a non-200 status or an unexpected JSON shape.
        """
        transactions: list[JSONDict] = []
        url = f"{self.api_url}transactions"
        generation = self._login_generation

        while True:
            params = None if skip is None else {"skip": skip}
            async with self._bearer_request(
                "get",
                url,
                extra_headers={"X-Spond-Clubid": club_id},
                params=params,
                retry=generation == self._login_generation,
            ) as r:
                if r.status != 200:
                    raise ValueError(
                        f"Transaction request failed with status {r.status}"
                    )
                page = await r.json()

            if not isinstance(page, list) or any(
                not isinstance(row, dict) for row in page
            ):
                raise ValueError("Expected a list of transactions")
            if not page:
                break

            transactions.extend(page)
            if len(transactions) >= max_items:
                break
            skip = (skip or 0) + len(page)

        self.transactions = transactions
        return transactions
