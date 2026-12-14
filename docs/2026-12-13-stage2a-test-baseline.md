# Comparación de suites Stage 1 y Stage 2a

El baseline aislado aprobado es `96c9551` (incluye `99fc363`): su ejecución documentada descubrió 330 pruebas backend y 28 frontend. El árbol de `.worktrees/stage2a` parte de ese commit. La comparación de sus archivos frontend con `.worktrees/stage1-baseline` no muestra diferencias; en los tests backend versionados solo se adaptaron dos aserciones al campo `capabilities`, sin eliminar pruebas ni añadir omisiones.

Los recuentos anteriores de 355 backend y 37 frontend se tomaron del checkout raíz mezclado, que contiene además implementaciones parciales de Stage 2a y de Bienestar, fuera del baseline aislado. Entre los tests presentes allí hay cinco de Bienestar backend y pruebas adicionales o versiones diferentes de planes y propuestas. No se han retirado del árbol raíz. Las nueve pruebas frontend adicionales se distribuyen en tres de `WellnessDashboard`, tres de `App` y tres de `TrainingPlan` correspondientes a ese trabajo parcial.

Tras Step 1 y las diez pruebas de Step 2 existentes al cierre anterior, la cuenta era 330 + 14 + 10 = 354. La ejecución previa de 353 se hizo cuando Step 2 tenía nueve pruebas; no se perdió ninguna prueba. La omisión de la suite backend con PostgreSQL corresponde a una prueba de señales exclusiva de Linux cuando se ejecuta en macOS.

Antes de la regresión completa se generó el build estático del frontend en el checkout aislado. Las bases utilizadas fueron PostgreSQL efímeras con datos sintéticos; no se accedió a producción ni a bases persistentes.

## Inventario de `completed_activity_id`

- `apps/bot/app/store.py`: conserva la columna en creación, escritura de sesiones y lecturas de plan activo e histórico. Con el flag activo añade la lista autoritativa y las identidades de origen; con el flag apagado conserva la forma legacy.
- `apps/bot/app/pending_changes.py`: valida sesiones; usa la lista nueva cuando existe y, en contextos antiguos, el valor legacy.
- `apps/sync-local/garmin_sync/coach_plan_links.py`: resuelve la lista nueva o, si no existe, el vínculo legacy y elimina duplicados de identidad.
- `coach_analysis.py`, `coach_weekly_assessment.py`, `coach_generation_context.py`, `coach_generation_resolver.py` y `coach_findings.py`: consumen esa resolución o preservan ambos campos para las decisiones y resultados.
- `apps/bot/migrations/20261211_create_training_plan_activity_links.sql`: conserva la columna e importa su valor tras validarlo; otras referencias son fixtures y pruebas. Su retirada requiere una migración y revisión de compatibilidad separadas.

## Contexto inmutable para trabajos semanales

Con `TRAINING_PLAN_ACTIVITY_LINKS_ENABLED=true`, la creación PostgreSQL de trabajos Telegram sin `factual_scope` captura todos los planes propios disponibles, con sus revisiones, sesiones, resultados, vínculos e identidades de origen. La captura usa una única sentencia SQL bajo el snapshot MVCC de PostgreSQL y se inserta en `training_plan_job_contexts` dentro de la misma transacción que el trabajo. Esa lectura no bloquea filas del plan y determina el punto de captura: una transacción aún no confirmada no aparece, aunque confirme antes de que el worker lea el trabajo. El almacén rechaza actualizaciones de la captura. Si falta la nueva migración, la creación falla y revierte; no crea un trabajo sin su contexto. El worker selecciona después la semana solicitada de ese contexto, independientemente de cambios posteriores o del valor posterior del flag.

El trabajo incluye una marca de versión que obliga a encontrar su captura: si esta falta o tiene otro propietario, la lectura falla en vez de recurrir al lector legacy. La migración `20261213_create_training_plan_job_contexts.sql` es aditiva y se ejecutó exclusivamente en la base efímera de pruebas. Deberá aplicarse mediante el proceso aprobado antes de activar el flag; no se ha aplicado a ninguna base persistente. El contexto guarda el historial completo del propietario por trabajo porque la semana solicitada aún se resuelve en el worker; esto aumenta el almacenamiento proporcionalmente al historial y al número de trabajos.

Los trabajos anteriores, y los creados con el flag apagado, no tienen captura. Para ellos se mantiene el lector legacy y, cuando está activo el flag, su reconstrucción basada en auditoría es aproximada: las marcas temporales no garantizan orden de commit y no pueden recuperar de forma fiable estados de transacciones solapadas. No se asigna retroactivamente una garantía de snapshot a esos trabajos. Los trabajos con `factual_scope` explícito mantienen el comportamiento existente porque el worker no los interpreta como valoración semanal.

## Pendiente para Step 5: tamaño y orden de migraciones

Antes de activar `TRAINING_PLAN_ACTIVITY_LINKS_ENABLED`, verificar en un entorno desechable que existen el esquema base de planes y trabajos y, en este orden, aplicar `20261130_create_activities.sql`, `20261211_create_training_plan_activity_links.sql` y `20261213_create_training_plan_job_contexts.sql`. Las migraciones anteriores de cuentas y canales que correspondan deben estar aplicadas según su propio orden. Confirmar que el backfill de vínculos termina sin errores y que el almacén de contextos existe antes de activar el flag. La activación y las migraciones persistentes requieren una decisión y un procedimiento posteriores.

