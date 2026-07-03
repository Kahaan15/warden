# Seeds the target postgres database with schema and initial rows

Write-Host "Waiting for Postgres to be ready..."
while ($true) {
    $ready = docker exec target_postgres pg_isready -U target -d targetdb 2>$null
    if ($LASTEXITCODE -eq 0) {
        break
    }
    Start-Sleep -Seconds 1
}

Write-Host "Creating schema and seeding data..."
$sql = @"
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(100) NOT NULL
);

INSERT INTO users (name, email) VALUES
('Alice SRE', 'alice@warden.local'),
('Bob Chaos', 'bob@warden.local');
"@

# Run psql command
$sql | docker exec -i target_postgres psql -U target -d targetdb

Write-Host "Target stack seeded successfully!"
