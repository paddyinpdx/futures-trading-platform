#!/bin/bash
# Initialize database with base schema + all migrations
# This mirrors how production works: init.sql as base, then migrations applied in order

set -e

echo "=== Initializing database with base schema ==="
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -f /sql/init.sql

echo "=== Applying migrations ==="
# Run all .sql migrations in numeric order
for migration in /sql/migrations/*.sql; do
    if [ -f "$migration" ]; then
        echo "Applying: $(basename "$migration")"
        psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -f "$migration"
    fi
done

# Load seed data if available (for test environments)
if [ -f "/sql/seed_data.sql" ]; then
    echo "=== Loading seed data ==="
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -f /sql/seed_data.sql
fi

echo "=== Database initialization complete ==="
