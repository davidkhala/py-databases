from time import sleep

from sqlalchemy.exc import InterfaceError, OperationalError

from davidkhala.data.base.sql import SQL


class ConnectString:
    @staticmethod
    def build(
            domain: str,
            *,
            port=1433,
            username: str | None, password: str | None,
            dbname: str | None = None,
            insecure=False,
            queries: dict | None = None,
    ) -> str:
        queries = queries or {}
        queries["driver"] = "ODBC+Driver+18+for+SQL+Server"
        queries["TrustServerCertificate"] = "yes" if insecure else "no"

        return SQL.connect_string(
            "mssql", domain,
            port=port,
            driver="pyodbc",
            username=username, password=password,
            name=dbname,
            queries=queries,
        )

    @staticmethod
    def decorate(connect_string: str, *, insecure=False) -> str:
        return (f"{connect_string}"
                f"?driver=ODBC+Driver+18+for+SQL+Server"
                f"{'&TrustServerCertificate=yes' if insecure else ''}"
                )


class Client(SQL):
    def connect(self) -> bool:
        try:
            self.connection = self.client.connect()
            return True
        except InterfaceError as e:
            if e.orig.args[0] == 'IM002':
                print(e.orig.args[1])
            else:
                raise
        return False


class ColdClient(Client):
    def connect(self, retries: int = 6) -> bool:
        try:
            return super().connect()
        except OperationalError as e:
            code = e.orig.args[0] if e.orig and e.orig.args else ""
            message = str(e.orig.args[1]) if e.orig and len(e.orig.args) > 1 else ""
            if retries > 0 and (code in ('08001', 'HYT00') or '(40613)' in message):
                print(message or e)
                sleep(10)
                return self.connect(retries=retries - 1)
            else:
                raise
