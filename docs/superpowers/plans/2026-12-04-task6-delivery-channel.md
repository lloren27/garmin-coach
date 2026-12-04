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

- [ ] Buscar todos los usos de `send_telegram_message`, `telegram_api`, `send_telegram_voice`, `sendChatAction`, `chat_id`, `claim_next_ai_job`, `complete_ai_job` y consultas de `coach_ai_jobs` en API y worker. Registrar cada ruta de salida y sus pruebas existentes.
- [ ] Crear prueba de migración en PostgreSQL desechable con un trabajo anterior: tras migrar, `delivery_channel='telegram'`; la migración repetida no cambia datos y rechaza otros valores o `NULL`.
- [ ] Crear trabajo sintético `web` con `chat_id` deliberadamente no nulo para probar defensa adicional: completion no envía texto ni fallo por Telegram, aunque `notify_telegram=true`.
- [ ] Crear trabajos sintéticos `telegram` y `web` con igual antigüedad: solo Telegram puede reclamar y volver a validar aviso de demora. Un trabajo Telegram antiguo sin canal en JSON sigue notificándose.
- [ ] Probar `/estado`: excluye `web` aunque su `chat_id` coincida; cuenta el Telegram anterior.
- [ ] Probar en el worker que `web` no inicia `typing`, no sintetiza ni envía voz a Telegram, ni manda respaldo de texto directo. Telegram mantiene ambos modos.
- [ ] Ejecutar estas pruebas antes del cambio y registrar los fallos esperados; no usar datos de producción.

## 6.2 Migración y API

- [ ] Añadir la migración SQL aditiva e idempotente. Probarla sobre un esquema desechable que reproduzca la tabla ya desplegada, incluidas las columnas del aviso de demora. Verificar default, `NOT NULL`, `CHECK`, recuentos y ausencia de modificaciones en `document` o `status`.
- [ ] Hacer explícito `delivery_channel='telegram'` en `create_ai_job_postgres` y en la creación de documentos del backend de archivos. Mantener el default SQL para código antiguo durante el despliegue.
- [ ] Al reclamar un trabajo PostgreSQL, devolver el canal desde la columna, no inferirlo solo de `chat_id`. No añadir aún la lógica de expiración web de la Tarea 8.
- [ ] Al completar, conservar el canal del trabajo guardado. La petición del worker no puede elegirlo ni convertir `web` en `telegram`. El endpoint envía a Telegram solo si el canal guardado es `telegram`, existe `chat_id` y se cumplen las condiciones actuales de estado/reintento.
- [ ] Añadir `delivery_channel='telegram'` al SQL que reclama avisos y a la comprobación inmediatamente anterior al envío. No depender únicamente del `chat_id` no vacío.
- [ ] Añadir el filtro de canal a la consulta PostgreSQL de `/estado`; mantener la lectura de archivos compatible con documentos antiguos.
- [ ] Repetir pruebas de completion, avisos y `/estado`, incluidas carreras de reintento y trabajo ya completado. Confirmar que el canal no cambia en la fila ni en el documento.

## 6.3 Worker del Mac

- [ ] Normalizar el canal recibido: ausencia en un trabajo antiguo equivale a `telegram`; valor `web` permanece `web`. Si llega un valor desconocido, fallar cerrado para entrega Telegram y registrar el ID, sin imprimir la consulta.
- [ ] Condicionar `start_telegram_processing_indicator` al canal, además de `chat_id`.
- [ ] Condicionar voz directa y mensaje de respaldo al canal. Para `web`, completar mediante API y dejar la respuesta en la cola; no hacer llamadas a Telegram. No cambiar todavía generación de contexto ni priorización.
- [ ] Añadir pruebas de trabajo web con `chat_id` artificial y `response_mode='voice'`, con mocks que fallen si se llama a Telegram. Añadir regresión de Telegram texto y voz.
- [ ] Ejecutar la suite enfocada del worker y las pruebas de la API con PostgreSQL desechable. Revisar de nuevo con `rg` todas las llamadas de salida a Telegram.

## 6.4 Despliegue y comprobaciones

- [ ] Antes de tocar producción, registrar SHA de API y versión del worker. Preparar cómo desactivar solo la creación de trabajos web; el dashboard e histórico pueden seguir activos. No insertar trabajos web antes de terminar el despliegue.
- [ ] Desplegar API primero. Aplicar la migración explícitamente en PostgreSQL de producción y comprobar por lectura: columna/default/restricción presentes, todos los trabajos anteriores `telegram`, cero canales inesperados. Verificar `/health`, `/version`, `/estado`, webhook y finalización de un trabajo Telegram normal.
- [ ] Actualizar después el worker del Mac y verificar que reclama y completa un trabajo Telegram sin cambios. Mantener observable el barrido de avisos.
- [ ] Probar los casos `web` solo en PostgreSQL desechable o entorno aislado; en producción no crear trabajo web de prueba hasta que la Tarea 7 prepare el contexto por `owner_id` y la Tarea 8 defina endpoints, caducidad e idempotencia.
- [ ] Documentar resultado y rollback: si falla el worker, detener su consumo y volver a la versión anterior únicamente mientras no existan trabajos web; si ya los hay, detener primero su creación y drenar/aislar la cola antes de revertir. No eliminar la columna en un rollback rápido.

## Criterios de cierre

1. Los trabajos anteriores y nuevos Telegram siguen entregándose una vez por los mismos caminos previstos.
2. Un trabajo `web`, incluso con `chat_id` accidental, nunca produce mensaje, voz, aviso ni `typing` en Telegram y no aparece en `/estado`.
3. La migración está aplicada y comprobada antes de que exista un trabajo web en producción.
4. API y worker desplegados y verificados en ese orden; pruebas SQL, API y worker correctas y resultados registrados.

Tras cerrar la Tarea 6 siguen la Tarea 7 (contexto del coach por `owner_id`) y la Tarea 8 (cola y endpoints web). El chat no se publica al terminar esta tarea.
