from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import class_row

from .config import DatabaseConfig
from .schemas import Order, OrderCreate


class DatabaseUnavailable(Exception):
    pass


class DatabaseFailure(Exception):
    pass


_UNAVAILABLE_SQLSTATES = {
    "53300",  # too_many_connections
    "57014",  # query_canceled, including statement_timeout
    "57P01",  # admin_shutdown
    "57P02",  # crash_shutdown
    "57P03",  # cannot_connect_now
    "57P05",  # idle_session_timeout
}


class OrderRepository:
    def __init__(self, config: DatabaseConfig) -> None:
        self.config = config

    def _connect(self) -> psycopg.Connection:
        if not self.config.password:
            raise DatabaseUnavailable
        return psycopg.connect(
            host=self.config.host,
            port=self.config.port,
            dbname=self.config.name,
            user=self.config.user,
            password=self.config.password,
            connect_timeout=self.config.connect_timeout,
            options=f"-c statement_timeout={self.config.statement_timeout_ms}ms",
        )

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection]:
        try:
            with self._connect() as conn:
                yield conn
        except psycopg.Error as exc:
            sqlstate = exc.sqlstate
            if sqlstate is None:
                # Client-side connection failures can have no server SQLSTATE.
                unavailable = isinstance(exc, psycopg.OperationalError)
            else:
                unavailable = sqlstate.startswith("08") or sqlstate in _UNAVAILABLE_SQLSTATES
            if unavailable:
                raise DatabaseUnavailable from exc
            raise DatabaseFailure from exc

    def check_connection(self) -> None:
        with self._transaction() as conn:
            conn.execute("SELECT 1")

    def insert(self, order: OrderCreate) -> Order:
        with self._transaction() as conn, conn.cursor(row_factory=class_row(Order)) as cursor:
            cursor.execute(
                """
                INSERT INTO orders (id, sku, quantity)
                VALUES (%s, %s, %s)
                RETURNING id, sku, quantity, status, created_at
                """,
                (uuid4(), order.sku, order.quantity),
            )
            created = cursor.fetchone()
            if created is None:
                raise DatabaseFailure
        return created

    def get(self, order_id: UUID) -> Order | None:
        with self._transaction() as conn, conn.cursor(row_factory=class_row(Order)) as cursor:
            cursor.execute(
                "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = %s",
                (order_id,),
            )
            return cursor.fetchone()
