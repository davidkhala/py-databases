from __future__ import annotations

try:
    from testcontainers.community.oracle import OracleDbContainer
except ModuleNotFoundError:
    from testcontainers.oracle import OracleDbContainer
from testcontainers.core.config import testcontainers_config

from davidkhala.data.base.oracle import Oracle


class Container(OracleDbContainer):
    """Testcontainers wrapper for Oracle Database Free."""

    def __init__(
        self,
        image: str = "gvenzl/oracle-free:23-slim-faststart",
        oracle_password: str = "Oracle123!",
        *,
        service: str = "FREEPDB1",
        shm_size: str = "1g",
        keep_alive: bool = False,
        **kwargs,
    ) -> None:
        if keep_alive:
            testcontainers_config.ryuk_disabled = True
        self.keep_alive = keep_alive
        self._service = service
        kwargs.setdefault("shm_size", shm_size)
        super().__init__(
            image=image,
            oracle_password=oracle_password,
            dbname=service,
            **kwargs,
        )

    @property
    def exposed_port(self) -> int:
        return int(self.get_exposed_port(self.port))

    @property
    def host(self) -> str:
        return self.get_container_host_ip()

    @property
    def service(self) -> str:
        return self._service

    @property
    def dsn(self) -> str:
        return f"{self.host}:{self.exposed_port}/{self.service}"

    @property
    def container_id(self) -> str:
        return self.get_wrapped_container().id[:12]

    @property
    def container_name(self) -> str:
        return self.get_wrapped_container().name

    def client(
        self,
        user: str = "SYS",
        password: str | None = None,
        *,
        sysdba: bool | None = None,
    ) -> Oracle:
        is_sysdba = (user.upper() == "SYS") if sysdba is None else sysdba
        return Oracle(
            host=self.host,
            port=self.exposed_port,
            service=self.service,
            user=user,
            password=password or self.oracle_password,
            sysdba=is_sysdba,
        )
