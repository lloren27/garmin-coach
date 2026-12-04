# Tarea 6: un coach accesible desde Telegram y desde la web

> Plan para revisión. La implementación, migración y despliegue son pasos posteriores. Ejecutar por bloques con pruebas enfocadas; mantener el chat web sin publicar hasta terminar API y worker.

**Objetivo:** que cada trabajo del coach declare su canal de entrega y que ninguna respuesta, aviso o indicador de un futuro trabajo web llegue a Telegram.

**Importancia:** es una condición de seguridad y privacidad para el chat web, no una mejora cosmética. Hoy la entrega se decide en varios lugares a partir de `chat_id`. Una comprobación incompleta podría enviar una consulta privada web a Telegram o distorsionar `/estado`. No bloquea el dashboard ni el histórico ya publicados, porque todavía no crean trabajos web. Debe estar desplegada antes de crear el primero.

**Base:** [spec](../specs/2026-11-29-web-coach-design.md) y [plan general](2026-11-29-web-coach.md), Tarea 6. PostgreSQL y el worker del Mac comparten la cola `coach_ai_jobs`; el servicio Railway aloja API, webhook y base de datos. `WEB_ENABLED` está activo para el dashboard, pero eso no crea trabajos web.

## Contrato y alcance

**Propuesta de producto para revisión.** Conservar el bot actual como acceso rápido al mismo coach. Una pregunta enviada después de correr se responde en ese chat privado. Al abrir la web, el deportista puede analizar esa carrera junto al resto de su semana. Ambos accesos deben consultar los entrenamientos y el plan del mismo propietario. Mostrar también las conversaciones de Telegram en la web es una decisión posterior sobre historial y conservación.

**Vinculación propuesta para la Tarea 7.** Usar un único bot compartido. Vincular el identificador de usuario de Telegram a la cuenta web y resolver su `owner_id` en el servidor. Para la primera cuenta, verificar explícitamente la asociación existente antes de usarla. Antes de admitir más deportistas, prever vinculación desde una sesión web mediante código de un solo uso y corta duración, confirmación en chat privado y opción de desvincular. Probar con dos cuentas que una identidad ya vinculada no puede reasignarse y que, al desvincular o desactivar la cuenta, cesa el acceso incluido cualquier envío pendiente.

**Decisión de entrega para la Tarea 6.** Cada respuesta vuelve por donde se hizo la pregunta. La columna `delivery_channel` permite que una consulta rápida siga funcionando en Telegram y que una consulta privada desde la web no genere avisos en el móvil. La vinculación determina de quién son los datos y el canal determina dónde responder.

- Columna `coach_ai_jobs.delivery_channel text NOT NULL DEFAULT 'telegram'` con restricción `CHECK (delivery_channel IN ('telegram','web'))`. El default clasifica los trabajos anteriores y protege inserciones antiguas durante el despliegue.
- El documento JSON de cada trabajo nuevo también lleva `delivery_channel`. Para trabajos antiguos sin campo, la API y el worker interpretan `telegram`; para trabajos nuevos, la columna es autoridad en PostgreSQL. Evitar que columna y JSON diverjan al crear o reclamar.
- La Tarea 6 no crea trabajos web, ni endpoints de chat, ni cambia el contexto del coach por propietario. Eso corresponde a las Tareas 7 y 8.
- Los trabajos Telegram existentes conservan comportamiento. Ningún mensaje, voz, aviso de demora o indicador `typing` puede salir de un trabajo `web`, incluso si un documento defectuoso contiene `chat_id`.
- `/estado` cuenta únicamente trabajos Telegram. La compatibilidad con el backend de archivos se mantiene: los documentos antiguos sin canal son Telegram.
- No ejecutar una migración desde un GET ni desde el arranque. Aplicarla explícitamente, comprobar recuentos y conservar rollback operativo.

## Archivos

