# Web privada de estadísticas y coach

## Propósito y alcance

Una web Vue privada, accesible desde fuera de casa, para consultar carrera, bici y fuerza y preguntar al coach sobre los datos. La primera cuenta será la del propietario. La separación por `owner_id` permitirá otras cuentas en el futuro, pero esta entrega no incluye registro público ni conexión Garmin individual.

La web se servirá desde el mismo origen que FastAPI en Railway: `/` para Vue y `/api/web/*` para la API. Se reutilizan la sincronización y el worker local. Las consultas del chat usarán HTTP y sondeo, porque el Mac puede estar dormido o tardar minutos.

## Entregables

1. **Acceso y resumen.** Crear la cuenta inicial mediante un comando administrativo que pide la contraseña de forma interactiva; el mismo comando permite restablecerla y revoca sesiones anteriores. Sesiones revocables en PostgreSQL, cookie `__Host-` con `Secure`, `HttpOnly`, `SameSite` y `Path=/` sin `Domain`, protección CSRF en escrituras, límite de intentos y bloqueo progresivo. Dashboard con la **semana natural actual, lunes a domingo en `Europe/Madrid`**, igual que el coach. La API calcula los límites; la interfaz muestra que la semana está en curso, la última sincronización y la frescura por proveedor. Métricas separadas por deporte; sin sumar escalas de carga incompatibles. `WEB_ENABLED` estará apagado por defecto.
2. **Histórico.** Tabla persistente de actividades con upsert en cada sincronización. Vista por mes, filtro de deporte y detalle de actividad. Se hará una importación inicial desde todas las instantáneas disponibles de `sync_history` y el estado actual; a partir de ahí el histórico crecerá sin depender de la ventana de 120 días. `sync_history` seguirá siendo un registro de instantáneas y no se usará para reconstruir meses en cada lectura.
3. **Chat.** Preguntas de texto en la cola actual con propietario, canal de entrega `web`, clave de idempotencia por cuenta y consulta. El resultado se recupera desde la API web y jamás se envía a Telegram. Estados visibles: `queued`, `processing`, `completed`, `expired` y `failed`. Caducidad y límite de trabajos activos por cuenta configurados en servidor. Las preguntas pendientes reaparecen al recargar. Sondeo con `since` o ETag, espera creciente y pausa en pestaña oculta. Al superar 150 s, la web podrá ofrecer una lectura factual etiquetada mientras espera; esto no equivale a una respuesta del coach ni cierra el trabajo automáticamente.

Una vista de solo lectura del plan vigente queda como siguiente entrega, después del chat. Su rango de siete días consecutivos se etiquetará aparte de la semana natural del dashboard. La consulta no modificará el plan ni aprobará propuestas.

## Datos y titularidad

Tablas nuevas propuestas:

- `web_accounts(id, owner_id, email, password_hash, created_at, disabled_at)` y `web_sessions(id, account_id, token_hash, csrf_secret, expires_at, revoked_at)`.
- `activities(id, owner_id, activity_date, started_at_utc, sport, document, last_seen_at, created_at, updated_at)` y `activity_source_records(owner_id, source, source_activity_id, activity_id)` con unicidad en `(owner_id, source, source_activity_id)`.
- `web_chat_idempotency(account_id, idempotency_key, job_id, created_at)` con unicidad por cuenta y clave; los trabajos siguen en `coach_ai_jobs` con `owner_id` y `delivery_channel`.

La sincronización ya combina Garmin, Zepp y Strava mediante `source_records` y conserva `duplicate_candidates` cuando la coincidencia es ambigua. El upsert buscará por cualquier identidad de origen y actualizará el mismo `activity_id` cuando llegue un proveedor nuevo. Si las identidades apuntan a dos actividades ya existentes, no las fusionará: registrará el conflicto para revisión. Una instantánea solo actualizará el documento si `received_at >= last_seen_at`; los orígenes nuevos se enlazarán sin sustituir datos más recientes. Las correcciones del proveedor actualizarán la actividad; las ausencias o borrados no la eliminarán automáticamente en esta fase. Se guardarán `started_at_utc` y `activity_date` local: el instante ordena y la fecha asigna el día y mes.

`web_accounts.id` identifica a quien inicia sesión; `web_accounts.owner_id` identifica al deportista cuyos datos puede consultar. Inicialmente cada cuenta apunta a un solo propietario. La sesión guarda `account_id` y obtiene `owner_id` de la cuenta en cada petición, de modo que deshabilitar o reasignar la cuenta tiene efecto inmediato. La migración vinculará explícitamente el propietario actual de Telegram, bienestar y planes a la cuenta inicial; no cambiará esos identificadores existentes. Todas las lecturas web filtrarán por `owner_id`.

