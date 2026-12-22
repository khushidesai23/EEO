#!/bin/sh
# Run inside the disposable Compose PostgreSQL container after migrations.
set -eu
[ "${EEO_RESTORE_DRILL:-}" = "1" ] || {
    printf '%s\n' 'Restore drill requires EEO_RESTORE_DRILL=1 in a disposable database container.' >&2
    exit 2
}
: "${POSTGRES_USER:?}" "${POSTGRES_DB:?}"
source_db=$POSTGRES_DB
restore_db="eeo_restore_$$"
archive=$(mktemp)
created=0
cleanup() {
    if [ "$created" = "1" ]; then
        dropdb --username="$POSTGRES_USER" "$restore_db"
    fi
    rm -f "$archive"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

fingerprint() {
    psql -X -At -v ON_ERROR_STOP=1 --username="$POSTGRES_USER" --dbname="$1" -c '
      SELECT version_num FROM alembic_version ORDER BY version_num;
      SELECT count(*) FROM projects;
      SELECT count(*) FROM build_runs;
      SELECT count(*) FROM preview_requests;
      SELECT count(*) FROM audit_events;
    '
}

before=$(fingerprint "$source_db")
pg_dump --username="$POSTGRES_USER" --format=custom --file="$archive" "$source_db"
createdb --username="$POSTGRES_USER" --template=template0 "$restore_db"
created=1
pg_restore --username="$POSTGRES_USER" --no-owner --exit-on-error --dbname="$restore_db" "$archive"
after=$(fingerprint "$restore_db")
[ "$before" = "$after" ] || {
    printf '%s\n' 'Restored revision or control-plane row counts differ.' >&2
    exit 1
}
printf '%s\n' 'Restore passed: Alembic revision and control-plane row counts match.'
