# Tarea 7: identidad y contexto del coach por propietario

> Programa de acción para revisión. La Tarea 6 separó los canales de entrega; este plan prepara la identidad y el contexto antes de crear trabajos web en la Tarea 8. No autoriza migraciones, cambios en producción ni despliegues.

**Finalidad:** que la cuenta web y el usuario de Telegram accedan a los datos del mismo deportista mediante una asociación comprobada, y que el coach resuelva cada fuente por `owner_id`, sin deducir la identidad del correo, del `chat_id` o de un parámetro enviado por el cliente.

**Resultado esperado:** la cuenta inicial queda asociada explícitamente al identificador de usuario de Telegram verificado; un futuro trabajo web con `owner_id` y `chat_id=null` obtiene solo su contexto; Telegram conserva respuestas y contexto actuales. Una segunda cuenta no puede ver datos ni planes de la primera.

**Base:** [diseño](../specs/2026-11-29-web-coach-design.md), [plan general](2026-11-29-web-coach.md) y [cierre de Tarea 6](2026-12-04-task6-delivery-channel.md). La Tarea 8 creará la cola y los endpoints de chat web; aquí solo se usarán trabajos web sintéticos en entornos aislados.

## Contrato de identidad y límites

- `web_accounts.id` identifica la cuenta que inicia sesión; `web_accounts.owner_id` identifica los datos del deportista. El correo solo autentica la cuenta, nunca identifica por sí mismo un chat de Telegram.
- El webhook aporta `from.id` (usuario Telegram) y `chat.id` (destino de respuesta). La vinculación se comprueba por `from.id` y solo en chat privado; `chat.id` no se acepta como prueba de titularidad. La API resuelve el `owner_id` en servidor y conserva `chat_id` exclusivamente para entregar respuestas Telegram.
- Para la primera cuenta, verificar por lectura y con el usuario la identidad Telegram, el `owner_id` de la cuenta web y los propietarios actuales de planes, actividades y bienestar. Registrar recuentos, no correos ni contenido privado en logs. Si no coinciden, detener la activación del contexto web y decidir una migración de datos específica; no reasignar propietarios por suposición.
- Propuesta de persistencia: vínculo explícito `telegram_user_id → account_id` con unicidad del usuario Telegram y estado activo/revocado; obtener `owner_id` de `web_accounts` en cada resolución. Crear el vínculo inicial mediante operación administrativa transaccional después de la verificación anterior, sin buscarlo por correo durante una petición.
- No se crea todavía un trabajo web ni se publica el chat. No cambiar `delivery_channel`, caducidad, idempotencia ni retención de la cola: son contratos de las Tareas 6 y 8.
- El bot actual usa un único usuario autorizado. El flujo de vinculación autoservicio para más deportistas (código de un solo uso, confirmación privada y desvinculación) se diseña y prueba antes de abrir el bot a más usuarios; no forma parte del corte inicial de una cuenta.

## Archivos previstos

| Área | Archivos y responsabilidad |
| --- | --- |
| Identidad | Nueva migración en `apps/bot/migrations/`; módulo pequeño de vínculos en `apps/bot/app/`; script administrativo en `apps/bot/scripts/`; pruebas en `apps/bot/tests/`. |
| Encolado y contexto API | `apps/bot/app/main.py`, `apps/bot/app/store.py`: resolver propietario, preservar canal/destino y seleccionar contexto autorizado. |
| Worker | `apps/sync-local/garmin_sync/ai_worker.py`: usar `owner_id` recibido para contexto y evaluación semanal, sin reconstruirlo desde `chat_id`. |
| Evidencia | Pruebas API y worker, corpus E14 y este plan. |

## 7.1 Inventario y preflight de identidad