Para medir almacenamiento en Step 5, generar historiales y trabajos sintéticos de distintos tamaños en PostgreSQL efímero; registrar número de planes y sesiones por propietario, número de trabajos, percentiles y máximo de `pg_column_size(plans)`, y tamaño total de tabla e índices con `pg_total_relation_size('training_plan_job_contexts')`. Comparar el crecimiento por trabajo e historial, documentar las hipótesis y evaluar retención o límites antes de activar el flag. No extrapolar datos sintéticos como mediciones reales de producción.

## Step 5: cierre de regresión aislado — 2026-12-14

Las suites se ejecutaron con el build estático generado y PostgreSQL desechable: backend PostgreSQL 368 descubiertas, 367 correctas y una omitida por requerir Linux; backend sin PostgreSQL 368 descubiertas, 236 correctas y 132 omitidas por requisitos de entorno; worker 461/461; Vitest 45/45; build y `git diff --check` correctos. Las suites PostgreSQL incluyen migraciones, rollback, idempotencia y carreras de captura y revisiones.

La revisión integrada HTTPS usó `https://[::1]:5174` porque IPv4 en ese puerto correspondía al proceso Vite del checkout principal; se consultó su proceso y directorio sin modificarlo. Con datos sintéticos se comprobaron histórico, sugerencias, enlace, desenlace, resultados completo/parcial/manual/no realizado, reapertura, corrección, persistencia tras recarga, conflicto 409 de dos pestañas sin reenvío y propietario ajeno. Con flag apagado se observó solo lectura; un adaptador temporal HTTPS retiró `capabilities` para comprobar compatibilidad de la respuesta Stage 1. Un simulador Telegram local sustituyó exclusivamente el envío de mensajes externos y la resolución de identidad; por HTTPS se probaron `/plan`, creación de trabajo y `/plan nuevo`, verificando que el contexto del trabajo y el plan anterior se conservan. Se revisó escritorio y móvil. No se conectó con Telegram ni se enviaron mensajes externos.

### Tamaño de capturas sintéticas

Mediciones en esquemas independientes PostgreSQL: textos y documentos sintéticos, un vínculo cada siete sesiones y 10/40/100 trabajos respectivamente. `Lógico` es media de `octet_length(plans::text)`; `payload` es media de `pg_column_size(plans)`; `total` incluye tabla, TOAST e índices mediante `pg_total_relation_size`. Estimación anual: 52 trabajos con historial fijo, multiplicando la media observada; no incluye WAL, backups ni crecimiento del historial y no es una medición de producción.

| Planes × sesiones | Trabajos medidos | Lógico / captura | Payload / captura | Total PostgreSQL | Lógico anual estimado | PostgreSQL anual estimado |
|---|---:|---:|---:|---:|---:|---:|
| 1 × 7 | 10 | 3.544 B | 747 B | 32.768 B | 184.288 B | 170.394 B |
| 5 × 28 | 40 | 65.721 B | 4.378 B | 286.720 B | 3.417.492 B | 372.736 B |
| 20 × 42 | 100 | 391.746 B | 22.164 B | 2.555.904 B | 20.370.792 B | 1.329.070 B |

La estimación física prorratea el total medido entre trabajos e incluye espacio fijo, que pesa especialmente con pocas filas. La compresión de estos datos repetitivos es favorable; datos reales, retención, índices y crecimiento del historial pueden cambiar mucho el resultado.

### Orden y reversión

Con el esquema base de `training_plans`, `planned_sessions` y `coach_ai_jobs` ya creado y respaldado, aplicar las migraciones existentes en orden: `20261012_add_delay_notice_columns.sql`, `20261129_create_web_accounts.sql`, `20261130_create_activities.sql`, `20261204_add_ai_job_delivery_channel.sql`, `20261204_create_telegram_account_links.sql`, `20261209_create_web_chat.sql`, `20261211_create_training_plan_activity_links.sql` y `20261213_create_training_plan_job_contexts.sql`. Las dos del 04/12 no dependen entre sí; la de cuentas precede a enlaces Telegram y web chat. La de actividades precede a vínculos; la captura semanal requiere `coach_ai_jobs`. Verificar integridad de propietarios, UUID, deporte y duplicados antes del backfill, aplicar transaccionalmente y confirmar todas las pruebas antes de habilitar el flag. La migración de vínculos solo es idempotente mientras la fuente y el destino sigan siendo compatibles; no repetirla ciegamente después de nuevas ediciones.

Reversión operativa: apagar el flag y detener nuevas escrituras Stage 2a; conservar las tablas, revisiones y auditoría, sin borrar datos ni revertir DDL automáticamente. El apagado no sincroniza de vuelta `completed_activity_id`: tras escrituras nuevas los lectores legacy pueden no reflejar los vínculos o resultados editados. Reconciliar y validar explícitamente antes de volver a depender de esos lectores; una restauración destructiva requiere un plan y aprobación separados. Los trabajos anteriores sin captura conservan la limitación temporal legacy documentada arriba.

Las sugerencias actuales muestran solo deporte y fecha: dos entrenamientos del mismo deporte el mismo día resultan indistinguibles. La proyección segura existente de actividades dispone además de `started_at`, `duration_minutes`, `distance_km` y `has_conflict` (también `id` y `last_seen_at`); no se ha ampliado el contrato en este cierre. `completed_activity_id` permanece en el esquema, en los snapshots y en el fallback legacy. La revisión de rutas cambiadas y no versionadas no encontró certificados, claves, dumps ni credenciales literales.
