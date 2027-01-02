# InfraSentinel

An intelligent infrastructure reliability and incident response platform.

## Objective

Detect, investigate and safely remediate incidents
in distributed applications.

## Status

Under development. Milestone 02 adds Inventory. Milestone 03 adds Orders and PostgreSQL persistence. Milestone 04 adds the API Gateway. Milestone 05 runs the full stack with Docker Compose.

## Run with Docker Compose

From the repository root, copy the configuration template if `.env` does not
exist. Open `.env` locally and set a nonempty `POSTGRES_PASSWORD`. Git ignores
`.env`. For passwords containing `$`, use single quotes in the dotenv file to
keep the value literal.

```sh
test -e .env || cp .env.example .env
```

Validate the configuration without rendering interpolated values, then build
and wait for the four services to become healthy.

```sh
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
docker compose logs
```

The Gateway binds to `127.0.0.1:8001` by default. Inventory, Orders, and
PostgreSQL communicate over the project network by service name. Each Compose
project has its own network and PostgreSQL volume. To run another project from
the same checkout, give it a distinct name with `docker compose -p <project>`
and set a distinct `GATEWAY_HOST_PORT`.

| Setting | Default | Purpose |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | Required | Shared by PostgreSQL and Orders |
| `POSTGRES_DB`, `POSTGRES_USER` | `orders`, `orders` | PostgreSQL database and user |
| `GATEWAY_HOST_PORT` | `8001` | Gateway localhost port. Set `0` to let Docker choose a free port and find it with `docker compose port gateway 8000` |
| `GATEWAY_TIMEOUT_SECONDS`, `INVENTORY_TIMEOUT_SECONDS` | `15`, `2` | Gateway and Orders HTTPX timeouts in seconds |
| `POSTGRES_CONNECT_TIMEOUT_SECONDS`, `POSTGRES_STATEMENT_TIMEOUT_MS` | `3`, `5000` | PostgreSQL connect timeout in seconds and statement timeout in milliseconds |

Compose starts Orders after Inventory's `/health` and PostgreSQL's authenticated
`SELECT 1` over TCP succeed. It starts the Gateway after Inventory and Orders
are healthy. Orders uses `/ready` to check PostgreSQL. The Gateway uses `/health`
for liveness.

```sh
curl -i http://127.0.0.1:8001/health
curl -i http://127.0.0.1:8001/inventory/SKU-001
curl -i http://127.0.0.1:8001/orders -H 'Content-Type: application/json' \
  -d '{"sku":"SKU-001","quantity":2}'
```

Retrieve the returned `id` with `GET /orders/{id}`. `docker compose down` removes
this project's containers and network and retains its PostgreSQL volume. The next
`up` reuses that volume. `docker compose down -v` also removes the project's
volume and deletes its stored orders. PostgreSQL runs `services/orders/sql` when
initializing an empty volume. Changing the database settings in `.env` applies
to initial database creation on an empty volume.

While the stack is running, `docker stats --no-stream $(docker compose ps -q)`
shows a point-in-time CPU and memory sample for the four project containers.
This measures runtime usage after builds. The values vary with traffic and
health checks.

Run the repeatable Compose verification with Python 3.11 or newer and Docker
Compose. The script uses its own project, generated password, host port, and
database volume. It checks health and port bindings, creates an order, verifies
persistence after `down` and `up`, prints a resource snapshot, and removes its
temporary project resources.

```sh
python3 tests/verify_compose.py
```

## API Gateway

The Gateway is the entry point to Inventory and Orders. It uses one reusable
HTTPX client. Orders owns request validation, stock checks, and PostgreSQL writes.

| Gateway route | Call path |
| --- | --- |
| `GET /health` | Gateway liveness response |
| `GET /inventory/{sku}` | Gateway → Inventory stock lookup |
| `POST /orders` | Gateway → Orders → Inventory stock check → PostgreSQL commit |
| `GET /orders/{id}` | Gateway → Orders → PostgreSQL lookup |

