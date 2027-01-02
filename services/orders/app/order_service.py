from uuid import UUID

from .database import OrderRepository
from .inventory_client import InventoryClient
from .schemas import Order, OrderCreate


class InsufficientStock(Exception):
    pass


class OrderNotFound(Exception):
    pass


class OrderService:
    def __init__(self, inventory: InventoryClient, repository: OrderRepository) -> None:
        self.inventory = inventory
        self.repository = repository

    def create(self, order: OrderCreate) -> Order:
        if self.inventory.available_quantity(order.sku) < order.quantity:
            raise InsufficientStock
        return self.repository.insert(order)

    def get(self, order_id: UUID) -> Order:
        order = self.repository.get(order_id)
        if order is None:
            raise OrderNotFound
        return order
