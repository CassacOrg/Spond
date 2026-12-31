import argparse
import asyncio
import csv
from pathlib import Path

from config import club_id, password, username

from spond.club import SpondClub

EXPORT_DIRPATH = Path("./exports")

parser = argparse.ArgumentParser(
    description="Creates an transactions.csv to keep track of payments accessible on Spond Club"
)
parser.add_argument(
    "-m",
    "--max",
    help="Positive transaction threshold (the final page is returned in full)",
    type=int,
    dest="max",
    default=1000,
)

args = parser.parse_args()
if args.max < 1:
    parser.error("--max must be a positive integer")


async def main() -> None:
    async with SpondClub(username=username, password=password) as s:
        transactions = await s.get_transactions(club_id=club_id, max_items=args.max)

    if not transactions:
        print("No transactions found.")
        return

    EXPORT_DIRPATH.mkdir(exist_ok=True)
    csv_filepath = EXPORT_DIRPATH / "transactions.csv"
    header = transactions[0].keys()

    with csv_filepath.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=header)
        writer.writeheader()
        for t in transactions:
            writer.writerow(t)

    print(f"Collected {len(transactions)} transactions. Written to {csv_filepath}")


if __name__ == "__main__":
    asyncio.run(main())