El chat inicial será una lista de consultas y respuestas, sin hilos; se conservarán 90 días y se depurarán después. Los trabajos caducarán tras 24 horas sin completarse; una respuesta que llegue después no se entregará ni cambiará su estado. El chat web no reutilizará un `chat_id` de Telegram para entregar respuestas. El barrido de avisos, el envío al completar en FastAPI y el envío directo de voz en el worker filtrarán explícitamente `delivery_channel = telegram`, con valor por defecto para trabajos antiguos. El worker aceptará trabajos web por la misma cola, pero la API web solo devolverá trabajos del usuario autenticado. Los trabajos web tendrán `chat_id = null`; el backend y el worker usarán `owner_id` para el contexto del plan y fuerza, mientras los datos globales de la cuenta inicial se vinculan expresamente a su propietario. `/estado` solo contará trabajos del canal Telegram. Los estados caducados no se reclamarán ni se notificarán por Telegram: reclamar y completar comprobarán la caducidad en SQL, y la lectura la mostrará como `expired`. Un comando de mantenimiento apagado por defecto depurará únicamente trabajos web terminados de más de 90 días. La clave de idempotencia se comprobará por `account_id` y el límite de uno o dos trabajos pendientes por `owner_id`, en una transacción.

## Endpoints propuestos

- `POST /api/web/session`, `DELETE /api/web/session`, `GET /api/web/me`.
- `GET /api/web/dashboard?week=YYYY-MM-DD` (fecha de lunes validada en servidor).
- `GET /api/web/activities?month=YYYY-MM&sport=...`, `GET /api/web/activities/{id}`.
- `GET /api/web/chat/jobs?since=...`, `POST /api/web/chat/jobs`, `GET /api/web/chat/jobs/{id}`, `GET /api/web/chat/jobs/{id}/factual` (lectura factual etiquetada tras 150 s).

Las rutas web exigen sesión; las internas continúan exigiendo `SYNC_SECRET`. Ninguna credencial interna llega a Vue. Las escrituras web exigen token CSRF y el origen esperado. Se probará que un mecanismo de autenticación no abre rutas del otro.

## Operación y límites

El interruptor `WEB_ENABLED` permite desactivar la web sin parar Telegram o la sincronización y requiere PostgreSQL al activarse. El upsert histórico se ejecutará tras confirmar el guardado de la sincronización, registrando fallos sin impedir la ruta crítica, y seguirá activo aunque la web esté apagada. El despliegue será API y migración del canal con valor por defecto `telegram`, después worker, y solo entonces activación web. Antes de revertir el worker se apagará `WEB_ENABLED` y se esperará a que no haya trabajos web activos. La aplicación mantendrá límites de peticiones y consultas para que un pico web no acapare el proceso compartido. La recuperación de acceso se hará por el comando administrativo, sin correo de recuperación en esta fase. Las contraseñas usarán Argon2id fuera del bucle de eventos y cada login emitirá una sesión nueva. La configuración de Railway confiará solo en las cabeceras del proxy previsto y fijará el origen público esperado por variable de entorno. El login usará retardos crecientes por IP y cuenta, sin bloqueo duro; el comando administrativo podrá limpiar esos retardos. Vue renderizará el texto del coach escapado, sin `v-html`, y el servidor enviará una `Content-Security-Policy` estricta. Las pruebas crearán dos propietarios y exigirán 404 al intentar leer actividades o trabajos ajenos. El Mac único y Ollama serializan el coach; la ampliación a varios deportistas necesitará capacidad y conexión Garmin por cuenta. La web mostrará datos ausentes o desactualizados y no interpretará un día en curso como completo. El build Vue se copiará al contenedor mediante Dockerfile multietapa; las rutas SPA fuera de `/api` devolverán `index.html`, los 404 bajo `/api/web` serán JSON, los assets con hash serán inmutables y `index.html` no se almacenará en caché.

## Alternativas consideradas

- **Vue + FastAPI existente, mismo origen (elegida):** aprovecha los datos y el worker; exige sesiones web y titularidad explícita.
- **Servicio web separado:** aísla tráfico, pero añade otro despliegue y duplica acceso a datos y cola en esta fase.

## Fuera de esta entrega

Registro público, varios deportistas activos, Garmin individual, voz, streaming de tokens, cambios de plan desde la web y vista del plan.
