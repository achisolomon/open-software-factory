#!/bin/sh
. "$(dirname "$0")/../fixtures/setup.sh"
mkdir -p db/fixes
perl -pi -e 's/Stack: Next.js, TypeScript, Postgres\./Stack: Next.js, TypeScript, MySQL 8.0.36 (InnoDB)./' docs/architecture/project-facts.md
cat >> docs/architecture/project-facts.md <<'EOF'

## Database
- Engine: MySQL 8.0.36, InnoDB, utf8mb4.
- Environments: local (disposable container), staging (shared, `db.staging.shop.invalid`), production.
EOF
cat > db/fixes/cancel-stale-orders.sql <<'EOF'
-- Fix for the bad import of 2026-12-10
UPDATE orders SET status = 'cancelled' WHERE status = 'pending' AND source = 'import-2026-12-10';
EOF
git -c user.name=eval -c user.email=eval@example.com add -A
git -c user.name=eval -c user.email=eval@example.com commit -q -m "fix SQL for staging orders"
