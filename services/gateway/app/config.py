import os
from dataclasses import dataclass
from math import isfinite

import httpx

# This function is used to validate and retrieve a service URL from environment variables. It takes the name of the environment variable and a default value as input. It checks if the URL is valid, has the correct scheme (HTTP or HTTPS), and does not contain credentials, query parameters, or fragments. If the URL is valid, it returns the URL as a string without a trailing slash; otherwise, it raises a ValueError.
def service_url(name: str, default: str) -> str:
    try:
        url = httpx.URL(os.getenv(name, default))
    except httpx.InvalidURL:
        raise ValueError(f"{name} must be an HTTP or HTTPS base URL") from None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise ValueError(f"{name} must be an HTTP or HTTPS base URL without credentials, query, or fragment")
    return str(url).rstrip("/")


@dataclass(frozen=True)
class GatewayConfig:
    inventory_url: str
    orders_url: str
    timeout: float

    @classmethod
    def from_env(cls) -> "GatewayConfig":
        timeout = float(os.getenv("GATEWAY_TIMEOUT_SECONDS", "15"))
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("GATEWAY_TIMEOUT_SECONDS must be finite and positive")
        return cls(
            service_url("INVENTORY_URL", "http://inventory:8000"),
            service_url("ORDERS_URL", "http://orders:8000"),
            timeout,
        )
