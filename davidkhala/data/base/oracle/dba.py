from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from davidkhala.data.base.oracle import Oracle


class DBA:
    """Common Oracle DBA inspection and maintenance helpers."""

    def __init__(self, oracle: Oracle) -> None:
        self._ = oracle

    @property
    def datafile_dir(self) -> str:
        rows = self._.query(
            "SELECT file_name FROM dba_data_files WHERE tablespace_name = 'SYSTEM' AND ROWNUM = 1"
        )
        if not rows:
            raise RuntimeError("Could not locate SYSTEM datafile in dba_data_files")
        return str(Path(rows[0][0]).parent)

    @property
    def tablespaces(self) -> list[str]:
        rows = self._.query("SELECT tablespace_name FROM dba_tablespaces ORDER BY tablespace_name")
        return [r[0] for r in rows]

    @property
    def users(self) -> list[str]:
        rows = self._.query("SELECT username FROM dba_users ORDER BY username")
        return [r[0] for r in rows]

    def tables(self, owner: str) -> list[str]:
        rows = self._.query(
            "SELECT table_name FROM dba_tables WHERE owner = :1 ORDER BY table_name",
            [owner.upper()],
        )
        return [r[0] for r in rows]

    def invalid_objects(self, owners: Sequence[str]) -> list[tuple[str, str, str]]:
        if not owners:
            return []
        placeholders = ", ".join(f":{i + 1}" for i in range(len(owners)))
        sql = (
            "SELECT owner, object_name, object_type FROM dba_objects "
            f"WHERE owner IN ({placeholders}) AND status = 'INVALID' "
            "ORDER BY owner, object_name"
        )
        return [(r[0], r[1], r[2]) for r in self._.query(sql, [o.upper() for o in owners])]

    def validate_schema(self, owner: str, compile_all: bool = False) -> list[tuple[str, str, str, str | None]]:
        """Recompile the schema, then return `(owner, object_name, object_type, error_text)` for every
        compile error of the objects that are still INVALID (empty means valid).

        `error_text` is None when an INVALID object has no row in dba_errors."""
        flag = "TRUE" if compile_all else "FALSE"
        owner = owner.upper()
        self._.execute(f"BEGIN DBMS_UTILITY.COMPILE_SCHEMA(:1, {flag}); END;", [owner])
        rows = self._.query(
            "SELECT o.owner, o.object_name, o.object_type, e.text "
            "FROM dba_objects o LEFT JOIN dba_errors e "
            "ON e.owner = o.owner AND e.name = o.object_name AND e.type = o.object_type "
            "AND e.attribute = 'ERROR' "
            "WHERE o.owner = :1 AND o.status = 'INVALID' "
            "ORDER BY o.object_name, e.sequence",
            [owner],
        )
        return [(r[0], r[1], r[2], r[3]) for r in rows]