- [x] Inventariar las lecturas que alimentan `GET /ai/jobs/next` y el worker: `sync`, historial, perfil, check-ins, bienestar, fuerza, plan, pruebas de esfuerzo, Wattwise, referencia personal y evaluación semanal. Para cada una anotar backend, clave de propietario, si es global y cómo se comportaría con dos cuentas.
- [x] Revisar `web_accounts`, `TELEGRAM_ALLOWED_USER_ID`, `WEB_SYNC_OWNER_ID`, los trabajos anteriores y los propietarios de actividades, bienestar, planes y sesiones. Distinguir `from.id` de `chat.id`; comprobar que se trata de un chat privado y del usuario esperado. Hacer las comprobaciones productivas solo por lectura, sin mostrar identificadores ni datos personales en la documentación pública.
- [x] Comprobar el esquema real de `coach_ai_jobs`, sus índices y el JSON actual: `owner_id`, `chat_id`, `delivery_channel`, estado y reclamación. Identificar dónde se presupone que `chat_id` existe.
- [x] Registrar una matriz fuente → propietario → cambio necesario y decidir explícitamente qué fuentes globales pueden usarse solo para la cuenta inicial. Bloquear la segunda cuenta si alguna fuente privada sigue siendo global.

**Cierre 7.1:** identidad y propietarios actuales verificados; ninguna unión se basa solo en el correo. Si hay discrepancia, documentar la corrección necesaria y resolverla antes de 7.2.

**Inventario y preflight (04/12/2026):**

| Fuente | Backend y propietario actual | Implicación para dos cuentas / cambio necesario |
| --- | --- | --- |
| `sync` y actividades del resumen | `sync_state(key='latest')` o `data/latest_sync.json`; el snapshot no tiene clave de propietario. `GET /ai/jobs/next` lo carga completo. La tabla normalizada `activities` sí usa `owner_id`, pero el contexto actual del coach consume el resumen global. | No usar el snapshot en trabajos de otras cuentas. Llevar las lecturas del contexto a fuentes filtradas por el `owner_id` resuelto en servidor. |
| Historial de sincronización | `sync_history` o `data/sync_history.jsonl`, sin propietario; `load_sync_history(28)` entrega las últimas filas globales. | Global y no reutilizable entre cuentas. Particionar por propietario o excluir de otros contextos. |
| Perfil | Clave global `athlete_profile` en `sync_state` o `data/athlete_profile.json`; no tiene propietario. | Datos personales compartidos. Mantener solo con guarda explícita de la cuenta inicial hasta disponer de perfiles atribuibles. |
| Check-ins | `coach_checkins` o `data/checkins.jsonl`, sin propietario; lectura ordenada por fecha, sin filtro. | Global y no reutilizable entre cuentas; requiere propietario y filtro antes de ampliar acceso. |
| Bienestar | El coach lee `sync.payload.wellness` desde el snapshot global. La tabla `wellness_daily` tiene `owner_id`, pero `save_sync` invoca `upsert_wellness_days` con su propietario por defecto (`default`). | El usuario confirma que las 228 filas pertenecen a la persona de la cuenta inicial. Corregir la escritura futura y atribuir las filas históricas al propietario de la cuenta mediante una operación explícita, probada en aislado y autorizada antes de usar esa fuente; el snapshot global también impide separar cuentas. |
| Fuerza | Estado global `strength_sessions` (JSON/`sync_state`) con `owner_id` dentro de sesiones; los resúmenes filtran por el identificador que recibe `build_ai_brief`. Hoy el job deriva ese identificador de `chat_id`/`user_id`. | Puede filtrarse si cada sesión y job reciben el propietario resuelto, pero no se debe inferir del destino Telegram. |
| Plan y sesiones | `training_plans` y `planned_sessions` (o JSON local) tienen `owner_id`; las lecturas por dueño existen. Al crear un job PostgreSQL se busca el plan con `chat_id` y `_bind_job_plan` guarda ese valor como `owner_id`. | Al crear y reclamar, resolver propietario desde la identidad autorizada y filtrar por él; no continuar usando `chat_id` como propietario. |
| Pruebas de esfuerzo | Clave global `lab_tests` en `sync_state` o `data/lab_tests.json`; no tiene propietario y se incluye en el contexto del job. | Datos fisiológicos sensibles; bloquear para otra cuenta hasta atribución y filtrado por propietario. |
| Wattwise | Snapshot global `wattwise_snapshot`; además el worker consulta Wattwise con un único token/owner secret, sin `owner_id` por job. | Solo atribuible al propietario inicial con guarda explícita; no enviar a otra cuenta. |
| Referencia personal | No se encontró un almacén independiente de marcas personales en el contexto inspeccionado: las referencias se derivan de perfil, historial/snapshot, bienestar y métricas Wattwise. | Hereda los ámbitos globales anteriores; no calcular ni exponer referencias a una segunda cuenta hasta aislar sus entradas. |
| Evaluación semanal | El endpoint API selecciona planes por `owner_id` del job, con fallback a `chat_id`; el worker valida `week_owner_id` usando directamente `job.chat_id`. | Cambiar ambos lados a `job.owner_id` resuelto. Un job web con `chat_id=null` no tiene ahora un propietario válido para esta ruta. |

