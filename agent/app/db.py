import psycopg
from psycopg.rows import dict_row

from .config import DATABASE_URL


def get_conn():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True)


def q(sql: str, params=None) -> list[dict]:
    with get_conn() as conn:
        return conn.execute(sql, params or ()).fetchall()


def q1(sql: str, params=None) -> dict | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def x(sql: str, params=None) -> None:
    """Execute a statement that returns no rows (DDL, plain UPDATE/DELETE)."""
    with get_conn() as conn:
        conn.execute(sql, params or ())
