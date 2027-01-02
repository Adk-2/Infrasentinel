import json
from unittest.mock import Mock
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app


ITEM = {"sku": "SKU-001", "name": "Laptop", "available_quantity": 10}
ORDER = {
    "id": "17637b6e-1548-4d55-97dc-a02945bc3dc8",
    "sku": "SKU-001",
    "quantity": 2,
    "status": "accepted",
    "created_at": "2027-01-02T00:00:00Z",
}


@pytest.fixture
def gateway(monkeypatch):
    handler = Mock(return_value=httpx.Response(200, json=ITEM))
    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    factory = Mock(side_effect=lambda **kwargs: real_client(transport=transport, **kwargs))
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setenv("INVENTORY_URL", "http://inventory:8000")
    monkeypatch.setenv("ORDERS_URL", "http://orders:8000")
    monkeypatch.delenv("GATEWAY_TIMEOUT_SECONDS", raising=False)
    with TestClient(app) as client:
        yield client, handler, factory


def test_health_ignores_downstream(gateway):
    client, handler, _ = gateway
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "gateway"}
    handler.assert_not_called()


def test_inventory_forwarding_and_shared_timeout(gateway):
    client, handler, factory = gateway
    for _ in range(2):
        response = client.get("/inventory/SKU-001")
        assert response.status_code == 200
        assert response.json() == ITEM
    factory.assert_called_once()
    request = handler.call_args.args[0]
    assert request.method == "GET"
    assert str(request.url) == "http://inventory:8000/inventory/SKU-001"
    assert request.extensions["timeout"] == dict.fromkeys(("connect", "read", "write", "pool"), 15)


@pytest.mark.parametrize("path", ["%2E%2E", "x%3Fy%23z"])
def test_path_segments_stay_under_the_fixed_route(gateway, path):
    client, handler, _ = gateway
    handler.return_value = httpx.Response(200, json={**ITEM, "sku": unquote(path)})
    response = client.get(f"/inventory/{path}")
    assert response.status_code == 200
    assert handler.call_args.args[0].url.raw_path == f"/inventory/{path}".encode()


def test_unlisted_route_is_not_forwarded(gateway):
    client, handler, _ = gateway
    assert client.get("/proxy?url=http://example.invalid").status_code == 404
    assert client.post("/orders/", follow_redirects=False).status_code == 404
    handler.assert_not_called()


