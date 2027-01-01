# InfraSentinel

An intelligent infrastructure reliability and incident response platform.

## Objective

Detect, investigate and safely remediate incidents
in distributed applications.

## Status

Under development. Milestone 02 adds the Inventory microservice.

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
