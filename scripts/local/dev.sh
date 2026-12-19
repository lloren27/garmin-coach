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
  seed)     # Fictional test athlete (activities, wellness, profile, goals, strength log, plan). Local only.
            file=.env.local-docker-account
            if [ ! -f "$file" ]; then
              (umask 077; printf 'LOCAL_ACCOUNT_EMAIL=local@example.test\nLOCAL_ACCOUNT_PASSWORD=%s\n' \
                "$(openssl rand -base64 30 | tr -d '/+=' | cut -c1-24)" > "$file")
              echo "Password generated in $file (gitignored)"
            fi
            set -a; . "./$file"; set +a
            shift
            compose up -d --build
            compose run --rm -e LOCAL_DEMO_SEED=1 -e LOCAL_ACCOUNT_EMAIL -e LOCAL_ACCOUNT_PASSWORD \
              backend python -m scripts.seed_local_demo "$@";;
  logs)     compose logs -f backend;;
  psql)     compose exec postgres psql -U trainer -d trainer;;
  down)     compose down;;
  reset)    printf "This deletes the local database (volume trainer_local_pg). Type yes: "; read answer
            [ "$answer" = "yes" ] && compose down -v;;
  *)        echo "usage: scripts/local/dev.sh up|migrate|account [email]|seed [--replan]|logs|psql|down|reset";;
esac
