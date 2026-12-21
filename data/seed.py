"""Reset the `bank` schema and load synthetic data.

uv run seed-db [--seed 42] [--as-of 2026-12-20 | --today] [--database-url postgresql://...]
"""

import argparse
import sys
from datetime import date, datetime

import psycopg

from data.generator import DEFAULT_AS_OF, TZ, Dataset, generate
from shared.db import connect, reset_schema


def load(conn: psycopg.Connection, ds: Dataset) -> dict[str, int]:
    """Insert a generated dataset into an empty `bank` schema. Returns row counts."""
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO accounts (id, iban, name, owner_name, currency, opening_balance, opened_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (a.id, a.iban, a.name, a.owner_name, a.currency, a.opening_balance, a.opened_at)
                for a in ds.accounts
            ],
        )

        cp_ids: dict[str, int] = {}
        for cp in ds.counterparties:
            cur.execute(
                """
                INSERT INTO counterparties (name, iban, default_category, is_merchant)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (cp.name, cp.iban, cp.default_category, cp.is_merchant),
            )
            cp_ids[cp.key] = cur.fetchone()["id"]

        cur.executemany(
            """
            INSERT INTO transactions
                (account_id, counterparty_id, booked_at, amount, currency, category, channel,
                 description)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    t.account_id,
                    cp_ids[t.counterparty_key],
                    t.booked_at,
                    t.amount,
                    t.currency,
                    t.category,
                    t.channel,
                    t.description,
                )
                for t in ds.transactions
            ],
        )

    return {
        "accounts": len(ds.accounts),
        "counterparties": len(ds.counterparties),
        "transactions": len(ds.transactions),
    }


def seed(database_url: str | None = None, *, seed: int = 42, as_of: date = DEFAULT_AS_OF) -> dict:
    ds = generate(seed=seed, as_of=as_of)
    with connect(database_url) as conn:  # commits on clean exit, rolls back on error
        reset_schema(conn)
        return load(conn, ds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--seed", type=int, default=42, help="RNG seed (default: 42)")
    window = parser.add_mutually_exclusive_group()
    window.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=DEFAULT_AS_OF,
        help=f"last day of the 90-day window (default: {DEFAULT_AS_OF}, for reproducible evals)",
    )
    window.add_argument(
        "--today", action="store_true", help="anchor the window at today's date instead"
    )
    parser.add_argument("--database-url", default=None, help="overrides DATABASE_URL")
    args = parser.parse_args(argv)
    as_of = datetime.now(TZ).date() if args.today else args.as_of

    try:
        counts = seed(args.database_url, seed=args.seed, as_of=as_of)
    except psycopg.OperationalError as exc:
        print(f"Could not connect to Postgres. Is `docker compose up` running?\n{exc}",
              file=sys.stderr)  # fmt: skip
        return 1

    print("Seeded bank schema: " + ", ".join(f"{n} {k}" for k, n in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
