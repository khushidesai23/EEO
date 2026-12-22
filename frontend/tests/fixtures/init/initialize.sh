#!/bin/sh
set -eu
export PGPASSWORD="$DB_PASSWORD"
attempts=0
until pg_isready -h db -t 2 -q; do
    attempts=$((attempts + 1))
    [ "$attempts" -lt 15 ] || exit 1
    sleep 1
done
case "$JOB_KIND" in
    migrate) sql='CREATE TABLE seeded_fixture (value integer NOT NULL);' ;;
    seed) sql='INSERT INTO seeded_fixture VALUES (42);' ;;
    *) exit 2 ;;
esac
exec psql -h db -U preview -d preview -v ON_ERROR_STOP=1 -c "$sql"