def test_create_order_preserves_body_and_status(gateway):
    client, handler, _ = gateway
    raw = b'{ "sku": "SKU-001", "quantity": 2 }'
    upstream = json.dumps(ORDER).encode()
    handler.return_value = httpx.Response(201, content=upstream, headers={"Content-Type": "application/json"})
    response = client.post("/orders", content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == 201
    assert response.content == upstream
    request = handler.call_args.args[0]
    assert request.method == "POST"
    assert str(request.url) == "http://orders:8000/orders"
    assert request.headers["content-type"] == "application/json"
    assert request.content == raw
    handler.assert_called_once()


def test_retrieve_order(gateway):
    client, handler, _ = gateway
    handler.return_value = httpx.Response(200, json=ORDER)
    path = f"/orders/{ORDER['id']}"
    response = client.get(path)
    assert response.status_code == 200
    assert response.json() == ORDER
    assert str(handler.call_args.args[0].url) == f"http://orders:8000{path}"


@pytest.mark.parametrize(
    ("method", "path", "code", "detail"),
    [
        ("GET", "/inventory/unknown", 404, "Unknown inventory SKU: unknown"),
        ("GET", "/orders/missing", 404, "Order not found"),
        ("POST", "/orders", 404, "Unknown product"),
        ("POST", "/orders", 409, "Insufficient stock"),
        ("POST", "/orders", 422, [{"loc": ["body", "quantity"], "type": "greater_than"}]),
        ("POST", "/orders", 500, "Database operation failed"),
        ("POST", "/orders", 502, "Invalid inventory response"),
        ("POST", "/orders", 503, "Database unavailable"),
        ("POST", "/orders", 504, "Inventory request timed out"),
    ],
)
def test_downstream_status_and_body_preservation(gateway, method, path, code, detail):
    client, handler, _ = gateway
    handler.return_value = httpx.Response(code, json={"detail": detail})
    response = client.request(method, path, content=b'{"quantity":0}')
    assert response.status_code == code
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize(
    ("error", "code", "detail"),
    [
        (httpx.ConnectError, 503, "Downstream service unavailable"),
        (httpx.ReadTimeout, 504, "Downstream request timed out"),
        (httpx.RemoteProtocolError, 502, "Invalid downstream response"),
    ],
)
def test_transport_failure_never_retries_post(gateway, error, code, detail):
    client, handler, _ = gateway
    handler.side_effect = error("private downstream detail")
    response = client.post("/orders", json={"sku": "SKU-001", "quantity": 2})
    assert response.status_code == code
    assert response.json() == {"detail": detail}
    handler.assert_called_once()


@pytest.mark.parametrize(
    "upstream",
    [
        httpx.Response(200, content=b"not JSON", headers={"Content-Type": "application/json"}),
        httpx.Response(200, text=json.dumps(ITEM)),
        httpx.Response(200, json={"sku": "SKU-001"}),
        httpx.Response(200, json={**ITEM, "available_quantity": True}),
        httpx.Response(200, content=b'{"available_quantity":NaN}', headers={"Content-Type": "application/json"}),
        httpx.Response(404, json={"error": "unknown"}),
        httpx.Response(418, json={"detail": "Unexpected status"}),
        httpx.Response(302, headers={"Location": "http://elsewhere.invalid"}),
    ],
)
def test_malformed_or_unexpected_responses(gateway, upstream):
    client, handler, _ = gateway
    handler.return_value = upstream
    response = client.get("/inventory/SKU-001")
    assert response.status_code == 502
    assert response.json() == {"detail": "Invalid downstream response"}
    handler.assert_called_once()


@pytest.mark.parametrize("values", [{"available_quantity": -1}, {"sku": "SKU-002"}])
def test_invalid_inventory_values(gateway, values):
    client, handler, _ = gateway
    handler.return_value = httpx.Response(200, json={**ITEM, **values})

    response = client.get("/inventory/SKU-001")

    assert response.status_code == 502
    assert response.json() == {"detail": "Invalid downstream response"}


def test_zero_inventory_quantity_is_valid(gateway):
    client, handler, _ = gateway
    item = {**ITEM, "available_quantity": 0}
    handler.return_value = httpx.Response(200, json=item)

    response = client.get("/inventory/SKU-001")

    assert response.status_code == 200
    assert response.json() == item


@pytest.mark.parametrize(
    ("method", "path", "success"),
    [("GET", f"/orders/{ORDER['id']}", 200), ("POST", "/orders", 201)],
)
@pytest.mark.parametrize(
    "values",
    [
        {"id": "not-a-uuid"},
        {"quantity": 0},
        {"quantity": -1},
        {"status": "pending"},
        {"created_at": "not-a-timestamp"},
        {"created_at": "2027-01-02T00:00:00"},
    ],
)
def test_invalid_order_values(gateway, method, path, success, values):
    client, handler, _ = gateway
    handler.return_value = httpx.Response(success, json={**ORDER, **values})

    response = client.request(method, path)

    assert response.status_code == 502
    assert response.json() == {"detail": "Invalid downstream response"}
    handler.assert_called_once()


def test_order_with_utc_offset_is_preserved(gateway):
    client, handler, _ = gateway
    order = {**ORDER, "created_at": "2027-01-02T05:30:00+05:30"}
    handler.return_value = httpx.Response(200, json=order)

    response = client.get(f"/orders/{ORDER['id']}")

    assert response.status_code == 200
    assert response.json() == order