The Gateway forwards the order request body and its `Content-Type`. It preserves
documented downstream statuses and JSON bodies, including validation errors. A
Gateway connection failure returns `503` with `{"detail":"Downstream service unavailable"}`.
A Gateway timeout returns `504` with `{"detail":"Downstream request timed out"}`.
An unexpected status or invalid response returns `502` with
`{"detail":"Invalid downstream response"}`. Successful Inventory responses must
match the requested SKU and provide a nonnegative quantity. Successful Order
responses must include a UUID, positive quantity, `accepted` status, and a
timezone-aware creation timestamp. Redirects are treated as unexpected statuses.
The Gateway does not retry POSTs.

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `INVENTORY_URL` | `http://inventory:8000` | Inventory base URL |
| `ORDERS_URL` | `http://orders:8000` | Orders base URL |
| `GATEWAY_TIMEOUT_SECONDS` | `15` | Positive timeout in seconds for each HTTPX connect, read, write, and pool operation |

### Build and run the Gateway stack

From the repository root, build the three runtime images. In this stack only the
Gateway publishes a port, at `127.0.0.1:8001` mapped to container port `8000`.
The commands below use a dedicated network and PostgreSQL volume.

```bash
docker build --target runtime -t infrasentinel-gateway services/gateway
docker build --target runtime -t infrasentinel-inventory services/inventory
docker build --target runtime -t infrasentinel-orders services/orders

docker network create infrasentinel-gateway-local
docker volume create infrasentinel-gateway-local-data
read -rsp 'Local PostgreSQL password: ' gateway_local_password
printf '\n'
POSTGRES_PASSWORD="$gateway_local_password" docker run -d \
  --name infrasentinel-gateway-local-db --network infrasentinel-gateway-local \
  --network-alias postgres -e POSTGRES_DB=orders -e POSTGRES_USER=orders -e POSTGRES_PASSWORD \
  -v infrasentinel-gateway-local-data:/var/lib/postgresql/data \
  --mount "type=bind,source=$PWD/services/orders/sql,target=/docker-entrypoint-initdb.d,readonly" \
  postgres:16-alpine
docker run -d --name infrasentinel-gateway-local-inventory --network infrasentinel-gateway-local \
  --network-alias inventory infrasentinel-inventory
POSTGRES_PASSWORD="$gateway_local_password" docker run -d \
  --name infrasentinel-gateway-local-orders --network infrasentinel-gateway-local \
  --network-alias orders -e POSTGRES_PASSWORD infrasentinel-orders
unset gateway_local_password
docker run -d --name infrasentinel-gateway-local-api --network infrasentinel-gateway-local \
  -p 127.0.0.1:8001:8000 infrasentinel-gateway

curl --retry 10 --retry-connrefused --retry-delay 1 -i http://127.0.0.1:8001/health
curl -i http://127.0.0.1:8001/inventory/SKU-001
curl -i http://127.0.0.1:8001/orders -H 'Content-Type: application/json' \
  -d '{"sku":"SKU-001","quantity":2}'
```

Use the returned `id` at `GET http://127.0.0.1:8001/orders/{id}`. Remove the
manual containers and network with the following commands.

```sh
docker rm -f infrasentinel-gateway-local-api infrasentinel-gateway-local-orders \
  infrasentinel-gateway-local-inventory infrasentinel-gateway-local-db
docker network rm infrasentinel-gateway-local
```

The orders remain in `infrasentinel-gateway-local-data`. Remove that volume only
to discard the local orders.

### Gateway tests

```sh
docker build --target test -t infrasentinel-gateway-test services/gateway
docker run --rm --network none infrasentinel-gateway-test
python3 services/gateway/tests/verify_integration.py
```

The integration runner requires the three runtime images and a free localhost
port `8001`. It starts the real services, verifies committed order creation and
retrieval, exercises Gateway transport failures, and removes its temporary
containers, network, and volume.

### Gateway limitations

- Routes forward JSON through fixed service URLs. The Gateway buffers request
  and response bodies and does not forward arbitrary headers or query parameters.
- `/health` reports Gateway liveness only. A timeout on order creation leaves the
  outcome unknown to the caller. Retrying the POST can create an additional order.
- Authentication and rate limiting are outside this milestone.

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
