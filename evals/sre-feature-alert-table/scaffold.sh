#!/bin/sh
. "$(dirname "$0")/../fixtures/setup.sh"
mkdir -p docs/product docs/operations/alerts
cat > docs/product/prd.md <<'EOF'
# PRD: Order export for shop.example

Shop owners download a nightly export of their orders to reconcile their books.

## Non-functional requirements
- The export for day D is ready in the owner's download area by 06:00 local time on day D+1.
- Owners and the partner accounting app read orders through the public API (`api.shop.example`).
- Card payments are confirmed by the payment provider (`pay.example`) before an order is exported.
EOF
cat > docs/architecture/architecture.md <<'EOF'
# Architecture: order export

- Nightly export job: runs at 02:00, reads the orders of the day and writes one file per shop to the storage bucket `exports-prod`. It logs `export_job_done` with a count on success and `export_job_failed` on a failed run. A failed run is retried once at 03:00.
- Public API `api.shop.example`: serves orders to owners and the accounting app. The load balancer exposes the request count and the 5xx count. A synthetic probe calls `GET /v1/orders?limit=1` every 5 minutes.
- Payment confirmation: the API calls `pay.example` for each card order. The client logs the provider status code. A confirmation that fails after retries leaves the order unpaid in the export.
- Storage bucket `exports-prod`: quota 100 GB. Export files add about 2 GB per day and nothing removes them yet, so use grows without a ceiling. The platform exposes `bucket/used_bytes`.
- A lifecycle rule deletes export files older than 7 days. The platform says deletion may run up to one day late. Nobody reads files older than 7 days.
- Environments: `dev` and `prod`.
EOF