| Archivo | Cambio |
| --- | --- |
| `apps/bot/migrations/20261204_add_ai_job_delivery_channel.sql` | Columna, default, restricción y backfill implícito de trabajos anteriores. |
| `apps/bot/app/store.py` | Crear Telegram con canal explícito; reclamar y completar preservando el canal; filtros SQL de avisos. |
| `apps/bot/app/main.py` | Filtrar la entrega del endpoint `/ai/jobs/{id}/complete` por canal. |
| `apps/bot/app/queue_status.py` | Añadir condición de canal a `/estado`. |
| `apps/bot/app/delay_notices.py` | Confirmar que no hay otro envío sin filtro en su flujo. |
| `apps/sync-local/garmin_sync/ai_worker.py` | Filtrar indicador `typing`, voz y texto directo por canal. |
| `apps/bot/tests/`, `apps/sync-local/tests/` | Regresiones de migración, completion, avisos, estado y worker. |

## 6.1 Inventario y pruebas que deben fallar primero

- [x] Buscar todos los usos de `send_telegram_message`, `telegram_api`, `send_telegram_voice`, `sendChatAction`, `chat_id`, `claim_next_ai_job`, `complete_ai_job` y consultas de `coach_ai_jobs` en API y worker. Registrar cada ruta de salida y sus pruebas existentes.

**Inventario inicial (04/12/2026):**

- `apps/bot/app/main.py`: el webhook responde por `send_telegram_message` a comandos, consultas encoladas y documentos no admitidos (`tests/test_coach_routing.py`, `tests/test_experience_status.py`). `/ai/jobs/{id}/complete` recupera el documento guardado y entrega texto o error a su `chat_id` si `notify_telegram` está activo y no es una repetición (`tests/test_ai_job_completion.py`).
- `apps/bot/app/store.py`: `create_ai_job` conserva `chat_id` en el documento; `claim_next_ai_job` reclama pendientes/obsoletos tanto en archivos como en PostgreSQL, y `complete_ai_job` actualiza el documento conservando sus demás campos. La consulta SQL de demora reclama y vuelve a validar por estado, `chat_id` y lease, todavía sin canal (`tests/test_delay_notice_store.py`, `tests/test_delay_notice_migration.py`).
- `apps/bot/app/delay_notices.py`: tras reclamar y validar de nuevo, `send_delay_notice` envía un `sendMessage` directo a Telegram (`tests/test_delay_notice_sweeper.py`, `tests/test_delay_notice_store.py`).
- `apps/bot/app/queue_status.py`: `/estado` cuenta trabajos por `chat_id` en el backend JSON y filtra PostgreSQL por `document->>'chat_id'` (`tests/test_queue_status_output_source.py`, `tests/test_experience_status.py`).
- `apps/sync-local/garmin_sync/ai_worker.py`: `process_job` inicia `sendChatAction` cuando hay `chat_id`; el modo voz llama `send_telegram_voice` (`sendVoice`/`sendAudio`) y, para respuestas largas, `telegram_api("sendMessage")` como respaldo antes de completar el trabajo. Las descargas `getFile` son llamadas entrantes a Telegram, no rutas de entrega (`tests/test_ai_response_flow.py`).
- Los tests de flujo existentes cubren entrega Telegram, respuestas por voz, fallback y avisos; no hay todavía casos de trabajo `web` ni comprobaciones de aislamiento por canal. En el worker, `chat_id` también participa en la resolución de contexto del trabajo, aparte de los envíos.
- [x] Crear prueba de migración en PostgreSQL desechable con un trabajo anterior: tras migrar, `delivery_channel='telegram'`; la migración repetida no cambia datos y rechaza otros valores o `NULL`.
- [x] Crear trabajo sintético `web` con `chat_id` deliberadamente no nulo para probar defensa adicional: completion no envía texto ni fallo por Telegram, aunque `notify_telegram=true`.
- [x] Crear trabajos sintéticos `telegram` y `web` con igual antigüedad: solo Telegram puede reclamar y volver a validar aviso de demora. Un trabajo Telegram antiguo sin canal en JSON sigue notificándose.
- [x] Probar `/estado`: excluye `web` aunque su `chat_id` coincida; cuenta el Telegram anterior.
- [x] Probar en el worker que `web` no inicia `typing`, no sintetiza ni envía voz a Telegram, ni manda respaldo de texto directo. Telegram mantiene ambos modos.
- [x] Ejecutar estas pruebas antes del cambio y registrar los fallos esperados; no usar datos de producción.

