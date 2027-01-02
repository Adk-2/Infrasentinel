# InfraSentinel

An intelligent infrastructure reliability and incident response platform.

## Objective

Detect, investigate and safely remediate incidents
in distributed applications.

## Status

Under development. Milestone 02 adds Inventory. Milestone 03 adds Orders and PostgreSQL persistence.

## Inventory service

`GET /health` reports service health. `GET /inventory/{sku}` returns the SKU,
product name, and available quantity. The read-only stock contains `SKU-001`
(Laptop, 10), `SKU-002` (Keyboard, 25), and `SKU-003` (Monitor, 0). A known SKU
with zero stock returns HTTP 200. Unknown SKUs return HTTP 404.

Build and run the Python 3.12 runtime image from the repository root.

```sh
docker build --target runtime -t infrasentinel-inventory services/inventory
docker run --rm -d --name infrasentinel-inventory -p 127.0.0.1:8002:8000 infrasentinel-inventory
curl --retry 10 --retry-connrefused --retry-delay 1 -i http://127.0.0.1:8002/health
curl -i http://127.0.0.1:8002/inventory/SKU-001
docker stop infrasentinel-inventory
```

Build and run the automated tests in a separate container.

```sh
docker build --target test -t infrasentinel-inventory-test services/inventory
docker run --rm --network none infrasentinel-inventory-test
```

## Order Service

Orders is an independent FastAPI service. It uses HTTPX to query Inventory and
Psycopg 3 to query PostgreSQL 16. Inventory retains its read-only stock list.

| Endpoint | Call path |
| --- | --- |
| `GET /health` | FastAPI returns liveness directly |
| `GET /ready` | FastAPI → repository → PostgreSQL `SELECT 1` |
| `POST /orders` | FastAPI validates the request → order service → Inventory `GET /inventory/{sku}` → stock check → repository `INSERT … RETURNING` → database commit → HTTP 201 |
| `GET /orders/{id}` | FastAPI validates the UUID → order service → repository → PostgreSQL lookup |

An order request contains a nonblank `sku` and a positive JSON integer `quantity`.
An accepted order contains `id` (UUID), `sku`, `quantity`, `status` (`accepted`),
and `created_at` (a timezone-aware timestamp). HTTP 404 indicates an unknown SKU
or order. HTTP 409 indicates insufficient stock. HTTP 422 indicates invalid input.
HTTP 500 indicates an unexpected database error, such as a schema error or a
constraint violation at commit. HTTP 502 indicates an invalid or unexpected
Inventory response. HTTP 503 indicates an Inventory connectivity failure, an
Inventory HTTP 503, or database unavailability, including a canceled statement.
HTTP 504 indicates a timeout in the Inventory request.

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `INVENTORY_URL` | `http://inventory:8000` | Inventory base URL |
| `INVENTORY_TIMEOUT_SECONDS` | `2` | Positive HTTPX timeout in seconds for connect, read, write, and pool operations |
| `POSTGRES_HOST` | `postgres` | PostgreSQL hostname |
| `POSTGRES_PORT` | `5432` | PostgreSQL port on the service network |
| `POSTGRES_DB` | `orders` | Database name |
| `POSTGRES_USER` | `orders` | Database user |
| `POSTGRES_PASSWORD` | Required | Password shared with the PostgreSQL container for local testing |
| `POSTGRES_CONNECT_TIMEOUT_SECONDS` | `3` | libpq connection timeout in seconds, with a minimum of `2` |
| `POSTGRES_STATEMENT_TIMEOUT_MS` | `5000` | PostgreSQL time limit per statement on each Orders connection, from `1` to `2147483647` milliseconds |

### Build and run locally

Run these commands from the repository root in Bash. This creates a dedicated
network and volume. Orders runs as a non-root user on container port `8000`,
published at `127.0.0.1:8003`. Inventory and PostgreSQL are reachable inside
the network. PostgreSQL initializes the schema from `services/orders/sql` when
its data volume is empty.

```bash
docker build --target runtime -t infrasentinel-inventory services/inventory
docker build --target runtime -t infrasentinel-orders services/orders

docker network create infrasentinel-orders-local
docker volume create infrasentinel-orders-local-data
read -rsp 'Local PostgreSQL password: ' orders_local_password
printf '\n'
POSTGRES_PASSWORD="$orders_local_password" docker run -d \
  --name infrasentinel-orders-local-db --network infrasentinel-orders-local \
  --network-alias postgres -e POSTGRES_DB=orders -e POSTGRES_USER=orders \
  -e POSTGRES_PASSWORD \
  -v infrasentinel-orders-local-data:/var/lib/postgresql/data \
  --mount "type=bind,source=$PWD/services/orders/sql,target=/docker-entrypoint-initdb.d,readonly" \
  postgres:16-alpine
docker run -d --name infrasentinel-orders-local-inventory \
  --network infrasentinel-orders-local --network-alias inventory infrasentinel-inventory
POSTGRES_PASSWORD="$orders_local_password" docker run -d --name infrasentinel-orders-local-api \
  --network infrasentinel-orders-local -p 127.0.0.1:8003:8000 \
  -e POSTGRES_PASSWORD infrasentinel-orders
unset orders_local_password

curl --retry 10 --retry-connrefused --retry-delay 1 -i http://127.0.0.1:8003/ready
curl -i http://127.0.0.1:8003/health
curl -i http://127.0.0.1:8003/orders -H 'Content-Type: application/json' \
  -d '{"sku":"SKU-001","quantity":2}'
```

Use the returned `id` at `GET http://127.0.0.1:8003/orders/{id}`. Run
`docker restart infrasentinel-orders-local-api` and repeat the lookup to check
persistence. To remove the manual containers and network, run the following.

```sh
docker rm -f infrasentinel-orders-local-api infrasentinel-orders-local-inventory infrasentinel-orders-local-db
docker network rm infrasentinel-orders-local
```

The local orders remain in `infrasentinel-orders-local-data`. To discard those
orders, run `docker volume rm infrasentinel-orders-local-data`.

### Tests

Build the Python 3.12 test target and run the mocked unit tests without networking.
The Docker targets install pinned direct dependencies in a virtual environment and
run `pip check` during the build.

```sh
docker build --target test -t infrasentinel-orders-test services/orders
docker run --rm --network none infrasentinel-orders-test
```

With both runtime images built and localhost port `8003` available, run the Docker
integration checks from the host. The script creates a temporary network, volume,
and containers. It uses the real Inventory and PostgreSQL services and a temporary
HTTP fixture for malformed and slow Inventory responses. It checks the stored row
directly, exercises a commit-time database failure and a PostgreSQL statement
timeout, and removes its resources on exit.

```sh
python3 services/orders/tests/verify_integration.py
```

### Known limitations

- Availability is checked per request. Orders do not reserve or deduct stock, so
  multiple accepted orders can exceed the advertised quantity in aggregate.
- Each database operation opens a connection. `/ready` checks connectivity only.
- Repeating a valid POST can create additional orders after a retry. This API has
  no idempotency key, authentication, or order lifecycle beyond `accepted`.
- Schema initialization targets empty PostgreSQL volumes. Schema upgrades would
  require applying migrations separately.
