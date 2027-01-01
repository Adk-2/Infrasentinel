import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "inventory"}


@pytest.mark.parametrize(
    ("sku", "name", "quantity"),
    [("SKU-001", "Laptop", 10), ("SKU-002", "Keyboard", 25)],
)
def test_inventory_lookup(sku: str, name: str, quantity: int) -> None:
    response = client.get(f"/inventory/{sku}")

    assert response.status_code == 200
    assert response.json() == {"sku": sku, "name": name, "available_quantity": quantity}


def test_unknown_sku() -> None:
    response = client.get("/inventory/SKU-999")

    assert response.status_code == 404
    assert response.json() == {"detail": "Unknown inventory SKU: SKU-999"}


def test_zero_stock() -> None:
    response = client.get("/inventory/SKU-003")

    assert response.status_code == 200
    assert response.json() == {"sku": "SKU-003", "name": "Monitor", "available_quantity": 0}


def test_inventory_response_schema() -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    openapi = response.json()
    route = openapi["paths"]["/inventory/{sku}"]["get"]
    response_schema = route["responses"]["200"]["content"]["application/json"]["schema"]
    assert response_schema["$ref"] == "#/components/schemas/InventoryItem"

    schema = openapi["components"]["schemas"]["InventoryItem"]
    assert schema["type"] == "object"
    assert set(schema["required"]) == {"sku", "name", "available_quantity"}
    assert {field: entry["type"] for field, entry in schema["properties"].items()} == {
        "sku": "string",
        "name": "string",
        "available_quantity": "integer",
    }
    assert schema["properties"]["available_quantity"]["minimum"] == 0