La puerta del webhook comprueba `from.id` frente a `TELEGRAM_ALLOWED_USER_ID`, pero no exige `chat.type == 'private'`; usa `chat.id` como destino y el código actual también deriva de él el propietario. Los jobs almacenan `user_id` y `chat_id`, no el tipo de chat.

**Comprobación productiva de solo lectura (04/12/2026):** no se registraron IDs, correo ni contenido privado. Hay una cuenta web activa y las variables `TELEGRAM_ALLOWED_USER_ID` y `WEB_SYNC_OWNER_ID` están configuradas y son iguales; la comparación protegida coincide con la cuenta y con las filas existentes de actividades, planes y sesiones. Se contaron 274 actividades, 5 planes y 42 sesiones bajo ese propietario, pero 0 filas de bienestar; hay 228 filas de `wellness_daily` fuera del propietario de la cuenta. No se modificó producción.

`coach_ai_jobs` tiene 90 filas, todas `telegram`; el esquema real contiene `delivery_channel`, los campos de reclamación y el índice de estado/fecha, pero no una columna independiente `owner_id` ni índice por propietario. En el JSON, 56/90 jobs tienen `owner_id` y esos 56 coinciden con `chat_id` y con el propietario de la cuenta; los 34 restantes no lo guardan. Los 90 jobs tienen `user_id` y `chat_id` iguales al usuario Telegram configurado, pero esto no prueba por sí solo el tipo privado, que no se persiste. No hay jobs web.

**Confirmación y decisión de aislamiento:** el usuario confirmó que la cuenta web inicial y el usuario Telegram autorizado pertenecen a la misma persona, que la conversación actual con el bot es privada y que las 228 filas de bienestar corresponden a esa persona. No se habilitará una segunda cuenta mientras el contexto dependa de sincronización, historial, perfil, check-ins, pruebas, bienestar o Wattwise globales. El webhook todavía no impone `chat.type == 'private'`; esa guarda debe existir antes de permitir asociaciones Telegram. Las filas de bienestar deben corregirse de `default` al propietario de la cuenta y la escritura futura debe usar el propietario resuelto, pero no se ejecutó esa operación: este plan no autoriza cambios productivos. 7.1 queda abierto y 7.2 bloqueado hasta acordar, probar y autorizar explícitamente la corrección.

### 7.1a Corrección previa de bienestar

- [x] Probar primero que `save_sync` pasa a bienestar el mismo propietario configurado que usa para actividades; sin `WEB_SYNC_OWNER_ID`, emplea `TELEGRAM_ALLOWED_USER_ID`. En PostgreSQL sin ninguno de los dos, conserva el snapshot pero omite el upsert de bienestar y registra un error sin datos privados. Los dos casos nuevos fallaron antes del cambio y las pruebas enfocadas pasaron después. Cambio solo local; no desplegado.
- [x] Preparar una operación administrativa separada para las 228 filas históricas: `apps/bot/scripts/reassign_wellness_owner.py` exige una cuenta activa para `WEB_SYNC_OWNER_ID`, recuento esperado explícito, ausencia de otros propietarios y de colisiones `(wellness_date, source)`. El modo por defecto es lectura; `--apply` bloquea la tabla y cambia solo `owner_id` en una transacción con límites de bloqueo y consulta. Compara fecha, fuente, huella de `document` y `updated_at` antes/después sin imprimir contenido privado. Si cambia un recuento o aparece una colisión, aborta.
- [x] Ensayar con PostgreSQL desechable y filas sintéticas: CLI en lectura sin cambios, aplicación, repetición sin escritura, recuento incorrecto, cuenta desactivada, propietario inesperado, colisión de fecha/fuente y rollback por error SQL. Cinco pruebas correctas; la operación no se ejecutó contra producción.
- [ ] Con autorización separada, desplegar primero la escritura futura corregida y verificarla; después ejecutar la reasignación histórica en una transacción con guardas y comprobar 228 filas bajo el propietario objetivo, cero filas `default` y huellas intactas. Si ya hay filas nuevas bajo el objetivo, resolver las colisiones antes de aplicar; no sobrescribir ni borrar filas de bienestar.
- [ ] Conservar un registro de claves y huellas anterior a la operación para recuperación. Si después del despliegue una fila objetivo recibe una actualización nueva, no revertirla automáticamente al propietario `default`; detenerse y comparar antes de cualquier reversión.

