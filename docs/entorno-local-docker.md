# Entorno local con Docker (permanente)

Para probar cualquier rama en el Mac sin tocar producción ni el runtime del worker
(`garmin-coach-runtime`). Sustituye al antiguo `garmin-coach-v41-dev`.

- `compose.local.yaml`: PostgreSQL 18 (la misma versión que producción) con un volumen persistente
  (`trainer_local_pg`), un paso de migraciones y el backend con la web ya construida en
  **http://localhost:8000**.
- No hay token de Telegram, secreto de sync, Ollama ni claves de intervals.icu: nada sale del Mac.
- Al arrancar se crean las tablas base (`store.ensure_schema`, como en producción) y después las migraciones de `apps/bot/migrations` se aplican solas, una vez cada una, y quedan
  anotadas en la tabla `local_schema_migrations`. En producción se siguen aplicando a mano.

## Uso

```bash
scripts/local/dev.sh up                 # construye la rama actual y arranca (o actualiza) todo
scripts/local/dev.sh account            # crea la cuenta local@example.test (pide la contraseña)
scripts/local/dev.sh seed               # atleta de pruebas completo (ver abajo); --replan rehace el plan
scripts/local/dev.sh logs               # registros del backend
scripts/local/dev.sh psql               # consola SQL de la base local
scripts/local/dev.sh down               # para todo y conserva los datos
scripts/local/dev.sh reset              # borra la base local (pide confirmación)
```

Para probar otra rama: `git switch <rama>` (o un worktree) y `scripts/local/dev.sh up`; el backend
se reconstruye con ese código y la base se conserva. Las migraciones nuevas se aplican solas.

Entra con Chrome o Firefox: la cookie de sesión es `Secure` y estos navegadores la aceptan en
`http://localhost`; Safari puede no conservarla.

## Usuario de pruebas

`scripts/local/dev.sh seed` crea la cuenta `local@example.test` con una contraseña aleatoria que
guarda en `.env.local-docker-account` (git lo ignora; ábrelo para verla) y rellena la base con un
atleta **ficticio** (no son los datos de nadie): 12 semanas de ciclismo con potencia, carrera y
fuerza; 6 semanas de bienestar (sueño, pulso en reposo, VFC, CTL/ATL/TSB); perfil con la parte de
fuerza (incluida una limitación de rodilla de prueba); tres objetivos privados (gran fondo A, media
maratón B, gravel C); un registro de fuerza de 3 semanas, y el plan activo, generado igual que con
«Crear mi plan». Se puede repetir: solo añade lo que falta. El script
(`apps/bot/scripts/seed_local_demo.py`) se niega a ejecutarse fuera de la base local de Docker.

Sin `seed`, la base empieza vacía: crea tu perfil y un objetivo desde la web para generar un plan. Variables
opcionales en el entorno: `LOCAL_DB_PASSWORD` (por defecto `trainer-local`, solo escucha en
127.0.0.1) y `LOCAL_OWNER_ID` (por defecto `local-dev`).