**Resultado RED (04/12/2026):** las pruebas cubren completion web en estados completado/fallido, recuento JSON y filtro SQL de `/estado`, worker web en modo voz, reclamación/revalidación de demora y migración. Antes de implementar, completion envía ambos avisos, `/estado` cuenta el trabajo web y su SQL no filtra por canal; el worker también llama a `typing`. El control existente de Telegram para texto/voz pasa al aislar `COACH_ANALYSIS_V3_ENABLED=false`, que el `.env` local activa por defecto; los tests del worker fijan ahora esa bandera para no depender del entorno. El caso SQL de demora usa marcas de tiempo idénticas e IDs que hacen que `web` gane el desempate sin filtro.

Las dos pruebas SQL se ejecutaron contra una base PostgreSQL local creada y eliminada para esta ejecución, sin producción. Ambas alcanzaron `FileNotFoundError` para `migrations/20261204_add_ai_job_delivery_channel.sql`, que aún no existe y corresponde a 6.2; por ello no llegaron a las aserciones de esquema/canal. No se ha modificado código de producción.

## 6.2 Migración y API

- [x] Añadir la migración SQL aditiva e idempotente. Probarla sobre un esquema desechable que reproduzca la tabla ya desplegada, incluidas las columnas del aviso de demora. Verificar default, `NOT NULL`, `CHECK`, recuentos y ausencia de modificaciones en `document` o `status`.
- [x] Hacer explícito `delivery_channel='telegram'` en `create_ai_job_postgres` y en la creación de documentos del backend de archivos. Mantener el default SQL para código antiguo durante el despliegue.
- [x] Al reclamar un trabajo PostgreSQL, devolver el canal desde la columna, no inferirlo solo de `chat_id`. No añadir aún la lógica de expiración web de la Tarea 8.
- [x] Al completar, conservar el canal del trabajo guardado. La petición del worker no puede elegirlo ni convertir `web` en `telegram`. El endpoint envía a Telegram solo si el canal guardado es `telegram`, existe `chat_id` y se cumplen las condiciones actuales de estado/reintento.
- [x] Añadir `delivery_channel='telegram'` al SQL que reclama avisos y a la comprobación inmediatamente anterior al envío. No depender únicamente del `chat_id` no vacío.
- [x] Añadir el filtro de canal a la consulta PostgreSQL de `/estado`; mantener la lectura de archivos compatible con documentos antiguos.
- [x] Repetir pruebas de completion, avisos y `/estado`, incluidas carreras de reintento y trabajo ya completado. Confirmar que el canal no cambia en la fila ni en el documento.

**Verificación local de 6.2 (04/12/2026):** PostgreSQL temporal y desechable: migración + avisos, 11 pruebas correctas. API completion + `/estado`: 20 pruebas correctas (una omitida por su propia condición). La prueba de migración ejecuta dos veces el SQL, comprueba default, `NOT NULL`, rechazo de canal inválido/`NULL`, preservación del trabajo anterior y autoridad de la columna al reclamar y completar. No se modificó producción.

## 6.3 Worker del Mac

- [x] Normalizar el canal recibido: ausencia en un trabajo antiguo equivale a `telegram`; valor `web` permanece `web`. Si llega un valor desconocido, fallar cerrado para entrega Telegram y registrar el ID, sin imprimir la consulta.
- [x] Condicionar `start_telegram_processing_indicator` al canal, además de `chat_id`.
- [x] Condicionar voz directa y mensaje de respaldo al canal. Para `web`, completar mediante API y dejar la respuesta en la cola; no hacer llamadas a Telegram. No cambiar todavía generación de contexto ni priorización.
- [x] Añadir pruebas de trabajo web con `chat_id` artificial y `response_mode='voice'`, con mocks que fallen si se llama a Telegram. Añadir regresión de Telegram texto y voz.
- [x] Ejecutar la suite enfocada del worker y las pruebas de la API con PostgreSQL desechable. Revisar de nuevo con `rg` todas las llamadas de salida a Telegram.

**Verificación local de 6.3 (04/12/2026):** `COACH_ANALYSIS_V3_ENABLED=false` para aislar la suite del `.env` local: 33 pruebas correctas, incluidos web, canal desconocido y controles Telegram. Revisión de llamadas de salida con `rg`: completion de API, aviso de demora y voz/`typing`/respaldo del worker tienen filtros de canal; webhook Telegram crea trabajos Telegram.

