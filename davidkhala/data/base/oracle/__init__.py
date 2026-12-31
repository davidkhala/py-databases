from __future__ import annotations

from typing import Any

import oracledb

from davidkhala.data.base import Connectable


class Oracle(Connectable):
    """Thin oracledb connection wrapper compatible with Connectable."""

    def __init__(
        self,
        host: str,
        port: int,
        service: str,
        user: str,
        password: str,
        *,
        sysdba: bool = False,
    ):
        super().__init__()
        self.host = host
        self.port = port
        self.service = service
        self.user = user
        self.password = password
        self.sysdba = sysdba
        self.connection: oracledb.Connection

    @property
    def dsn(self) -> str:
        return f"{self.host}:{self.port}/{self.service}"

    def connect(self) -> bool:
        try:
            kwargs = {
                "user": self.user,
                "password": self.password,
                "dsn": self.dsn,
            }
            if self.sysdba:
                kwargs["mode"] = oracledb.AUTH_MODE_SYSDBA
            self.connection = oracledb.connect(**kwargs)
            return True
        except Exception:
            self.connection = None
            return False

    def cursor(self) -> oracledb.Cursor:
        return self.connection.cursor()

    def commit(self):
        self.connection.commit()

    def run(
        self,
        sql: str,
        params: dict[str, Any] | list[Any] | tuple[Any, ...] | None,
        fetch: bool,
    ) -> list[tuple[Any, ...]] | None:
        cur = self.cursor()
        try:
            cur.execute(sql, params)
            if fetch:
                return cur.fetchall()
        finally:
            cur.close()

    def execute(
        self,
        sql: str,
        params: dict[str, Any] | list[Any] | tuple[Any, ...] | None = None,
    ):
        self.run(sql, params, fetch=False)

    def query(
        self,
        sql: str,
        params: dict[str, Any] | list[Any] | tuple[Any, ...] | None = None,
    ) -> list[tuple[Any, ...]]:
        return self.run(sql, params, fetch=True)

