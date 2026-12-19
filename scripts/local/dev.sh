#!/bin/sh
# Local trAIner environment (compose.local.yaml). Run from anywhere inside the repository.
set -eu
cd "$(git rev-parse --show-toplevel)"
compose() { docker compose -f compose.local.yaml "$@"; }
case "${1:-help}" in
  up)       compose up -d --build && echo "Web: http://localhost:8000  (Chrome or Firefox)";;
  migrate)  compose run --rm migrate;;
  account)  compose run --rm backend python -m scripts.manage_web_account create \
              --owner-id "${LOCAL_OWNER_ID:-local-dev}" --email "${2:-local@example.test}";;
  logs)     compose logs -f backend;;
  psql)     compose exec postgres psql -U trainer -d trainer;;
  down)     compose down;;
  reset)    printf "This deletes the local database (volume trainer_local_pg). Type yes: "; read answer
            [ "$answer" = "yes" ] && compose down -v;;
  *)        echo "usage: scripts/local/dev.sh up|migrate|account [email]|logs|psql|down|reset";;
esac
