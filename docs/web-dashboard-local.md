# Dashboard web: ejecución local y despliegue pendiente

La primera pantalla Vue y la API `/api/web/dashboard` están preparadas, pero `WEB_ENABLED` sigue apagado por defecto. No activar en Railway hasta completar y verificar la compatibilidad del canal de entrega de los trabajos web.

## Entorno

- `DATABASE_URL`: PostgreSQL para cuentas y sesiones. El modo JSON no sirve para la web.
- `WEB_ENABLED=true`: activa las rutas web y los archivos estáticos.
- `WEB_PUBLIC_ORIGIN`: origen HTTPS exacto del navegador; las escrituras web rechazan otro `Origin`.
- `WEB_SYNC_OWNER_ID`: `owner_id` de la cuenta inicial vinculada al snapshot global de sincronización. Cualquier otra cuenta recibe 404 en el dashboard hasta que las lecturas sean por propietario.
- `WEB_TRUSTED_PROXY_IPS`: direcciones exactas de proxies de confianza, separadas por coma; vacío por defecto. Solo se usa `X-Forwarded-For` si la conexión procede de una de ellas. Verificar la configuración de `uvicorn` y el proxy de Railway antes de fijar este valor.

La cuenta inicial se crea desde `apps/bot` con `python -m scripts.manage_web_account create --owner-id <id> --email <correo>`. El comando aplica la migración web y pide la contraseña interactivamente. No pasar contraseñas por argumentos ni variables de entorno.

## Build y comprobación

Desde la raíz: `npm ci --prefix apps/web`, `npm test --prefix apps/web`, `npm run build --prefix apps/web` y `docker build -t garmin-coach-web .`. El Dockerfile conserva el comando de arranque anterior, copia el build Vue y deja disponibles las migraciones y los scripts administrativos. La imagen Python usa la versión 3.13.18 observada en Railway el 01/12/2026; la etapa Vue fija Node 22.23.5. `apps/bot/constraints.txt` fija las versiones Python observadas en Railway y añade únicamente las dependencias de Argon2 necesarias para la web. La migración web no se ejecuta al arrancar: se aplica al crear la cuenta inicial, como operación administrativa explícita.

La configuración de producción consultada el 02/12/2026 apunta al repositorio `lloren27/garmin-coach`, rama `main`, con builder `RAILPACK` (V3), runtime V2, una réplica en `europe-west4-drams3a` y dominio público dirigido al puerto 8080. No muestra directorio raíz, Dockerfile path, comando de inicio ni healthcheck configurados explícitamente; tampoco existe `railway.json`/`railway.toml` en el repositorio. El despliegue anterior con éxito es `51a04be8-65e9-4252-8be5-e776a2afcb67` (15/11/2026). `WEB_ENABLED` no figura entre las variables del servicio, por lo que queda apagado por defecto. No se ha cambiado la configuración del servicio ni desplegado esta versión. La [documentación de Railway](https://docs.railway.com/builds/dockerfiles) indica que detectará el Dockerfile raíz; comprobar el mensaje `Using detected Dockerfile!` en los logs reales y verificar en el despliegue resultante el comando, `/health`, `/version` y las rutas protegidas. Si el push a `main` despliega automáticamente, tratar la fusión como un despliegue.

## Histórico de actividades: medición e importación

Medición de producción del 30/11/2026, solo con agregados SQL: `sync_history` contiene 2.324 instantáneas entre `2026-09-04 12:51:45 UTC` y `2026-11-30 21:17:48 UTC`. Suman 277.324 apariciones de actividades y 371 identidades primarias distintas. La fecha de actividad más antigua observada es `2026-05-04`; la más reciente, `2026-11-30`. Esto permite recuperar más de 120 días de histórico. La fecha más antigua no garantiza cobertura completa desde ese día.

El importador hace `dry_run` por defecto y exige `--owner-id`, `--max-seconds`, `--max-rss-mb`, `--min-cgroup-headroom-mb` y `--stop-file`; `--apply` exige los mismos límites. Lee las instantáneas en orden, compacta repeticiones y muestra únicamente agregados. `--apply` crea las tablas si faltan y escribe el histórico; requiere el `owner_id` correcto de la cuenta inicial. Las actividades ausentes de una instantánea posterior no se borran. Los conflictos entre dos actividades previamente distintas se registran sin fusionarlas. `last_seen_at` impide que una instantánea antigua sustituya una corrección más reciente.

El `dry_run` con los datos completos de producción está **pendiente**. La revisión automática rechazó ejecutarlo desde el equipo local porque transferiría instantáneas con datos de salud fuera de Railway, aunque no escribiera en la base. No se ha realizado el backfill real ni aplicado esta migración en producción. Antes de `--apply`, ejecutar y anotar el resultado del `dry_run` en el entorno de producción autorizado, confirmar el `owner_id` y revisar los contadores previstos.

Validación local del 01/12/2026: se restauró un volcado **solo de esquema** de PostgreSQL 18 de Railway en dos bases desechables y se eliminó tras la prueba. La base A (8 tablas, sin migraciones nuevas) arrancó con la web apagada; salud y versión respondieron 200, rutas web 404, `/sync` exigió el secreto y el webhook respondió 200. La base B (15 tablas tras migraciones nuevas) recibió 2.325 instantáneas sintéticas más el estado actual, con 281.206 apariciones. El dry run en Linux predijo 121 actividades y 1 conflicto; `--apply` en esa base desechable creó 121 actividades y registró 1 conflicto. Duración/pico RSS: 2,122 s/49,5 MB y 1,225 s/49,7 MB respectivamente. Pasaron 15 pruebas del repositorio y 10 del vigilante en Linux. El 02/12/2026 pasaron 18 pruebas del repositorio en Linux desde una exportación limpia del árbol candidato. Con límites reducidos, `statement_timeout` se disparó en un `FETCH` en cada posición de cursor, `lock_timeout` ante bloqueo y `idle_in_transaction_session_timeout` entre cursores. La carga completa probó los límites configurados sin agotarlos; estos resultados no sustituyen el dry run de producción.
