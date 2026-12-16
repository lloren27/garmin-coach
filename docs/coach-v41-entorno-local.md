# Entorno local aislado para Coach V4.1

Este entorno parte de Stage 2b en `main` e incorpora el trabajo previo de `coach/v4.1` en el commit local `68fab2f`. Los flags de Coach V4.1 permanecen desactivados por defecto. El proyecto Compose `garmin-coach-v41-dev` usa una red y un volumen PostgreSQL exclusivos y no publica PostgreSQL en el host. No ejecuta worker, Telegram ni sincronizadores; no apunta a bases operativas. La base está inicializada con el esquema base y las migraciones hasta `20261215_create_training_plan_components.sql`.

- Frontend: https://localhost:15141 (certificado autofirmado local).
- Backend: http://127.0.0.1:18141/health.
- Cuenta local: `coach-v41@example.test`; contraseña en `.cert/v41/login.txt`, archivo privado ignorado por Git.
- `.env.v41-dev` contiene la contraseña de la base y las rutas locales del certificado; también está ignorado por Git.
- Componentes, vínculos y escritura de planes están habilitados para pruebas; la base empieza vacía.

Desde la raíz de este worktree, con Docker activo:

```sh
docker compose --env-file .env.v41-dev -f compose.v41-dev.yaml up --build -d --wait
docker compose --env-file .env.v41-dev -f compose.v41-dev.yaml ps
docker compose --env-file .env.v41-dev -f compose.v41-dev.yaml stop
```

`stop` conserva el volumen y los datos. No utilizar `down -v` salvo que se quiera borrar expresamente esta base. El backend usa el Dockerfile del proyecto y se reconstruye al cambiar su código; el frontend monta el código fuente para desarrollo. Las claves y certificados se generan localmente y no deben compartirse ni añadirse a Git.

La configuración antigua `compose.local.yaml` requiere un PostgreSQL externo y emplea el puerto 8000, por lo que no se reutiliza. `compose.stage2a-dev.yaml` ofrece aislamiento semejante pero utiliza otro proyecto, volumen y puertos; ambos pueden coexistir.
