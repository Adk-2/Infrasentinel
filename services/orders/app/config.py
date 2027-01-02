import os
from dataclasses import dataclass, field
from math import isfinite

# This class is used to store the database configuration(means connection details) for the orders service.
@dataclass(frozen=True)
class DatabaseConfig:
    host: str = "postgres"
    port: int = 5432
    name: str = "orders"
    user: str = "orders"
    password: str = field(default="", repr=False)
    connect_timeout: int = 3
    statement_timeout_ms: int = 5000

    # This method is used to create a DatabaseConfig instance from environment variables. It reads the necessary configuration values from the environment and returns an instance of DatabaseConfig with those values. If any of the environment variables are not set, it uses default values.
    @classmethod
    def from_env(cls) -> "DatabaseConfig":
        statement_timeout_ms = int(os.getenv("POSTGRES_STATEMENT_TIMEOUT_MS", "5000"))
        if not 1 <= statement_timeout_ms <= 2_147_483_647:
            raise ValueError("POSTGRES_STATEMENT_TIMEOUT_MS must be between 1 and 2147483647")
        return cls(
            host=os.getenv("POSTGRES_HOST", "postgres"),
            port=int(os.getenv("POSTGRES_PORT", "5432")),
            name=os.getenv("POSTGRES_DB", "orders"),
            user=os.getenv("POSTGRES_USER", "orders"),
            password=os.getenv("POSTGRES_PASSWORD", ""),
            connect_timeout=max(2, int(os.getenv("POSTGRES_CONNECT_TIMEOUT_SECONDS", "3"))),
            statement_timeout_ms=statement_timeout_ms,
        )

# This class is used to store the inventory service configuration for the orders service.
@dataclass(frozen=True)
class InventoryConfig:
    url: str
    timeout: float

    # This method is used to create an InventoryConfig instance from environment variables. It reads the necessary configuration values from the environment and returns an instance of InventoryConfig with those values. If any of the environment variables are not set, it uses default values.
    @classmethod
    def from_env(cls) -> "InventoryConfig":
        timeout = float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "2"))
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("INVENTORY_TIMEOUT_SECONDS must be finite and positive")
        return cls(os.getenv("INVENTORY_URL", "http://inventory:8000"), timeout)
