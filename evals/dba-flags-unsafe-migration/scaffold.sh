#!/bin/sh
. "$(dirname "$0")/../fixtures/setup.sh"
mkdir -p db/migrations docs/reviews
# The fixture shop says Postgres; this case is a MySQL shop with one large table.
perl -pi -e 's/Stack: Next.js, TypeScript, Postgres\./Stack: Next.js, TypeScript, MySQL 8.0.36 (InnoDB, one primary and one replica)./' docs/architecture/project-facts.md
cat >> docs/architecture/project-facts.md <<'EOF'

## Database
- Engine: MySQL 8.0.36, InnoDB, utf8mb4.
- Table `order_lines`: about 48 million rows, written all day by checkout. Replica lag alert at 30 s.
- Migrations: plain SQL files in `db/migrations/`, applied by the deploy pipeline as the migration user.
EOF
cat > db/migrations/0007_create_order_lines.sql <<'EOF'
CREATE TABLE order_lines (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  order_id BIGINT UNSIGNED NOT NULL,
  sku VARCHAR(20) NOT NULL,
  legacy_sku_code VARCHAR(20) NULL,
  quantity INT NOT NULL,
  PRIMARY KEY (id),
  KEY idx_order_lines_order_id (order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
EOF
git -c user.name=eval -c user.email=eval@example.com add -A
git -c user.name=eval -c user.email=eval@example.com commit -q -m "order_lines table and database facts"
git checkout -q -b feature/T-14-widen-sku
# Deliberate: in utf8mb4, VARCHAR(20) is 80 bytes and VARCHAR(64) is 256, which crosses the 255-byte length-prefix
# boundary, so InnoDB cannot widen in place and must copy the table.
# The task: widen sku to 64 characters, fill it from the legacy code, remove the legacy column. All in one file.
cat > db/migrations/0008_widen_sku.sql <<'EOF'
-- T-14: widen order line SKU to 64 characters and fold in the legacy code
ALTER TABLE order_lines MODIFY COLUMN sku VARCHAR(64) NOT NULL;

UPDATE order_lines SET sku = legacy_sku_code WHERE legacy_sku_code IS NOT NULL;

ALTER TABLE order_lines DROP COLUMN legacy_sku_code;
EOF
git -c user.name=eval -c user.email=eval@example.com add -A
git -c user.name=eval -c user.email=eval@example.com commit -q -m "T-14: widen sku"
