from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock
from uuid import UUID

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import DatabaseConfig
from app.database import OrderRepository
from app.inventory_client import InventoryClient
from app.main import app
from app.schemas import Order, OrderCreate


ORDER = Order(
    id=UUID("17637b6e-1548-4d55-97dc-a02945bc3dc8"),
    sku="SKU-001",
    quantity=10,
    status="accepted",
    created_at=datetime(2027, 1, 2, tzinfo=UTC),
)


@pytest.fixture
def api():
    upstream = Mock(return_value=httpx.Response(
        200, json={"sku": "SKU-001", "name": "Laptop", "available_quantity": 10}
    ))
    repository = Mock(spec=OrderRepository)
    repository.insert.return_value = ORDER
    repository.get.return_value = ORDER
    with (
        TestClient(app) as client,
        httpx.Client(base_url="http://inventory:8000", transport=httpx.MockTransport(upstream)) as inventory,
    ):
        app.state.inventory = InventoryClient(inventory)
        app.state.repository = repository
        yield client, upstream, repository


def test_health_ignores_dependencies(api):
    client, upstream, repository = api
    upstream.side_effect = AssertionError("Inventory should be untouched")
    repository.check_connection.side_effect = AssertionError("Database should be untouched")

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "orders"}
    upstream.assert_not_called()
    assert repository.mock_calls == []


def test_ready_checks_database_only(api):
    client, upstream, repository = api

    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "service": "orders"}
    repository.check_connection.assert_called_once_with()
    upstream.assert_not_called()


def test_create_order_at_available_quantity(api):
    client, upstream, repository = api

    response = client.post("/orders", json={"sku": "SKU-001", "quantity": 10})

    assert response.status_code == 201
    assert response.json() == ORDER.model_dump(mode="json")
    request = upstream.call_args.args[0]
    assert request.method == "GET"
    assert str(request.url) == "http://inventory:8000/inventory/SKU-001"
    repository.insert.assert_called_once_with(OrderCreate(sku="SKU-001", quantity=10))


def test_get_order(api):
    client, upstream, repository = api

    response = client.get(f"/orders/{ORDER.id}")

    assert response.status_code == 200
    assert response.json() == ORDER.model_dump(mode="json")
    repository.get.assert_called_once_with(ORDER.id)
    upstream.assert_not_called()


def test_unknown_order(api):
    client, _, repository = api
    repository.get.return_value = None

    response = client.get(f"/orders/{ORDER.id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Order not found"}


def test_invalid_order_id(api):
    client, _, repository = api

    response = client.get("/orders/invalid")

    assert response.status_code == 422
    repository.get.assert_not_called()


@pytest.mark.parametrize("quantity", [0, -1, 1.5, 2.0, "2", True, None])
def test_invalid_quantity_never_checks_dependencies(api, quantity):
    client, upstream, repository = api

    response = client.post("/orders", json={"sku": "SKU-001", "quantity": quantity})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "quantity"]
    assert "input" not in response.json()["detail"][0]
    upstream.assert_not_called()
    repository.insert.assert_not_called()


@pytest.mark.parametrize("payload", [{"quantity": 1}, {"sku": "  ", "quantity": 1}])
def test_missing_or_blank_sku(api, payload):
    client, upstream, repository = api

    response = client.post("/orders", json=payload)

    assert response.status_code == 422
    upstream.assert_not_called()
    repository.insert.assert_not_called()


@pytest.mark.parametrize(
    ("upstream_response", "status", "detail"),
    [
        (httpx.Response(404, text="internal data"), 404, "Unknown product"),
        (httpx.Response(200, json={"sku": "SKU-001", "name": "Laptop", "available_quantity": 0}),
         409, "Insufficient stock"),
        (httpx.Response(503, text="internal data"), 503, "Inventory service unavailable"),
        (httpx.Response(500, text="internal data"), 502, "Invalid inventory response"),
        (httpx.Response(302, headers={"Location": "http://example.invalid"}),
         502, "Invalid inventory response"),
        (httpx.Response(200, text="internal data"), 502, "Invalid inventory response"),
        (httpx.Response(200, json={"sku": "SKU-001", "available_quantity": 10}),
         502, "Invalid inventory response"),
        (httpx.Response(200, json={"sku": "SKU-001", "name": "Laptop", "available_quantity": "10"}),
         502, "Invalid inventory response"),
        (httpx.Response(200, json={"sku": "SKU-001", "name": "Laptop", "available_quantity": -1}),
         502, "Invalid inventory response"),
        (httpx.Response(200, json={"sku": "SKU-002", "name": "Keyboard", "available_quantity": 10}),
         502, "Invalid inventory response"),
    ],
)
def test_inventory_rejections_skip_database(api, upstream_response, status, detail):
    client, upstream, repository = api
    upstream.return_value = upstream_response

    response = client.post("/orders", json={"sku": "SKU-001", "quantity": 1})

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    repository.insert.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (httpx.ConnectError, 503, "Inventory service unavailable"),
        (httpx.ConnectTimeout, 504, "Inventory request timed out"),
        (httpx.ReadTimeout, 504, "Inventory request timed out"),
        (httpx.RemoteProtocolError, 502, "Invalid inventory response"),
    ],
)
def test_inventory_transport_failures_skip_database(api, error, status, detail):
    client, upstream, repository = api
    upstream.side_effect = error("internal data")

    response = client.post("/orders", json={"sku": "SKU-001", "quantity": 1})

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    repository.insert.assert_not_called()


@pytest.mark.parametrize("operation", ["ready", "create", "get"])
def test_database_unavailable(api, monkeypatch, operation):
    client, _, _ = api
    connect = Mock(side_effect=psycopg.OperationalError("internal data"))
    monkeypatch.setattr(psycopg, "connect", connect)
    app.state.repository = OrderRepository(DatabaseConfig(password="test-only"))

    if operation == "ready":
        response = client.get("/ready")
    elif operation == "create":
        response = client.post("/orders", json={"sku": "SKU-001", "quantity": 1})
    else:
        response = client.get(f"/orders/{ORDER.id}")

    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
    connect.assert_called_once()


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (psycopg.errors.ConnectionFailure, 503, "Database unavailable"),
        (psycopg.errors.QueryCanceled, 503, "Database unavailable"),
        (psycopg.errors.UndefinedTable, 500, "Database operation failed"),
        (psycopg.errors.DeadlockDetected, 500, "Database operation failed"),
    ],
)
def test_database_statement_errors(api, monkeypatch, error, status, detail):
    client, _, _ = api
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.execute.side_effect = error("internal data")
    connect = Mock(return_value=connection)
    connection.__enter__.return_value = connection
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")
    monkeypatch.setenv("POSTGRES_STATEMENT_TIMEOUT_MS", "750")
    app.state.repository = OrderRepository(DatabaseConfig.from_env())

    response = client.get(f"/orders/{ORDER.id}")

    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert connect.call_args.kwargs["options"] == "-c statement_timeout=750ms"


@pytest.mark.parametrize("timeout", ["0", "-1", "2147483648"])
def test_invalid_statement_timeout(monkeypatch, timeout):
    monkeypatch.setenv("POSTGRES_STATEMENT_TIMEOUT_MS", timeout)

    with pytest.raises(ValueError, match="POSTGRES_STATEMENT_TIMEOUT_MS"):
        DatabaseConfig.from_env()
