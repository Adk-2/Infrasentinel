import json
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import HTTPException, Response


INVENTORY_FIELDS = {"sku": str, "name": str, "available_quantity": int}
ORDER_FIELDS = {"id": str, "sku": str, "quantity": int, "status": str, "created_at": str}


def encode_segment(value: str) -> str:
    # Also escape dots so HTTPX cannot resolve a user-provided dot segment.
    return quote(value, safe="").replace(".", "%2E")


def reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def valid_order_values(body: dict[str, Any]) -> bool:
    try:
        UUID(body["id"])
        created_at = datetime.fromisoformat(body["created_at"])
    except ValueError:
        return False
    return body["quantity"] > 0 and body["status"] == "accepted" and created_at.utcoffset() is not None


class DownstreamClient:
    def __init__(self, http: httpx.AsyncClient, inventory_url: str, orders_url: str) -> None:
        self.http = http
        self.inventory_url = inventory_url
        self.orders_url = orders_url

    async def inventory(self, sku: str) -> Response:
        request = httpx.Request("GET", f"{self.inventory_url}/inventory/{encode_segment(sku)}")
        return await self._forward(
            request, 200, {404, 422}, INVENTORY_FIELDS,
            lambda body: body["sku"] == sku and body["available_quantity"] >= 0,
        )

    async def create_order(self, body: bytes, content_type: str | None) -> Response:
        headers = {"Content-Type": content_type} if content_type is not None else None
        request = httpx.Request("POST", f"{self.orders_url}/orders", content=body, headers=headers)
        return await self._forward(request, 201, {404, 409, 422, 500, 502, 503, 504}, ORDER_FIELDS, valid_order_values)

    async def get_order(self, order_id: str) -> Response:
        request = httpx.Request("GET", f"{self.orders_url}/orders/{encode_segment(order_id)}")
        return await self._forward(request, 200, {404, 422, 500, 503}, ORDER_FIELDS, valid_order_values)

    async def _forward(
        self, request: httpx.Request, success: int, errors: set[int], fields: dict[str, type],
        validate_values: Callable[[dict[str, Any]], bool],
    ) -> Response:
        try:
            upstream = await self.http.send(request)
        except httpx.TimeoutException:
            raise HTTPException(504, "Downstream request timed out") from None
        except (httpx.RemoteProtocolError, httpx.DecodingError):
            raise HTTPException(502, "Invalid downstream response") from None
        except httpx.RequestError:
            raise HTTPException(503, "Downstream service unavailable") from None

        code = upstream.status_code
        content_type = upstream.headers.get("content-type", "")
        if (code != success and code not in errors) or content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(502, "Invalid downstream response")
        try:
            body = json.loads(upstream.content, parse_constant=reject_json_constant)
        except (ValueError, RecursionError):
            raise HTTPException(502, "Invalid downstream response") from None
        expected = fields if code == success else {"detail": list if code == 422 else str}
        if not isinstance(body, dict) or any(type(body.get(key)) is not kind for key, kind in expected.items()):
            raise HTTPException(502, "Invalid downstream response")
        if code == success and not validate_values(body):
            raise HTTPException(502, "Invalid downstream response")

        return Response(upstream.content, status_code=code, headers={"Content-Type": content_type})
