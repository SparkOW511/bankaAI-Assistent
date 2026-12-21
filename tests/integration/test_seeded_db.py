from decimal import Decimal

import psycopg
import pytest

from data.generator import generate
from tests.integration.conftest import AS_OF


def scalar(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return next(iter(cur.fetchone().values()))


def test_row_counts_match_generator(conn, seeded_db):
    ds = generate(seed=42, as_of=AS_OF)
    assert scalar(conn, "SELECT count(*) FROM accounts") == len(ds.accounts) == 2
    assert scalar(conn, "SELECT count(*) FROM counterparties") == len(ds.counterparties)
    assert scalar(conn, "SELECT count(*) FROM transactions") == len(ds.transactions)
    assert seeded_db["transactions"] == len(ds.transactions)


def test_balances_view_matches_generator(conn):
    ds = generate(seed=42, as_of=AS_OF)
    with conn.cursor() as cur:
        cur.execute("SELECT account_id, balance FROM account_balances")
        db = {r["account_id"]: r["balance"] for r in cur.fetchall()}
    for a in ds.accounts:
        expected = a.opening_balance + sum(
            (t.amount for t in ds.transactions if t.account_id == a.id), Decimal(0)
        )
        assert db[a.id] == expected


def test_reseed_is_idempotent(test_db_url, seeded_db):
    from data.seed import seed

    assert seed(test_db_url, seed=42, as_of=AS_OF) == seeded_db


def test_sign_constraint_rejects_positive_spending(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO transactions (account_id, booked_at, amount, category, channel,"
            " description) VALUES ('acc_main', now(), 10, 'groceries', 'card', 'x')"
        )


def test_counterparty_iban_format_enforced(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO counterparties (name, iban) VALUES ('X', 'not-an-iban')")
