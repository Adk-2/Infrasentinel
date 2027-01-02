"""Verify the Gateway, Inventory, Orders and PostgreSQL on an isolated Docker network."""

import argparse
import json
import os
import subprocess
from contextlib import ExitStack
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4


SCHEMA = Path(__file__).resolve().parents[2] / "orders/sql/001_create_orders.sql"
BASE_URL = "http://127.0.0.1:8001"
FAULT_SERVER = """
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import sleep

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'not JSON'
        if self.path.endswith('/SLOW'):
            sleep(4)
        elif self.path == '/inventory/NEGATIVE':
            body = json.dumps({'sku': 'NEGATIVE', 'name': 'Fault', 'available_quantity': -1}).encode()
        elif self.path == '/inventory/MISMATCH':
            body = json.dumps({'sku': 'OTHER', 'name': 'Fault', 'available_quantity': 1}).encode()
        elif self.path.startswith('/orders/'):
            body = json.dumps({
                'id': self.path.rsplit('/', 1)[1], 'sku': 'SKU-001', 'quantity': 2,
                'status': 'accepted', 'created_at': '2027-01-02T00:00:00',
            }).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
"""


def docker(*args, env=None):
    return subprocess.check_output(["docker", *args], text=True, env=env).strip()


def request(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(BASE_URL + path, data=data, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response)


def expect(path, code, payload=None, body=None):
    actual_code, actual_body = request(path, payload)
    method = "GET" if payload is None else "POST"
    print(f"{method} {path} {actual_code} {json.dumps(actual_body)}", flush=True)
    assert actual_code == code, (code, actual_code, actual_body)
    if body is not None:
        assert actual_body == body, (body, actual_body)
    return actual_body


def wait_for(label, check):
    deadline = monotonic() + 30
    while monotonic() < deadline:
        try:
            if check():
                return
        except (URLError, ConnectionError, TimeoutError, subprocess.CalledProcessError):
            pass
        sleep(0.25)
    raise AssertionError(f"Timed out waiting for {label}")


def verify(tag):
    network = f"infrasentinel-ms04-{uuid4().hex[:10]}"
    env = {**os.environ, "POSTGRES_PASSWORD": token_urlsafe(24)}
    runtime = f"infrasentinel-gateway:{tag}"
    with ExitStack() as cleanup:
        docker("network", "create", network)
        cleanup.callback(docker, "network", "rm", network)
        volume = f"{network}-data"
        docker("volume", "create", volume)
        cleanup.callback(docker, "volume", "rm", volume)

        def create(name, *args, alias=None):
            container = f"{network}-{name}"
            docker("create", "--name", container, "--network", network,
                   "--network-alias", alias or name, *args, env=env)
            cleanup.callback(docker, "rm", "-f", container)
            return container

        pg = create("postgres", "-e", "POSTGRES_DB=orders", "-e", "POSTGRES_USER=orders",
                    "-e", "POSTGRES_PASSWORD", "-v", f"{volume}:/var/lib/postgresql/data",
                    "postgres:16-alpine")
        docker("cp", str(SCHEMA), f"{pg}:/docker-entrypoint-initdb.d/{SCHEMA.name}")
        docker("start", pg)
        wait_for("PostgreSQL", lambda: docker("exec", pg, "pg_isready", "-h", "127.0.0.1"))

        def sql(query):
            return docker("exec", pg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "orders",
                          "-d", "orders", "-c", query)

        inventory = create("inventory", f"infrasentinel-inventory:{tag}")
        orders = create("orders", "-e", "POSTGRES_PASSWORD", f"infrasentinel-orders:{tag}")
        gateway = create("gateway", "-p", "127.0.0.1:8001:8000", "-e", "GATEWAY_TIMEOUT_SECONDS=2", runtime)
        docker("start", inventory, orders, gateway)
        wait_for("Gateway", lambda: request("/health")[0] == 200)
        wait_for("Inventory", lambda: request("/inventory/SKU-001")[0] == 200)
        wait_for("Orders", lambda: request("/orders/invalid")[0] == 422)
        version = sql("SHOW server_version")
        assert version.startswith("16.")
        assert all(docker("port", container) == "" for container in (pg, inventory, orders))
        assert docker("port", gateway, "8000/tcp") == "127.0.0.1:8001"
        uid = docker("exec", gateway, "id", "-u")
        assert uid != "0"
        print(f"Gateway UID {uid}, {docker('exec', gateway, 'python', '--version')}, PostgreSQL {version}; "
              "only Gateway has a published port", flush=True)

        health = {"status": "ok", "service": "gateway"}
        expect("/health", 200, body=health)
        expect("/inventory/SKU-001", 200, body={"sku": "SKU-001", "name": "Laptop", "available_quantity": 10})
        expect("/inventory/SKU-999", 404, body={"detail": "Unknown inventory SKU: SKU-999"})
        expect("/inventory/%2E%2E", 404, body={"detail": "Unknown inventory SKU: .."})
        expect("/inventory/x%3Fy%23z%252F", 404, body={"detail": "Unknown inventory SKU: x?y#z%2F"})
        expect("/orders", 404, {"sku": "SKU-999", "quantity": 1}, {"detail": "Unknown product"})
        expect("/orders", 409, {"sku": "SKU-003", "quantity": 1}, {"detail": "Insufficient stock"})
        invalid = expect("/orders", 422, {"sku": "SKU-001", "quantity": 0})
        assert invalid["detail"][0]["loc"] == ["body", "quantity"]
        assert sql("SELECT count(*) FROM orders") == "0"
        created = expect("/orders", 201, {"sku": "SKU-001", "quantity": 2})
        order_id = UUID(created["id"])
        assert (created["sku"], created["quantity"], created["status"]) == ("SKU-001", 2, "accepted")
        expect(f"/orders/{order_id}", 200, body=created)
        expect(f"/orders/{uuid4()}", 404, body={"detail": "Order not found"})
        row = sql("SELECT id, sku, quantity, status FROM orders")
        assert row == f"{order_id}|SKU-001|2|accepted"
        print(f"Committed PostgreSQL row: {row}", flush=True)

        docker("stop", orders, inventory)
        expect("/health", 200, body=health)
        expect(f"/orders/{order_id}", 503, body={"detail": "Downstream service unavailable"})
        faults = create("faults", "--network-alias", "orders", "--entrypoint", "python",
                        runtime, "-u", "-c", FAULT_SERVER, alias="inventory")
        docker("start", faults)
        wait_for("fault fixture", lambda: request("/inventory/BAD")[0] == 502)
        invalid_downstream = {"detail": "Invalid downstream response"}
        expect("/inventory/BAD", 502, body=invalid_downstream)
        expect("/inventory/NEGATIVE", 502, body=invalid_downstream)
        expect("/inventory/MISMATCH", 502, body=invalid_downstream)
        expect(f"/orders/{order_id}", 502, body=invalid_downstream)
        expect("/inventory/SLOW", 504, body={"detail": "Downstream request timed out"})

    print("Docker integration verification passed and temporary resources were removed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="latest", help="tag shared by the three service runtime images")
    verify(parser.parse_args().tag)