**Preflight productivo actualizado (04/12/2026, 21:44 CET):** consultas bajo `BEGIN READ ONLY` confirmaron una cuenta activa, 228 filas de bienestar en total (228 bajo `default`, 0 bajo el propietario de la cuenta activa), cero filas con propietarios inesperados y cero colisiones por `(wellness_date, source)`. No se registraron IDs ni contenido privado y no se modificó producción. El host no tiene `psycopg`, por lo que la comprobación productiva se hizo mediante SQL de solo lectura, no con el comando administrativo. En la imagen Docker del proyecto, las pruebas aisladas del comando pasaron 5/5 en PostgreSQL desechable; `test_fase1_storage.py` y `test_wellness_persistence.py` pasaron 12/12 con esa misma base, y la construcción Docker terminó correctamente. `npm ci` mostró avisos de auditoría de dependencias del frontend, sin cambios de dependencias en esta tarea.

**Puerta de salida:** 7.1 se cierra cuando la operación histórica esté probada y la corrección productiva esté autorizada y verificada. Hasta entonces 7.2 no crea el vínculo ni se permite contexto web del coach.

**Ejecución propuesta para revisión:** desde `apps/bot`, con `DATABASE_URL` y `WEB_SYNC_OWNER_ID` configurados, ejecutar `python -m scripts.reassign_wellness_owner --expected-count 228` para el preflight de solo lectura. Tras desplegar y verificar la corrección de escrituras futuras, repetir el preflight; ejecutar `python -m scripts.reassign_wellness_owner --expected-count 228 --apply` solo con autorización expresa y si los recuentos y colisiones siguen siendo válidos. El script no resuelve automáticamente conflictos ni revierte filas nuevas del propietario objetivo.

## 7.2 Asociación explícita de la cuenta inicial

- [ ] Escribir primero pruebas sobre PostgreSQL desechable: un usuario Telegram se vincula una sola vez; una cuenta desactivada o un vínculo revocado no resuelve propietario; otra cuenta no puede reclamar la misma identidad; un chat de grupo no sirve para vincular. Confirmar los fallos RED.
- [ ] Añadir migración aditiva para el vínculo, restricciones e índices de unicidad. Preparar comando administrativo de consulta y alta que exija `account_id`, `telegram_user_id` y `owner_id` esperado; debe mostrar solo recuentos/identificadores truncados y rechazar divergencias. La migración no crea asociaciones automáticamente.
- [ ] Aplicar en entorno aislado dos veces, verificar idempotencia y ausencia de cambios en cuentas o trabajos anteriores. Probar alta, revocación y conflicto con dos cuentas.
- [ ] Después de validar los valores reales y con autorización de despliegue, crear la asociación inicial en producción. Verificar por lectura que `telegram_user_id` resuelve el mismo `owner_id` de la cuenta web. Mantener el acceso Telegram existente durante el corte; no activar un fallback silencioso si la asociación falta.

**Cierre 7.2:** asociación inicial verificable y revocable; el correo no interviene en la resolución Telegram.

## 7.3 Trabajos y contexto por `owner_id`

