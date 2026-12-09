#!/bin/sh
set -eu

if [ "$#" -eq 1 ]; then
  case "$1" in
    migrate|validate|history) command="$1" ;;
    *) echo "only Flyway info, validate, history, and migrate commands are permitted" >&2; exit 64 ;;
  esac
elif [ "$#" -eq 2 ] && [ "$1" = "info" ] && [ "$2" = "-outputType=json" ]; then
  command=info
else
  echo "only Flyway info, validate, history, and migrate commands are permitted" >&2
  exit 64
fi

: "${DB_URL:?DB_URL is required}"
: "${DB_USERNAME:?DB_USERNAME is required}"
: "${DB_PASSWORD:?DB_PASSWORD is required}"
: "${FLYWAY_CLI_VERSION:?FLYWAY_CLI_VERSION is required}"
: "${FLYWAY_SCHEMA:?FLYWAY_SCHEMA is required}"

if [ "$command" = "migrate" ]; then
  : "${MIGRATION_TARGET_VERSION:?MIGRATION_TARGET_VERSION is required for migrate}"
  : "${MIGRATION_EXECUTION_ROLE:?MIGRATION_EXECUTION_ROLE is required for migrate}"
  printf '%s\n' "$MIGRATION_TARGET_VERSION" | grep -Eq '^(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*))*$' \
    || { echo "MIGRATION_TARGET_VERSION must use canonical numeric notation" >&2; exit 64; }
  case "$MIGRATION_EXECUTION_ROLE" in
    ''|*[!a-zA-Z0-9_]*) echo "MIGRATION_EXECUTION_ROLE must be a SQL role identifier" >&2; exit 64 ;;
  esac
  [ "${#MIGRATION_EXECUTION_ROLE}" -le 63 ] || { echo "MIGRATION_EXECUTION_ROLE is too long" >&2; exit 64; }
fi

case "$DB_URL" in
  jdbc:postgresql://*) ;;
  *) echo "DB_URL must be a PostgreSQL JDBC URL" >&2; exit 64 ;;
esac

version_output=$(/flyway/flyway -v 2>&1)
case "$version_output" in
  *"${FLYWAY_CLI_VERSION}"*) ;;
  *) echo "Flyway CLI version does not match release metadata" >&2; exit 65 ;;
esac

export FLYWAY_URL="$DB_URL"
export FLYWAY_USER="$DB_USERNAME"
export FLYWAY_PASSWORD="$DB_PASSWORD"
export FLYWAY_SCHEMAS="$FLYWAY_SCHEMA"
export FLYWAY_TABLE=flyway_schema_history
export FLYWAY_LOCATIONS=filesystem:/flyway/sql
export FLYWAY_IGNORE_MIGRATION_PATTERNS='repeatable:missing'
export FLYWAY_BASELINE_ON_MIGRATE=false
export FLYWAY_CLEAN_DISABLED=true
export FLYWAY_VALIDATE_MIGRATION_NAMING=true

if [ "$command" = "history" ]; then
  case "$FLYWAY_SCHEMA" in
    ''|*[!a-zA-Z0-9_]*) echo "FLYWAY_SCHEMA must be a SQL identifier" >&2; exit 64 ;;
  esac
  [ "${#FLYWAY_SCHEMA}" -le 63 ] || { echo "FLYWAY_SCHEMA is too long" >&2; exit 64; }
  export PGPASSWORD="$DB_PASSWORD"
  postgres_url=${DB_URL#jdbc:}
  relation_query="SELECT to_regclass('${FLYWAY_SCHEMA}.flyway_schema_history') IS NOT NULL"
  table_exists=$(/usr/bin/psql --no-psqlrc --dbname "$postgres_url" --username "$DB_USERNAME" \
    --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 --command "$relation_query")
  if [ "$table_exists" != "t" ]; then
    [ "$table_exists" = "f" ] || { echo "Could not inspect Flyway schema history" >&2; exit 65; }
    printf '[]\n'
    exit 0
  fi
  query="SELECT COALESCE(json_agg(json_build_object('version',version,'description',description,'type',type,'script',script,'checksum',checksum,'success',success) ORDER BY installed_rank),'[]'::json)::text FROM ${FLYWAY_SCHEMA}.flyway_schema_history"
  exec /usr/bin/psql --no-psqlrc --dbname "$postgres_url" --username "$DB_USERNAME" \
    --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 --command "$query"
fi

if [ "$command" = "info" ]; then
  exec /flyway/flyway info -outputType=json
fi
if [ "$command" = "validate" ]; then
  exec /flyway/flyway "-ignoreMigrationPatterns=repeatable:missing,versioned:pending" validate
fi
if [ "$command" = "migrate" ]; then
  export FLYWAY_TARGET="$MIGRATION_TARGET_VERSION"
  init_sql_option="SET ROLE \"${MIGRATION_EXECUTION_ROLE}\""
  exec /flyway/flyway "-initSql=${init_sql_option}" migrate
fi
exec /flyway/flyway "$command"
