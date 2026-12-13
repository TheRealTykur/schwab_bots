#!/bin/sh
# Loads an env file (default: /data/schwab.env) into the environment before
# running the bot, for container tools that have no --env-file equivalent
# (e.g. the UGOS Docker app's "Environment variable" list is key/value pairs
# only). Accepts plain KEY=VALUE lines, blank lines, '#' comments, an
# optional leading 'export ', and values wrapped in matching single or
# double quotes (stripped on load).
#
# Precedence: a variable already set in the container's own environment
# (docker run -e, --env-file, or the GUI's own env-var list) is NEVER
# overridden by the file -- same precedence Docker itself uses between -e
# and --env-file. So mounting this file is purely additive: it fills in
# whatever isn't already set, and setting a var the normal way still wins.
#
# Missing file -> skipped silently, so this is a no-op for setups (systemd,
# cron) that already pass credentials via --env-file or -e.
set -eu

ENV_FILE="${SCHWAB_ENV_FILE:-/data/schwab.env}"

if [ -f "$ENV_FILE" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      ''|'#'*) continue ;;
    esac
    case "$line" in
      'export '*) line="${line#export }" ;;
    esac
    case "$line" in
      *=*) ;;
      *) continue ;;
    esac

    key="${line%%=*}"
    value="${line#*=}"
    key="$(printf '%s' "$key" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"

    case "$key" in
      [A-Za-z_]*) ;;
      *) continue ;;
    esac

    case "$value" in
      \"*\") value="${value#\"}"; value="${value%\"}" ;;
      \'*\') value="${value#\'}"; value="${value%\'}" ;;
    esac

    eval "already_set=\${${key}+set}"
    if [ "${already_set:-}" != "set" ]; then
      export "${key}=${value}"
    fi
  done < "$ENV_FILE"
fi

exec python -m container.entrypoint "$@"
