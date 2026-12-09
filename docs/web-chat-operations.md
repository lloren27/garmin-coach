# Operación del chat web

El chat usa trabajos `delivery_channel=web` en PostgreSQL. Las respuestas se leen desde la API autenticada; no se envían a Telegram. La interfaz reanuda el historial al cargar, sondea con `since`, aumenta la espera cuando no hay cambios o hay errores y pausa el sondeo mientras la pestaña está oculta. El texto se muestra como texto plano, sin `v-html`.

## Variables

- `DATABASE_URL`: PostgreSQL requerido para sesiones y cola web. El almacenamiento JSON local no es compatible.
- `WEB_ENABLED`: por defecto es `false` si no está definido. En producción está actualmente `true` para el dashboard y la autenticación existentes; el chat nuevo comparte ese gate, por lo que no debe asumirse que las rutas de chat quedan apagadas. Apagarlo también deshabilita la web existente.
- `WEB_PUBLIC_ORIGIN`: origen HTTPS exacto de la web; las escrituras rechazan otro `Origin`.
- `WEB_SYNC_OWNER_ID`: propietario autorizado de la cuenta inicial.
- `WEB_TRUSTED_PROXY_IPS`: IPs exactas de proxies de confianza separadas por coma; vacío por defecto. No confiar en `X-Forwarded-For` sin confirmar primero el proxy real.
- `WEB_CHAT_PENDING_LIMIT`: máximo de trabajos activos por propietario, `1` o `2` (por defecto `2`).
- `WEB_CHAT_TTL_HOURS`: caducidad de trabajos activos entre `1` y `168` horas (por defecto `24`).

No exponer `SYNC_SECRET`, tokens de Garmin ni credenciales del worker al navegador. No relajar `Secure`, CSP ni las protecciones de origen para facilitar pruebas locales; usar HTTPS local cuando se necesite validar la cookie `__Host-`.

## Preparación y comprobación local

Desde la raíz del repositorio:

```sh
npm ci --prefix apps/web
npm test --prefix apps/web
npm run build --prefix apps/web
docker build -t garmin-coach-web .
```

Con `P03_TEST_DATABASE_URL` apuntando a PostgreSQL desechable, desde `apps/bot`:

```sh
python -m unittest discover -s tests -p 'test_web_chat.py' -v
python -m unittest discover -s tests -p 'test_web_integration.py' -v
```

La prueba integrada crea un esquema temporal, recorre la sesión autenticada y el ciclo de cola y elimina el esquema al finalizar. Nunca apuntar esta variable a producción.

## Migración, despliegue y activación gradual

La migración `20261209_create_web_chat.sql` es aditiva y no se ejecuta al arrancar. En producción, aplicarla explícitamente con copia de seguridad y el mecanismo de acceso aprobado, antes de desplegar el nuevo API. Railway tiene el autodeploy habilitado para `main`, y `WEB_ENABLED=true`; un push desplegaría de inmediato código cuyas rutas nuevas comparten el gate web, así que no desplegar API antes de verificar la migración. No apagar `WEB_ENABLED` como alternativa sin autorización: también deshabilitaría el dashboard existente.

```sh
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f apps/bot/migrations/20261209_create_web_chat.sql
```

Orden de activación:

1. Verificar los valores requeridos (`DATABASE_URL`, `WEB_PUBLIC_ORIGIN`, `WEB_SYNC_OWNER_ID` y límites) sin exponer secretos; mantener el `WEB_ENABLED=true` existente salvo autorización para interrumpir también el dashboard.
2. Aplicar la migración anterior en PostgreSQL con backup y autorización operativa; comprobar `web_chat_idempotency` y las columnas de `coach_ai_jobs` sin imprimir documentos privados.
3. Confirmar la compatibilidad del worker con trabajos web y que estos no usan entregas, voz ni indicadores de Telegram.
4. Solo tras verificar la migración y con autorización explícita, desplegar el candidato. Como `main` tiene autodeploy, el push es el disparador del despliegue; no usarlo como paso de verificación.
5. Validar `/health`, sesión, dashboard, histórico y chat con la cuenta inicial; no crear consultas artificiales ni enviar mensajes de prueba a canales reales sin permiso.
6. Observar errores de API y cola; comprobar el acceso a la respuesta desde la misma sesión. Detenerse ante cualquier cruce de propietario o entrega Telegram.

## Retención y rollback

La poda es dry-run por defecto. Desde `apps/bot`, revisar primero los recuentos:

```sh
python scripts/prune_web_chat.py --older-than-days 90
```

Solo aplicar después de revisar el resultado y obtener autorización operativa:

```sh
python scripts/prune_web_chat.py --older-than-days 90 --apply
```

Ante un problema, `WEB_ENABLED=false` deshabilita tanto el chat como el dashboard existente; usarlo solo con autorización y aceptando esa interrupción, ya que no hay un flag separado para el chat. Antes de revertir la versión del worker, esperar a que los trabajos web activos terminen o caduquen; no borrar ni convertir trabajos web en Telegram. La migración no se revierte automáticamente: conservar las tablas y datos para una recuperación segura.