- [ ] Añadir pruebas RED de dos propietarios en API y worker: trabajo Telegram conserva destino y contexto; trabajo web sintético con `chat_id=null` obtiene plan, actividades y bienestar de su `owner_id`; no recibe datos de la otra cuenta ni genera una propuesta/cambio de plan.
- [ ] Resolver `owner_id` en el webhook desde el vínculo activo. En trabajos Telegram conservar `chat_id` para responder; en los antiguos sin vínculo mantener compatibilidad solo según la política documentada para el usuario inicial. Nunca aceptar `owner_id` enviado por Telegram o por el futuro navegador.
- [ ] Hacer que la creación/reclamación y `prepare_proposal_context` usen el propietario guardado. Para el trabajo web sintético, impedir permisos de cambio de plan hasta que la Tarea 8 defina su interacción; no cambiar el flujo Telegram existente.
- [ ] Seleccionar por `owner_id` todas las fuentes que ya son multicuenta. Para cada fuente global, dejar una guarda de cuenta inicial o bloquear contexto web si no puede atribuirse de forma segura; no copiar datos globales a una segunda cuenta.
- [ ] Cambiar la evaluación semanal y la construcción de contexto del worker para usar `job.owner_id`, con compatibilidad explícita para trabajos Telegram antiguos. `chat_id` sigue siendo únicamente un destino de entrega.
- [ ] Repetir el corpus E14 y las pruebas de plan, fuerza, alias, voz y completion Telegram. Verificar que la columna y el JSON conservan canal y propietario durante claim, retry y completion.

**Cierre 7.3:** mismo propietario produce el mismo contexto factual por ambos canales en pruebas aisladas; propietarios distintos permanecen separados.

## 7.4 Seguridad, fallos y regresiones

- [ ] Probar vínculo inexistente/revocado, cuenta desactivada, `owner_id` ausente o contradictorio, `chat_id` accidental en trabajo web y `telegram_user_id` de otra cuenta. Fallar cerrado sin mostrar datos ni enviar por el canal equivocado.
- [ ] Probar la carrera entre revocación y un trabajo Telegram pendiente: la API no entrega texto ni aviso tras la revocación; revisar la voz directa del worker y añadir una validación de autorización inmediatamente anterior al envío o cambiar ese camino para que la API pueda impedirlo. No afirmar revocación completa mientras ese camino siga enviando.
- [ ] Ejecutar pruebas enfocadas de API y worker con PostgreSQL desechable; ampliar a las suites de contexto y E14 por el carácter transversal del cambio. Revisar de nuevo con `rg` todas las lecturas por `chat_id` y las salidas a Telegram.
- [ ] Revisar que `/estado` continúa contando solo trabajos Telegram del chat autorizado y que los trabajos anteriores sin campo de canal conservan su compatibilidad.

**Cierre 7.4:** regresiones verdes y ninguna ruta conocida permite mezclar propietarios o entregar después de revocar.

## 7.5 Despliegue gradual y comprobación

- [ ] Preparar rollback y registrar SHA de API y versión del worker. Mantener desactivada la creación de trabajos web hasta desplegar y verificar ambos componentes. No hacer push ni despliegue sin autorización.
- [ ] Desplegar primero migración y API compatibles; verificar vínculo, cuenta activa, `/health`, login y lecturas web existentes. Activar después el worker y comprobar una interacción Telegram real, sin generar trabajos web productivos.
- [ ] Comprobar por lectura que todos los trabajos anteriores mantienen propietario/canal, que la asociación inicial sigue activa y que ninguna fuente global se ofrece a una segunda cuenta.
- [ ] Registrar resultados y rollback. Si falla la resolución de identidad, detener la creación de trabajos nuevos del canal afectado y no volver a una versión del worker que pueda entregar trabajos web por Telegram.

**Criterio final de Tarea 7:** identidad inicial comprobada y resuelta por servidor; contexto de dos propietarios aislado en pruebas; Telegram conserva su funcionamiento; API y worker desplegados y verificados. La Tarea 8 puede entonces crear trabajos web sin inferir identidad de `chat_id`.

## Decisión pendiente antes de implementar

Confirmar si el primer corte debe incluir el vínculo persistente y revocable de la cuenta inicial, como propone este plan, o limitarse a verificar y documentar la igualdad actual de `owner_id`. La primera opción evita que la Tarea 8 dependa de una coincidencia manual y es la recomendada.
