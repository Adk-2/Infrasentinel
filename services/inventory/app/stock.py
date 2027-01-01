from types import MappingProxyType

from .schemas import InventoryItem

_STOCK = MappingProxyType(
    {
        "SKU-001": InventoryItem(sku="SKU-001", name="Laptop", available_quantity=10),
        "SKU-002": InventoryItem(sku="SKU-002", name="Keyboard", available_quantity=25),
        "SKU-003": InventoryItem(sku="SKU-003", name="Monitor", available_quantity=0),
    }
)


def get_stock_item(sku: str) -> InventoryItem | None:
    return _STOCK.get(sku)
