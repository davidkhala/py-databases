from __future__ import annotations

from typing import Any

import oracledb

from davidkhala.data.base.__init__ import Connectable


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
    ) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self.service = service
        self.user = user
        self.password = password
        self.sysdba = sysdba
        self.connection: oracledb.Connection | None = None

    @property
    def dsn(self) -> str:
        return f"{self.host}:{self.port}/{self.service}"

    def connect(self) -> bool:
        try:
            kwargs: dict[str, Any] = {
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

    def _require_conn(self) -> oracledb.Connection:
        if self.connection is None:
            raise RuntimeError("Oracle connection is not open. Call connect() first.")
        return self.connection

    def cursor(self) -> oracledb.Cursor:
        return self._require_conn().cursor()

    def commit(self) -> None:
        self._require_conn().commit()

    def execute(self, sql: str, params: dict[str, Any] | list[Any] | tuple[Any, ...] | None = None) -> None:
        cur = self.cursor()
        try:
            if params is None:
                cur.execute(sql)
            else:
                cur.execute(sql, params)
        finally:
            cur.close()

    def query(self, sql: str, params: dict[str, Any] | list[Any] | tuple[Any, ...] | None = None) -> list[tuple[Any, ...]]:
        cur = self.cursor()
        try:
            if params is None:
                cur.execute(sql)
            else:
                cur.execute(sql, params)
            return cur.fetchall()
        finally:
            cur.close()

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None
