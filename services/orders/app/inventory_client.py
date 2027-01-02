from urllib.parse import quote

import httpx
from pydantic import ValidationError

from .schemas import InventoryItem


class ProductNotFound(Exception):
    pass


class InvalidInventoryResponse(Exception):
    pass


class InventoryUnavailable(Exception):
    pass


class InventoryTimeout(Exception):
    pass


class InventoryClient:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    def available_quantity(self, sku: str) -> int:
        # Keep URL delimiters and dot segments in the SKU out of URL parsing.
        segment = quote(sku, safe="").replace(".", "%2E")
        try:
            response = self.client.get(f"/inventory/{segment}")
        except httpx.TimeoutException as exc:
            raise InventoryTimeout from exc
        except (httpx.RemoteProtocolError, httpx.DecodingError) as exc:
            raise InvalidInventoryResponse from exc
        except httpx.RequestError as exc:
            raise InventoryUnavailable from exc

        if response.status_code == 404:
            raise ProductNotFound
        if response.status_code == 503:
            raise InventoryUnavailable
        if response.status_code != 200:
            raise InvalidInventoryResponse

        try:
            item = InventoryItem.model_validate_json(response.content)
        except ValidationError as exc:
            raise InvalidInventoryResponse from exc
        if item.sku != sku:
            raise InvalidInventoryResponse
        return item.available_quantity
