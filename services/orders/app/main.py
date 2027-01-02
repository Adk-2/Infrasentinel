from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .config import DatabaseConfig, InventoryConfig
from .database import DatabaseFailure, DatabaseUnavailable, OrderRepository
from .inventory_client import (
    InvalidInventoryResponse,
    InventoryClient,
    InventoryTimeout,
    InventoryUnavailable,
    ProductNotFound,
)
from .order_service import InsufficientStock, OrderNotFound, OrderService
from .schemas import Order, OrderCreate


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    inventory = InventoryConfig.from_env()
    app.state.repository = OrderRepository(DatabaseConfig.from_env())
    with httpx.Client(
        base_url=inventory.url,
        timeout=httpx.Timeout(inventory.timeout),
        trust_env=False,
    ) as client:
        app.state.inventory = InventoryClient(client)
        yield


app = FastAPI(title="InfraSentinel Orders", lifespan=lifespan)

_ERROR_RESPONSES = {
    ProductNotFound: (404, "Unknown product"),
    OrderNotFound: (404, "Order not found"),
    InsufficientStock: (409, "Insufficient stock"),
    DatabaseFailure: (500, "Database operation failed"),
    InvalidInventoryResponse: (502, "Invalid inventory response"),
    InventoryUnavailable: (503, "Inventory service unavailable"),
    DatabaseUnavailable: (503, "Database unavailable"),
    InventoryTimeout: (504, "Inventory request timed out"),
}


async def service_error(request: Request, exc: Exception) -> JSONResponse:
    code, detail = _ERROR_RESPONSES[type(exc)]
    return JSONResponse(status_code=code, content={"detail": detail})


for error_type in _ERROR_RESPONSES:
    app.add_exception_handler(error_type, service_error)


@app.exception_handler(RequestValidationError)
async def request_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {key: error[key] for key in ("type", "loc", "msg")}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


def get_repository(request: Request) -> OrderRepository:
    return request.app.state.repository


Repository = Annotated[OrderRepository, Depends(get_repository)]


def get_order_service(request: Request, repository: Repository) -> OrderService:
    return OrderService(request.app.state.inventory, repository)


Service = Annotated[OrderService, Depends(get_order_service)]


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "orders"}


@app.get("/ready")
def ready(repository: Repository) -> dict[str, str]:
    repository.check_connection()
    return {"status": "ready", "service": "orders"}


@app.post("/orders", status_code=status.HTTP_201_CREATED)
def create_order(order: OrderCreate, service: Service) -> Order:
    return service.create(order)


@app.get("/orders/{order_id}")
def get_order(order_id: UUID, service: Service) -> Order:
    return service.get(order_id)
