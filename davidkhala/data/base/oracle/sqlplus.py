from __future__ import annotations

import datetime as dt
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import oracledb

PLSQL_START_RE = re.compile(
    r"^(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:PACKAGE(?:\s+BODY)?|PROCEDURE|FUNCTION|TRIGGER|TYPE(?:\s+BODY)?)\b|DECLARE\b|BEGIN\b)",
    re.IGNORECASE,
)

INSERT_RE = re.compile(
    r"^\s*Insert\s+into\s+([\w.\"]+)\s*\(([^)]+)\)\s*Values\s*\((.*)\)\s*$",
    re.IGNORECASE | re.DOTALL,
)

_SQLPLUS_LINE_PREFIXES = (
    "SPOOL ",
    "PROMPT ",
    "SET ",
    "DEFINE ",
    "WHENEVER ",
    "EXIT",
    "ALTER SESSION SET CONTAINER",
)


@dataclass
class ScriptResult:
    name: str
    statements: int
    batched_rows: int
    elapsed_seconds: float


def strip_block_comments(text: str) -> str:
    """Remove /* ... */ block comments outside single-quoted strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_sq = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_sq:
            out.append(ch)
            if ch == "'":
                if nxt == "'":
                    out.append(nxt)
                    i += 2
                    continue
                in_sq = False
            i += 1
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i < n - 1 and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def split_sqlplus_statements(text: str) -> list[tuple[str, str]]:
    """Split a SQL*Plus script into ('CONNECT', user) or ('SQL', stmt) items."""
    text = strip_block_comments(text)
    items: list[tuple[str, str]] = []
    buf: list[str] = []
    in_single_quote = False
    in_plsql = False

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        stripped = line.strip()

        if not in_single_quote and not in_plsql:
            upper = stripped.upper()
            if not stripped:
                continue
            if upper.startswith("--") or upper.startswith("REM ") or upper == "REM":
                continue
            if not buf and (
                upper == "SPOOL OFF"
                or any(upper.startswith(cmd) for cmd in _SQLPLUS_LINE_PREFIXES)
            ):
                continue
            if not buf and (upper.startswith("CONN ") or upper.startswith("CONNECT ")):
                target = stripped.split(None, 1)[1].rstrip(";").strip()
                if "/ AS SYSDBA" in target.upper():
                    items.append(("CONNECT", "SYS"))
                else:
                    uname = target.split("@")[0].split("/")[0].strip().upper()
                    items.append(("CONNECT", uname))
                continue
            if not buf and (upper.startswith("EXEC ") or upper.startswith("EXECUTE ")):
                proc_call = stripped.split(None, 1)[1].rstrip(";")
                items.append(("SQL", f"BEGIN {proc_call}; END;"))
                continue

        if in_plsql and stripped == "/" and not in_single_quote:
            stmt = "\n".join(buf).strip()
            if stmt:
                items.append(("SQL", stmt))
            buf.clear()
            in_plsql = False
            continue

        if not in_plsql and stripped == "/" and not in_single_quote and buf:
            stmt = "\n".join(buf).strip().rstrip(";")
            if stmt:
                items.append(("SQL", stmt))
            buf.clear()
            continue

        if not buf and not in_single_quote and PLSQL_START_RE.match(stripped):
            in_plsql = True

        buf.append(line)

        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            nxt = line[i + 1] if i + 1 < n else ""
            if in_single_quote:
                if ch == "'":
                    if nxt == "'":
                        i += 2
                        continue
                    in_single_quote = False
                i += 1
                continue
            if ch == "-" and nxt == "-":
                break
            if ch == "'":
                in_single_quote = True
            i += 1

        if not in_plsql and not in_single_quote:
            code_part = re.sub(r"--.*$", "", line).rstrip()
            if code_part.endswith(";"):
                stmt = "\n".join(buf).strip()
                idx = stmt.rfind(";")
                if idx != -1:
                    stmt = stmt[:idx].strip()
                if stmt:
                    items.append(("SQL", stmt))
                buf.clear()

    if buf:
        stmt = "\n".join(buf).strip()
        if not in_plsql:
            stmt = stmt.rstrip(";")
        if stmt:
            items.append(("SQL", stmt))
    return items


def _split_csv_values(val_str: str) -> list[str]:
    vals: list[str] = []
    cur: list[str] = []
    in_q = False
    depth = 0
    i = 0
    n = len(val_str)
    while i < n:
        ch = val_str[i]
        nxt = val_str[i + 1] if i + 1 < n else ""
        if in_q:
            cur.append(ch)
            if ch == "'":
                if nxt == "'":
                    cur.append(nxt)
                    i += 2
                    continue
                in_q = False
            i += 1
            continue
        if ch == "'":
            in_q = True
            cur.append(ch)
        elif ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            vals.append("".join(cur).strip())
            cur.clear()
        else:
            cur.append(ch)
        i += 1
    if cur:
        vals.append("".join(cur).strip())
    return vals


def _eval_sql_literal(expr: str) -> tuple[bool, Any]:
    """Return (is_bindable, python_value) for simple literals, TO_DATE, SYSDATE, NULL."""
    e = expr.strip()
    eu = e.upper()
    if eu == "NULL":
        return True, None
    if eu == "SYSDATE":
        return True, dt.datetime.now()
    if e.startswith("'") and e.endswith("'"):
        return True, e[1:-1].replace("''", "'")
    m_dt = re.match(r"^TO_DATE\(\s*'([^']+)'\s*,\s*'([^']+)'\s*\)$", e, re.IGNORECASE)
    if m_dt:
        ds, fmt = m_dt.group(1), m_dt.group(2).upper()
        if fmt == "MM/DD/YYYY HH24:MI:SS":
            return True, dt.datetime.strptime(ds, "%m/%d/%Y %H:%M:%S")
        if fmt == "YYYYMMDD":
            return True, dt.datetime.strptime(ds, "%Y%m%d")
        if fmt == "YYYY-MM-DD":
            return True, dt.datetime.strptime(ds, "%Y-%m-%d")
        return False, e
    if re.match(r"^-?\d+(?:\.\d+)?$", e):
        return True, int(e) if "." not in e else float(e)
    return False, e


def try_batch_inserts(
    conn: oracledb.Connection,
    sql_stmts: Sequence[str],
    *,
    row_limit: int | None = None,
    chunk_size: int = 5000,
) -> tuple[int, list[str]]:
    """Batch uniform INSERT statements using cursor.executemany for speed.

    Returns (inserted_rows, remaining_non_batched_stmts).
    """
    groups: dict[tuple[str, tuple[str, ...]], list[list[Any]]] = {}
    remaining: list[str] = []
    total_parsed = 0

    for stmt in sql_stmts:
        m = INSERT_RE.match(stmt)
        if not m:
            remaining.append(stmt)
            continue
        if row_limit is not None and total_parsed >= row_limit:
            continue
        tbl = m.group(1)
        cols = tuple(c.strip() for c in m.group(2).split(","))
        raw_vals = _split_csv_values(m.group(3))
        if len(raw_vals) != len(cols):
            remaining.append(stmt)
            continue
        parsed_vals = []
        ok = True
        for rv in raw_vals:
            bindable, pv = _eval_sql_literal(rv)
            if not bindable:
                ok = False
                break
            parsed_vals.append(pv)
        if not ok:
            remaining.append(stmt)
            continue
        groups.setdefault((tbl, cols), []).append(parsed_vals)
        total_parsed += 1

    inserted = 0
    cur = conn.cursor()
    try:
        for (tbl, cols), rows in groups.items():
            placeholders = ", ".join(f":{i + 1}" for i in range(len(cols)))
            sql = f"INSERT INTO {tbl} ({', '.join(cols)}) VALUES ({placeholders})"
            for start in range(0, len(rows), chunk_size):
                batch = rows[start : start + chunk_size]
                cur.executemany(sql, batch)
                inserted += len(batch)
        conn.commit()
    finally:
        cur.close()
    return inserted, remaining


class SqlPlusRunner:
    """Executes SQL*Plus-style scripts against Oracle with connection switching and batched INSERTs."""

    def __init__(
        self,
        host: str,
        port: int,
        service: str,
        sys_password: str,
        default_password: str | None = None,
        user_passwords: Mapping[str, str] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.service = service
        self.sys_password = sys_password
        self.default_password = default_password or sys_password
        self.user_passwords = {k.upper(): v for k, v in (user_passwords or {}).items()}
        self._conns: dict[str, oracledb.Connection] = {}

    @property
    def dsn(self) -> str:
        return f"{self.host}:{self.port}/{self.service}"

    def get_connection(self, user: str) -> oracledb.Connection:
        u = user.upper()
        if u not in self._conns:
            if u == "SYS":
                self._conns[u] = oracledb.connect(
                    user="sys",
                    password=self.sys_password,
                    dsn=self.dsn,
                    mode=oracledb.AUTH_MODE_SYSDBA,
                )
            else:
                pwd = self.user_passwords.get(u, self.default_password)
                self._conns[u] = oracledb.connect(user=u, password=pwd, dsn=self.dsn)
        return self._conns[u]

    def execute_text(
        self,
        text: str,
        *,
        name: str = "<inline>",
        default_user: str = "SYS",
        transform_fn: Callable[[str], str] | None = None,
        row_limit: int | None = None,
        ignore_errors: tuple[int, ...] = (),
    ) -> ScriptResult:
        t0 = time.time()
        if transform_fn is not None:
            text = transform_fn(text)
        items = split_sqlplus_statements(text)
        cur_user = default_user.upper()
        pending_inserts: list[str] = []

        def flush_inserts() -> int:
            nonlocal pending_inserts
            if not pending_inserts:
                return 0
            conn = self.get_connection(cur_user)
            cnt, rem = try_batch_inserts(conn, pending_inserts, row_limit=row_limit)
            for stmt in rem:
                cur = conn.cursor()
                try:
                    cur.execute(stmt)
                finally:
                    cur.close()
            conn.commit()
            pending_inserts = []
            return cnt

        exec_count = 0
        batch_count = 0
        for kind, payload in items:
            if kind == "CONNECT":
                batch_count += flush_inserts()
                cur_user = payload
                continue
            upper = payload.lstrip().upper()
            if upper.startswith("INSERT INTO ") and " VALUES" in upper and " SELECT " not in upper:
                pending_inserts.append(payload)
                continue
            batch_count += flush_inserts()
            if upper == "COMMIT":
                self.get_connection(cur_user).commit()
                continue
            conn = self.get_connection(cur_user)
            cur = conn.cursor()
            try:
                cur.execute(payload)
                exec_count += 1
            except oracledb.DatabaseError as exc:
                if exc.args and exc.args[0].code in ignore_errors:
                    pass
                else:
                    raise
            finally:
                cur.close()

        batch_count += flush_inserts()
        self.get_connection(cur_user).commit()
        return ScriptResult(
            name=name,
            statements=exec_count,
            batched_rows=batch_count,
            elapsed_seconds=time.time() - t0,
        )

    def execute_file(
        self,
        path: str | Path,
        *,
        default_user: str = "SYS",
        transform_fn: Callable[[str], str] | None = None,
        row_limit: int | None = None,
        ignore_errors: tuple[int, ...] = (),
    ) -> ScriptResult:
        p = Path(path)
        text = p.read_text(encoding="utf-8", errors="replace")
        return self.execute_text(
            text,
            name=p.name,
            default_user=default_user,
            transform_fn=transform_fn,
            row_limit=row_limit,
            ignore_errors=ignore_errors,
        )

    def close(self) -> None:
        for conn in self._conns.values():
            try:
                conn.close()
            except Exception:
                pass
        self._conns.clear()

    def __enter__(self) -> SqlPlusRunner:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
