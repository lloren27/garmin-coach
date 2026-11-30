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

Desde la raíz: `npm ci --prefix apps/web`, `npm test --prefix apps/web`, `npm run build --prefix apps/web` y `docker build -t garmin-coach-web .`. El Dockerfile conserva el comando de arranque anterior, copia el build Vue y deja disponibles las migraciones y los scripts administrativos. La migración web no se ejecuta al arrancar: se aplica al crear la cuenta inicial, como operación administrativa explícita.

La configuración de producción consultada el 29/11/2026 apunta a `main`, usa Railpack y no muestra un directorio raíz explícito. El Dockerfile existente ya se ha usado en builds previos. No se ha cambiado la configuración del servicio ni desplegado esta versión. Antes de cualquier push autorizado, verificar en Railway el contexto de build, la detección del Dockerfile, el comando de arranque, el healthcheck y la ejecución de migraciones. Si el push a `main` despliega automáticamente, tratar la fusión como un despliegue.

## Histórico de actividades: medición e importación

Medición de producción del 30/11/2026, solo con agregados SQL: `sync_history` contiene 2.324 instantáneas entre `2026-09-04 12:51:45 UTC` y `2026-11-30 21:17:48 UTC`. Suman 277.324 apariciones de actividades y 371 identidades primarias distintas. La fecha de actividad más antigua observada es `2026-05-04`; la más reciente, `2026-11-30`. Esto permite recuperar más de 120 días de histórico. La fecha más antigua no garantiza cobertura completa desde ese día.

El importador `python -m scripts.backfill_activities --owner-id <owner_id>` hace `dry_run` por defecto. Lee las instantáneas en orden, compacta repeticiones y muestra únicamente contadores y rango temporal. `--apply` crea las tablas si faltan y escribe el histórico; requiere el `owner_id` correcto de la cuenta inicial. Las actividades ausentes de una instantánea posterior no se borran. Los conflictos entre dos actividades previamente distintas se registran sin fusionarlas. `last_seen_at` impide que una instantánea antigua sustituya una corrección más reciente.

El `dry_run` con los datos completos de producción está **pendiente**. La revisión automática rechazó ejecutarlo desde el equipo local porque transferiría instantáneas con datos de salud fuera de Railway, aunque no escribiera en la base. No se ha realizado el backfill real ni aplicado esta migración en producción. Antes de `--apply`, ejecutar y anotar el resultado del `dry_run` en el entorno de producción autorizado, confirmar el `owner_id` y revisar los contadores previstos.
