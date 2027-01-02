from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class OrderCreate(BaseModel):
    sku: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]
    quantity: Annotated[int, Field(strict=True, gt=0)]


class Order(BaseModel):
    id: UUID
    sku: str
    quantity: int
    status: Literal["accepted"]
    created_at: datetime


class InventoryItem(BaseModel):
    model_config = ConfigDict(strict=True)

    sku: str
    name: str
    available_quantity: Annotated[int, Field(ge=0)]
