from pydantic import BaseModel, ConfigDict, Field


class InventoryItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku: str
    name: str
    available_quantity: int = Field(ge=0)
