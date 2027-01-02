from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response

from .config import GatewayConfig
from .downstream_client import DownstreamClient


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    config = GatewayConfig.from_env()
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(config.timeout), follow_redirects=False, trust_env=False
    ) as http:
        app.state.downstream = DownstreamClient(http, config.inventory_url, config.orders_url)
        yield


app = FastAPI(title="InfraSentinel Gateway", lifespan=lifespan, redirect_slashes=False)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "gateway"}


@app.get("/inventory/{sku}")
async def inventory(sku: str, request: Request) -> Response:
    return await request.app.state.downstream.inventory(sku)


@app.post("/orders", status_code=201)
async def create_order(request: Request) -> Response:
    return await request.app.state.downstream.create_order(
        await request.body(), request.headers.get("content-type")
    )


@app.get("/orders/{order_id}")
async def get_order(order_id: str, request: Request) -> Response:
    return await request.app.state.downstream.get_order(order_id)
