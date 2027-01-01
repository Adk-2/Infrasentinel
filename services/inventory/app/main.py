from fastapi import FastAPI, HTTPException, status

from .schemas import InventoryItem
from .stock import get_stock_item

app = FastAPI(title="InfraSentinel Inventory")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "inventory"}


@app.get("/inventory/{sku}", response_model=InventoryItem)
async def inventory_by_sku(sku: str) -> InventoryItem:
    item = get_stock_item(sku)
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown inventory SKU: {sku}",
        )
    return item
