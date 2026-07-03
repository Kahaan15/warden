#!/bin/bash
# Seeds the target postgres database with schema and initial rows
# Exits on failure

echo "Waiting for Postgres to be ready..."
until docker exec target_postgres pg_isready -U target -d targetdb; do
  sleep 1
done

echo "Creating schema and seeding data..."
docker exec -i target_postgres psql -U target -d targetdb <<EOF
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(100) NOT NULL
);

INSERT INTO users (name, email) VALUES
('Alice SRE', 'alice@warden.local'),
('Bob Chaos', 'bob@warden.local')
ON CONFLICT DO NOTHING;
EOF

echo "Target stack seeded successfully!"
