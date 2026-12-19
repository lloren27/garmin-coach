#!/bin/sh
# Applies apps/bot/migrations/*.sql in name order, once each, recording them in local_schema_migrations.
# Local development only (compose.local.yaml). Production migrations are still applied by hand.
set -eu
psql -v ON_ERROR_STOP=1 -q -c "create table if not exists local_schema_migrations (name text primary key, applied_at timestamptz not null default now())"
for file in $(ls /migrations/*.sql | sort); do
  name=$(basename "$file")
  done=$(psql -tA -c "select 1 from local_schema_migrations where name = '$name'")
  if [ "$done" = "1" ]; then
    continue
  fi
  echo "Applying $name"
  psql -v ON_ERROR_STOP=1 -q -1 -f "$file"
  psql -v ON_ERROR_STOP=1 -q -c "insert into local_schema_migrations(name) values ('$name')"
done
echo "Migrations up to date"
