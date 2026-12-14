# Stage 2a.1 — estabilización local

## Alcance y seguridad

Esta guía prepara un entorno nuevo para Stage 2a.1, separado de `main`, `stage2b`, Bienestar y los Compose existentes. No se deben importar todavía entrenamientos reales ni conectar cuentas, Garmin, Telegram u otros servicios externos. La red bridge de ejecución bloquea el NAT de salida; los únicos puertos publicados son `127.0.0.1:5175` y `127.0.0.1:8002`, y PostgreSQL no publica un puerto al host.

La plantilla `.env.stage2a-dev.example` no contiene secretos. El archivo real `.env.stage2a-dev` queda ignorado por Git; los certificados mkcert existentes se montan en solo lectura y no se copian al worktree ni a las imágenes. El proyecto Compose y su volumen son propios de `garmin-coach-stage2a-dev`.

## Comprobaciones previas

Antes de arrancar, confirma que `5175` y `8002` siguen libres y que existen `../../apps/web/.cert/localhost.pem` y `../../apps/web/.cert/localhost-key.pem` desde este directorio. Se comprobaron el 14 de diciembre de 2026: ambos puertos estaban libres y el certificado era válido para `localhost`, `127.0.0.1` y `::1` hasta el 13 de marzo de 2029. Si un puerto está ocupado, no detengas ni reconfigures el servicio que lo usa; resuelve la colisión antes de cambiar este Compose.

## Inicialización y migraciones

Los comandos siguientes se ejecutan desde `.worktrees/stage2a`. La contraseña solo protege la PostgreSQL local; genera un valor nuevo y aleatorio, no reutilices una contraseña de ninguna otra base:

```sh
cp .env.stage2a-dev.example .env.stage2a-dev
openssl rand -hex 32
```

Guarda el valor generado únicamente en `STAGE2A_DB_PASSWORD` dentro de `.env.stage2a-dev`. Mantén ambos flags en `false` durante la inicialización. El archivo real contiene credenciales locales, debe permanecer ignorado por Git y no debe incluirse en registros ni informes.

Valida la configuración antes de iniciar servicios y usa siempre el nombre de proyecto explícito:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml config --quiet
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml up -d --build
```

Con PostgreSQL saludable, crea el esquema base de la aplicación y aplica las migraciones, una por una y en este orden:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T backend python -c "import os, psycopg; from app.store import ensure_schema; conn=psycopg.connect(os.environ['DATABASE_URL']); ensure_schema(conn); conn.commit(); conn.close()"
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261012_add_delay_notice_columns.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261129_create_web_accounts.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261130_create_activities.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261204_add_ai_job_delivery_channel.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261204_create_telegram_account_links.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261209_create_web_chat.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261211_create_training_plan_activity_links.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -v ON_ERROR_STOP=1 -U stage2a_dev -d garmin_coach_stage2a -f /migrations/20261213_create_training_plan_job_contexts.sql
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres psql -U stage2a_dev -d garmin_coach_stage2a -c "SELECT to_regclass('planned_session_activities'), to_regclass('training_plan_activity_audit'), to_regclass('training_plan_job_contexts')"
```

No continúes con otros flags si alguna migración falla: conserva los logs, no repitas a ciegas una migración parcial y no borres volúmenes. Comprueba el estado del esquema primero.

Solo después de verificar las tres tablas, cambia `TRAINING_PLAN_ACTIVITY_LINKS_ENABLED=true` en `.env.stage2a-dev`, deja `TRAINING_PLAN_ACTIVITY_WRITES_ENABLED=false` y recrea el backend:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml up -d --force-recreate backend
```

El flag de escrituras permanece desactivado por defecto. Si se autoriza expresamente probar escrituras con datos locales sintéticos, actívalo únicamente en ese archivo local, con lecturas activas; la aplicación rechaza la combinación incoherente.

## Arranque, uso y parada

Para crear el primer usuario web local, el backend debe estar migrado. Sustituye el correo por uno local y escribe la contraseña en el prompt interactivo, no en la línea de comandos:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec backend python -m scripts.manage_web_account create --owner-id stage2a-dev-owner --email local@example.invalid
```

Abre `https://localhost:5175` para la interfaz y `http://127.0.0.1:8002` para el backend local. El frontend usa el certificado mkcert existente y redirige `/api` al backend por la red privada de Compose. La base solo es accesible desde los contenedores mediante `docker compose exec postgres psql ...`.

Arranque posterior y observación:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml up -d
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml ps
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml logs --tail=100 backend frontend postgres
```

Detén el entorno sin borrar datos:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml down
```

No uses `down -v`: el volumen `garmin-coach-stage2a-dev_stage2a_postgres_data` contiene la base persistente local.

## Copia de seguridad y recuperación

Guarda las copias fuera del repositorio y restringe su acceso; aunque el entorno esté aislado, la base podría contener información personal:

```sh
mkdir -p ~/Backups/garmin-coach-stage2a-dev
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev -f compose.stage2a-dev.yaml exec -T postgres pg_dump -U stage2a_dev -d garmin_coach_stage2a -Fc > ~/Backups/garmin-coach-stage2a-dev/stage2a-dev-$(date +%Y%m%d-%H%M%S).dump
shasum -a 256 ~/Backups/garmin-coach-stage2a-dev/*.dump
```

Para verificar/recuperar una copia, crea un proyecto de recuperación independiente (volumen distinto), arranca solo su PostgreSQL y restaura allí; nunca sobrescribas la base activa para hacer una comprobación:

```sh
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev-recovery -f compose.stage2a-dev.yaml up -d postgres
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev-recovery -f compose.stage2a-dev.yaml exec -T postgres pg_restore --list < ~/Backups/garmin-coach-stage2a-dev/ARCHIVO.dump
docker compose --env-file .env.stage2a-dev --project-name garmin-coach-stage2a-dev-recovery -f compose.stage2a-dev.yaml exec -T postgres pg_restore --no-owner -U stage2a_dev -d garmin_coach_stage2a < ~/Backups/garmin-coach-stage2a-dev/ARCHIVO.dump
```

Verifica el esquema y los datos restaurados antes de decidir si ese proyecto de recuperación se convierte en el entorno de trabajo. `ARCHIVO.dump` es el nombre concreto del fichero que se quiera recuperar. Al terminar la comprobación, `down` el proyecto de recuperación sin `-v` si se quiere conservarlo; elimina su volumen solo después de comprobar el nombre del proyecto y autorizar explícitamente su borrado.

## Validación de esta preparación

La configuración se valida con `docker compose config`, y la secuencia completa de esquema base y ocho migraciones se ejecuta únicamente contra una PostgreSQL efímera creada sin volumen ni puertos publicados. No se arranca ni migra el proyecto persistente durante esa validación. Las suites y builds de backend, worker y frontend se registran aparte en el informe Stage 2a.1.