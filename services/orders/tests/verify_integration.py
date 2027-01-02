"""Run the isolated Docker integration checks from the host with Python 3."""

import argparse
import json
import os
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from secrets import token_urlsafe
import subprocess
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4


BASE_URL = "http://127.0.0.1:8003"
SCHEMA = Path(__file__).resolve().parents[1] / "sql" / "001_create_orders.sql"
FAULT_SERVER = """
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import sleep

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.endswith('/SLOW'):
            sleep(3)
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"sku":"BAD","name":"Fault","available_quantity":"unknown"}')

ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
"""


def docker(*args, env=None):
    return subprocess.check_output(["docker", *args], text=True, env=env).strip()


def request(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(BASE_URL + path, data=data, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response)


def expect(path, code, payload=None, body=None):
    actual_code, actual_body = request(path, payload)
    method = "GET" if payload is None else "POST"
    print(f"{method} {path} {actual_code} {json.dumps(actual_body)}", flush=True)
    assert actual_code == code, (path, code, actual_code, actual_body)
    if body is not None:
        assert actual_body == body, (path, body, actual_body)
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


def verify(orders_image, inventory_image):
    network = f"infrasentinel-ms03-{uuid4().hex[:10]}"
    volume = f"{network}-data"
    pg = f"{network}-postgres"
    inventory = f"{network}-inventory"
    orders = f"{network}-orders"
    faults = f"{network}-faults"
    env = {**os.environ, "POSTGRES_PASSWORD": token_urlsafe(24)}

    def sql(query):
        return docker("exec", pg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "orders",
                      "-d", "orders", "-c", query)

    def check_rows(expected):
        count = sql("SELECT count(*) FROM orders")
        print(f"PostgreSQL order count: {count}", flush=True)
        assert int(count) == expected

    def post(sku, quantity, code, detail=None):
        body = None if detail is None else {"detail": detail}
        return expect("/orders", code, {"sku": sku, "quantity": quantity}, body)

    def inventory_request(path):
        body = docker(
            "exec", orders, "python", "-c",
            "import sys; from urllib.request import urlopen; print(urlopen(sys.argv[1]).read().decode())",
            f"http://inventory:8000{path}",
        )
        return json.loads(body)

    with ExitStack() as cleanup:
        docker("network", "create", network)
        cleanup.callback(docker, "network", "rm", network)
        docker("volume", "create", volume)
        cleanup.callback(docker, "volume", "rm", volume)

        docker("create", "--name", pg, "--network", network, "--network-alias", "postgres",
               "-e", "POSTGRES_DB=orders", "-e", "POSTGRES_USER=orders", "-e", "POSTGRES_PASSWORD",
               "-v", f"{volume}:/var/lib/postgresql/data", "postgres:16-alpine", env=env)
        cleanup.callback(docker, "rm", "-f", pg)
        docker("cp", str(SCHEMA), f"{pg}:/docker-entrypoint-initdb.d/{SCHEMA.name}")
        docker("start", pg)
        wait_for("PostgreSQL", lambda: docker("exec", pg, "pg_isready", "-h", "127.0.0.1"))
        version = sql("SHOW server_version")
        assert version.startswith("16.") and docker("port", pg) == ""
        print(f"PostgreSQL {version}, no published ports", flush=True)

        docker("create", "--name", inventory, "--network", network, "--network-alias", "inventory",
               inventory_image)
        cleanup.callback(docker, "rm", "-f", inventory)
        docker("start", inventory)

        docker("create", "--name", orders, "--network", network, "-p", "127.0.0.1:8003:8000",
               "-e", "POSTGRES_PASSWORD", "-e", "INVENTORY_TIMEOUT_SECONDS=1",
               "-e", "POSTGRES_STATEMENT_TIMEOUT_MS=750", orders_image, env=env)
        cleanup.callback(docker, "rm", "-f", orders)
        docker("start", orders)
        wait_for("Orders", lambda: request("/ready")[0] == 200)
        wait_for("Inventory", lambda: inventory_request("/health")["status"] == "ok")
        uid = docker("exec", orders, "id", "-u")
        assert uid != "0" and docker("port", orders, "8000/tcp") == "127.0.0.1:8003"
        print(f"Orders runtime UID {uid}, {docker('exec', orders, 'python', '--version')}", flush=True)

        health = {"status": "ok", "service": "orders"}
        expect("/health", 200, body=health)
        expect("/ready", 200, body={"status": "ready", "service": "orders"})
        post("SKU-999", 1, 404, "Unknown product")
        post("SKU-003", 1, 409, "Insufficient stock")
        post("SKU-001", 11, 409, "Insufficient stock")
        invalid = post("SKU-001", 0, 422)
        assert invalid["detail"][0]["loc"] == ["body", "quantity"]
        check_rows(0)

        created = post("SKU-001", 10, 201)
        order_id = UUID(created["id"])
        order_path = f"/orders/{order_id}"
        created_at = datetime.fromisoformat(created["created_at"])
        assert created_at.tzinfo is not None
        assert (created["sku"], created["quantity"], created["status"]) == ("SKU-001", 10, "accepted")
        row = sql("SELECT id, sku, quantity, status, created_at FROM orders")
        print(f"Committed PostgreSQL row: {row}", flush=True)
        db_id, sku, quantity, status, timestamp = row.split("|")
        assert (db_id, sku, quantity, status) == (str(order_id), "SKU-001", "10", "accepted")
        assert datetime.fromisoformat(timestamp) == created_at
        stock = inventory_request("/inventory/SKU-001")
        assert stock == {"sku": "SKU-001", "name": "Laptop", "available_quantity": 10}
        print(f"Inventory after creation: {json.dumps(stock)}", flush=True)
        expect(order_path, 200, body=created)
        expect(f"/orders/{uuid4()}", 404, body={"detail": "Order not found"})

        docker("restart", orders)
        wait_for("Orders after restart", lambda: request("/ready")[0] == 200)
        expect(order_path, 200, body=created)
        check_rows(1)

        # The second insert succeeds before a deferred constraint rejects it at COMMIT.
        sql("ALTER TABLE orders ADD CONSTRAINT verify_commit UNIQUE (sku) DEFERRABLE INITIALLY DEFERRED")
        post("SKU-001", 1, 500, "Database operation failed")
        check_rows(1)
        sql("ALTER TABLE orders DROP CONSTRAINT verify_commit")

        # An insert would otherwise succeed after the trigger sleeps for two seconds.
        sql("""
            CREATE FUNCTION verify_slow_insert() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_sleep(2);
                RETURN NEW;
            END;
            $$
        """)
        sql("CREATE TRIGGER verify_slow_insert BEFORE INSERT ON orders "
            "FOR EACH ROW EXECUTE FUNCTION verify_slow_insert()")
        post("SKU-002", 1, 503, "Database unavailable")
        check_rows(1)
        sql("DROP TRIGGER verify_slow_insert ON orders")
        sql("DROP FUNCTION verify_slow_insert()")
        expect(order_path, 200, body=created)

        docker("stop", pg)
        expect("/health", 200, body=health)
        expect("/ready", 503, body={"detail": "Database unavailable"})
        post("SKU-002", 1, 503, "Database unavailable")
        expect(order_path, 503, body={"detail": "Database unavailable"})
        docker("start", pg)
        wait_for("PostgreSQL after restart", lambda: request("/ready")[0] == 200)
        expect(order_path, 200, body=created)
        check_rows(1)

        docker("stop", inventory)
        expect("/health", 200, body=health)
        expect("/ready", 200, body={"status": "ready", "service": "orders"})
        post("SKU-001", 1, 503, "Inventory service unavailable")
        check_rows(1)

        docker("create", "--name", faults, "--network", network, "--network-alias", "inventory",
               "--entrypoint", "python", orders_image, "-u", "-c", FAULT_SERVER)
        cleanup.callback(docker, "rm", "-f", faults)
        docker("start", faults)
        wait_for("Inventory fault server", lambda: inventory_request("/BAD")["sku"] == "BAD")
        post("BAD", 1, 502, "Invalid inventory response")
        post("SLOW", 1, 504, "Inventory request timed out")
        check_rows(1)

    print("Docker integration verification passed and temporary resources were removed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orders-image", default="infrasentinel-orders")
    parser.add_argument("--inventory-image", default="infrasentinel-inventory")
    args = parser.parse_args()
    verify(args.orders_image, args.inventory_image)
