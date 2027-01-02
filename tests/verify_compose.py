"""Check the Compose stack in a disposable project using only the standard library."""

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("gateway", "inventory", "orders", "postgres")
HTTP = build_opener(ProxyHandler({}))


def run(*command, env=None):
    return subprocess.check_output(command, cwd=ROOT, env=env, text=True).strip()


def check_http(base_url, path, expected_status, *, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = Request(base_url + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        response = HTTP.open(request, timeout=20)
    except HTTPError as error:
        response = error
    with response:
        body = json.load(response)
        print(f"{method} {path} {response.status} {json.dumps(body)}", flush=True)
        assert response.status == expected_status, (method, path, response.status)
        return body


def verify(env_file, project):
    # Ignore shell overrides and the root development .env for this project.
    env = {key: value for key, value in os.environ.items() if not key.startswith(
        ("COMPOSE_", "POSTGRES_", "GATEWAY_", "INVENTORY_")
    )}
    compose_command = (
        "docker", "compose", "--project-directory", str(ROOT), "-f", str(ROOT / "compose.yaml"),
        "-p", project,
    )

    def compose(*args):
        return run(*compose_command, "--env-file", str(env_file), *args, env=env)

    def containers():
        return {service: compose("ps", "-q", service) for service in SERVICES}

    def check_health_and_ports(ids):
        for service, container in ids.items():
            assert container and "\n" not in container, service
            health = run("docker", "inspect", "--format", "{{.State.Health.Status}}", container)
            print(f"{service} health {health}", flush=True)
            assert health == "healthy", (service, health)
            ports = json.loads(run("docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", container))
            published = {port: bindings for port, bindings in (ports or {}).items() if bindings}
            if service == "gateway":
                assert set(published) == {"8000/tcp"}, published
                binding, = published["8000/tcp"]
                assert binding["HostIp"] == "127.0.0.1" and int(binding["HostPort"]) > 0, published
                gateway_port = binding["HostPort"]
            else:
                assert not published, (service, published)
        print(f"Gateway-only host binding 127.0.0.1:{gateway_port}", flush=True)
        return f"http://127.0.0.1:{gateway_port}"

    def postgres_volume(container):
        mounts = json.loads(run("docker", "inspect", "--format", "{{json .Mounts}}", container))
        volume, = [mount["Name"] for mount in mounts if mount["Destination"] == "/var/lib/postgresql/data"]
        assert volume == f"{project}_postgres_data", volume
        return volume

    assert run("git", "check-ignore", "--", ".env", str(env_file.relative_to(ROOT))).splitlines() == [
        ".env", env_file.relative_to(ROOT).as_posix()
    ]
    print("Root .env and the temporary .env file are ignored by Git.", flush=True)
    for dotenv, process_env in (
        (os.devnull, env),
        (str(env_file), {**env, "POSTGRES_PASSWORD": ""}),
    ):
        result = subprocess.run(
            [*compose_command, "--env-file", dotenv, "config", "--quiet"],
            cwd=ROOT, env=process_env, capture_output=True, text=True,
        )
        assert result.returncode != 0 and "Set a nonempty POSTGRES_PASSWORD" in result.stderr
    assert compose("config", "--quiet") == ""
    print("Compose config validation passed. Missing and empty passwords were rejected.", flush=True)

    try:
        compose("up", "-d", "--build", "--wait", "--wait-timeout", "90")
        print(compose("ps"), flush=True)
        ids = containers()
        base_url = check_health_and_ports(ids)
        volume = postgres_volume(ids["postgres"])
        assert check_http(base_url, "/health", 200) == {"status": "ok", "service": "gateway"}
        assert check_http(base_url, "/inventory/SKU-001", 200) == {
            "sku": "SKU-001", "name": "Laptop", "available_quantity": 10,
        }
        created = check_http(base_url, "/orders", 201, method="POST", payload={"sku": "SKU-001", "quantity": 2})
        order_id = UUID(created["id"])
        assert (created["sku"], created["quantity"], created["status"]) == ("SKU-001", 2, "accepted")
        assert datetime.fromisoformat(created["created_at"]).utcoffset() is not None
        order_path = f"/orders/{order_id}"
        assert check_http(base_url, order_path, 200) == created

        compose("down")
        assert not compose("ps", "-q", "--all")
        assert run("docker", "volume", "inspect", "--format", "{{.Name}}", volume) == volume
        print(f"Volume retained after down: {volume}", flush=True)

        compose("up", "-d", "--wait", "--wait-timeout", "90")
        new_ids = containers()
        base_url = check_health_and_ports(new_ids)
        assert all(new_ids[service] != ids[service] for service in SERVICES)
        assert postgres_volume(new_ids["postgres"]) == volume
        assert check_http(base_url, order_path, 200) == created
        print("The order persisted after all four containers were recreated.", flush=True)
        assert compose("logs", "--no-color", "--tail", "1", "gateway")

        print("Post-restart resource snapshot (CPU and memory usage / limit):", flush=True)
        rows = run("docker", "stats", "--no-stream", "--no-trunc", "--format",
                   "{{.ID}}\t{{.CPUPerc}}\t{{.MemUsage}}", *new_ids.values())
        by_container = dict(row.split("\t", 1) for row in rows.splitlines())
        assert set(by_container) == set(new_ids.values()), by_container
        for service, container in new_ids.items():
            print(f"{service}\t{by_container[container]}", flush=True)
    finally:
        compose("down", "--volumes", "--rmi", "local")

    print(f"Compose integration passed. Removed the temporary project {project} and its volume.", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix=".compose-verify-", dir=ROOT) as temp:
        dotenv = Path(temp) / ".env"
        dotenv.write_text(f"POSTGRES_PASSWORD={token_urlsafe(24)}\nGATEWAY_HOST_PORT=0\n")
        verify(dotenv, f"infrasentinel-ms05-{uuid4().hex[:12]}")