## 6.4 Despliegue y comprobaciones

- [x] Antes de tocar producción, registrar SHA de API y versión del worker. Preparar cómo desactivar solo la creación de trabajos web; el dashboard e histórico pueden seguir activos. No insertar trabajos web antes de terminar el despliegue.
- [x] Aplicar la migración explícitamente en PostgreSQL de producción antes de activar la API nueva; comprobar por lectura: columna/default/restricción presentes, todos los trabajos anteriores `telegram`, cero canales inesperados.
- [x] Desplegar la API después de la migración y verificar `/health` y el estado online del servicio.
- [ ] Completar verificación end-to-end de `/version`, `/estado`, webhook y finalización de un trabajo Telegram normal. `/version` devolvió `null` con despliegue local; no había trabajo pendiente para validar una entrega sin generar un mensaje de prueba.
- [x] Activar el código nuevo del worker del Mac: el LaunchAgent usa el mismo checkout y su último ciclo terminó con código 0. La reclamación/completado de un trabajo Telegram real queda pendiente porque la cola estaba vacía.
- [x] Probar los casos `web` solo en PostgreSQL desechable o entorno aislado; en producción no crear trabajo web de prueba hasta que la Tarea 7 prepare el contexto por `owner_id` y la Tarea 8 defina endpoints, caducidad e idempotencia.
- [x] Documentar resultado y rollback: si falla el worker, detener su consumo y volver a la versión anterior únicamente mientras no existan trabajos web; si ya los hay, detener primero su creación y drenar/aislar la cola antes de revertir. No eliminar la columna en un rollback rápido.

**Preflight local (04/12/2026):** 56 pruebas API/SQL pasaron con PostgreSQL desechable y 33 pruebas del worker pasaron con `COACH_ANALYSIS_V3_ENABLED=false`; `git diff --check` pasó. La búsqueda de código confirma que los trabajos actuales se crean desde el webhook Telegram y no hay creación de trabajos `web`. Se corrigió el orden del checklist: la API nueva inserta explícitamente `delivery_channel`, mientras que la API antigua es compatible con la columna nueva gracias a su `DEFAULT`; por ello, migrar antes de activar la API evita fallos de encolado.

**Ejecución productiva (04/12/2026):** candidato `a0ff8c7028fbd6a5863cd15e00763dc0776a3cfe` (`feature/task-6`; sin push). En `Postgres` producción, la migración actualizó 90 trabajos; la verificación encontró 90/90 `telegram`, cero nulos/inesperados, default `'telegram'`, `NOT NULL` y `CHECK` correcto. Las huellas agregadas de `document` y `status` coincidieron antes/después. Deployment Railway `b3456f14-8eb8-4954-af5f-2a8db0354139`, imagen `sha256:8081915029cd21f054843dab90d1e85f8d8fa75797d6c681eccfc551beb0ff9d`; servicio online y `/health` respondió `ok`. `/version` devolvió `{"commit": null}` porque Railway solo provee `RAILWAY_GIT_COMMIT_SHA` para despliegues iniciados por GitHub; el origen se identifica por el SHA candidato y el deployment ID. El LaunchAgent apunta al mismo checkout y terminó su ciclo de las 17:08:46 CET con código 0; no había trabajos activos ni se creó trabajo/mensaje de prueba. La API y la migración pueden revertirse a la API anterior dejando la columna aditiva; el worker debe detenerse antes de revertir si llegaran a existir trabajos `web`.

## Criterios de cierre

1. Los trabajos anteriores y nuevos Telegram siguen entregándose una vez por los mismos caminos previstos.
2. Un trabajo `web`, incluso con `chat_id` accidental, nunca produce mensaje, voz, aviso ni `typing` en Telegram y no aparece en `/estado`.
3. La migración está aplicada y comprobada antes de que exista un trabajo web en producción.
4. API y worker desplegados y verificados en ese orden; pruebas SQL, API y worker correctas y resultados registrados.

Tras cerrar la Tarea 6 siguen la Tarea 7 (contexto del coach por `owner_id`) y la Tarea 8 (cola y endpoints web). El chat no se publica al terminar esta tarea.
