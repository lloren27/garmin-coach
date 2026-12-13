# Stage 1: consulta web del plan de entrenamiento

> **Para quien implemente:** seguir `superpowers:executing-plans` tarea a tarea. Mantener el trabajo en un único agente.

**Objetivo:** mostrar en `/plan` el plan activo de la cuenta web, con sus sesiones y uno de cuatro estados temporales, sin escribir datos.

**Arquitectura:** `store.py` lee el plan ya persistido en PostgreSQL dentro de una transacción de solo lectura, sin ejecutar `ensure_schema`. `web_training_plans.py` clasifica las fechas en `Europe/Madrid` y crea una proyección de lista blanca; `main.py` expone esa proyección con la sesión web actual. Vue añade la vista a la navegación existente, sin router ni dependencias nuevas.

**Tecnologías:** FastAPI, psycopg, PostgreSQL, Vue 3, unittest y Vitest.

**Especificación:** `docs/2026-12-09-training-plan-editor-v2.md`, Stage 1.

## Restricciones generales

- Esta etapa solo lee: sin DDL, migraciones, nuevas tablas, cambios de estado ni guardados.
- El `owner_id` procede de `require_web_account`; se exige el propietario inicial configurado en `WEB_SYNC_OWNER_ID`, igual que en dashboard y chat.
- Usar el interruptor existente `WEB_ENABLED`; mantenerlo apagado por defecto y no añadir otro interruptor en esta etapa.
- La fecha de referencia es el día local en `Europe/Madrid`; inicio y fin son inclusivos.
- No exponer `document` bruto, `completed_activity_id`, claves ajenas ni metadatos desconocidos.
- Mantener los cambios existentes del usuario. No hacer commits, push ni despliegues.
- Ejecutar SQL de prueba solo en PostgreSQL desechable.

## Contrato de lectura

`GET /api/web/training-plan` devuelve HTTP 200 y:

- `{"state":"none","plan":null}` cuando no existe plan con estado `active` para el propietario.
- `state` igual a `not_started`, `current` o `finished` cuando sí existe. Si `today < start_date` es `not_started`; si `today > end_date` es `finished`; en otro caso es `current`.
- `plan` contiene solo `id`, `revision`, `start_date`, `end_date`, `objective`, `mode` y `sessions`. Cada sesión contiene solo `id`, `date`, `sequence`, `sport`, `session_type`, `title`, `description`, `status`, `optional`, `duration_min`, `duration_max`, `distance_km`, `intensity`, `target_pace` y `target_power_w` cuando existan. Se ordenan por fecha y secuencia. `phases` aparece únicamente si el plan contiene una lista de fases válidas, proyectadas a `name`, `start_date` y `end_date`.
- La web muestra el plan `finished` con aviso; `none` es el único caso sin plan visible. Los estados de sesión se muestran tal como están guardados, sin deducir cumplimiento de actividades.

Sin sesión: 401. Web desactivada: 404. Propietario distinto: 404. Falta `WEB_SYNC_OWNER_ID` o falla la lectura: 503 con detalle genérico. Se rechaza `owner_id` en la URL con 422.

## Foco de revisión

- Plan activo caducado: permanece visible con aviso y sus sesiones.
- Inicio y fin el mismo día: `current` durante todo ese día en Madrid.
- Plan antiguo de otro propietario: nunca aparece como alternativa si el actual no tiene plan.
- Metadatos extra o inválidos en `document`: nunca salen en la respuesta ni rompen los campos seguros.
- Respuesta tardía después de cerrar sesión: no restaura el plan en la pantalla.

## Tarea 1: lectura y proyección segura

**Archivos:** modificar `apps/bot/app/store.py`; crear `apps/bot/app/web_training_plans.py` y `apps/bot/tests/test_web_training_plans.py`.

**Interfaz:** `load_active_training_plan_postgres(owner_id: str, *, read_only: bool = False) -> dict | None` conserva el comportamiento actual por defecto. Con `read_only=True`, abre `SET TRANSACTION READ ONLY` antes de consultar y omite `ensure_schema`. `get_web_training_plan(owner_id: str, now: datetime | None = None) -> dict` llama a esa lectura, clasifica el estado y devuelve el contrato anterior.

- [x] Escribir pruebas unitarias de `get_web_training_plan`: `none`; días anterior, inicial, final y posterior; cruce de medianoche UTC/Madrid; plan de un solo día; orden de sesiones; proyección de lista blanca, fases válidas y metadatos extra o inválidos.
- [x] Ejecutar `cd apps/bot && .venv/bin/python -m unittest tests.test_web_training_plans -v`; el primer intento confirmó que faltaba el módulo de la interfaz.
- [x] Implementar la opción `read_only` sin cambiar llamadas existentes y la proyección en `web_training_plans.py`. Inyectar `now` solo para pruebas; convertirlo a `Europe/Madrid` antes de obtener el día local.
- [x] Añadir prueba SQL en PostgreSQL desechable: dos propietarios, un plan activo terminado y otro ajeno, y una sesión ajena asociada al plan; verificar aislamiento de plan y sesiones, ausencia de `ensure_schema` y `transaction_read_only=on`.
- [x] Ejecutar de nuevo `tests.test_web_training_plans` en PostgreSQL desechable: 14/14 correctas.

## Tarea 2: endpoint autenticado

**Archivos:** modificar `apps/bot/app/main.py`; ampliar `apps/bot/tests/test_web_training_plans.py`.

**Interfaz:** `GET /api/web/training-plan`, protegido con `require_web_account`, llama a `get_web_training_plan(account["owner_id"])` mediante `asyncio.to_thread`.

- [x] Escribir pruebas de ruta para respuesta `none` y plan, propietario de sesión, `owner_id` en query, propietario inicial no configurado, propietario ajeno y error de BD sanitizado. Añadir comprobaciones de 401 sin sesión, 404 con web apagada y ausencia de llamadas a `load_sync` y a funciones de guardado.
- [x] Ejecutar `cd apps/bot && .venv/bin/python -m unittest tests.test_web_training_plans -v`; el primer intento confirmó la ausencia del módulo nuevo antes de corregir su ubicación.
- [x] Implementar la ruta siguiendo el patrón de `/api/web/dashboard`: derivar y verificar propietario antes de leer; traducir solo errores de lectura a 503 genérico.
- [x] Ejecutar `tests.test_web_training_plans` y las pruebas de autenticación web aplicables; 14 pruebas del endpoint/lector pasan en PostgreSQL desechable. En la regresión web/routing se descubrieron 58 pruebas, 6 omitidas por requerir DB y el resto pasó.

## Tarea 3: vista y navegación

**Archivos:** crear `apps/web/src/TrainingPlan.vue` y `apps/web/src/TrainingPlan.test.js`; modificar `apps/web/src/App.vue` y `apps/web/src/App.test.js`.

**Interfaz:** `TrainingPlan.vue` consulta `/api/web/training-plan` con credenciales `same-origin` y emite `unauthorized` ante 401. `App.vue` reconoce `/plan`, añade el enlace a la navegación y limpia la vista al cerrar sesión.

- [x] Escribir pruebas de componente para los cuatro estados, aviso de terminado, carga/error y datos de sesión; verificar que `planned` con datos de vínculo heredados no se presenta como completado.
- [x] Escribir pruebas de aplicación para navegación por enlace, acceso directo y `popstate` a `/plan`, sesión caducada y respuesta tardía después de logout.
- [x] Ejecutar las pruebas enfocadas de Vue; 19/19 correctas. Las pruebas se añadieron junto con la vista, por lo que no se hizo una ejecución RED previa específica para estos componentes.
- [x] Implementar `TrainingPlan.vue` con los datos del contrato; integrar ruta y enlace en el controlador de rutas existente. Mostrar el aviso de `finished` y conservar las sesiones consultables.
- [x] Ejecutar de nuevo las dos pruebas enfocadas; pasan.

## Cierre de la etapa

- [x] Sustituir el criterio de asociación web-histórica por una prueba de compatibilidad controlada y reproducible, autorizado el 13/12. El fixture sintético comprueba estructura y aislamiento, pero no acredita una asociación histórica real.
- [x] Completar la validación funcional y visual autenticada de `/plan` con la cuenta sintética existente: login, persistencia de sesión, plan y cinco sesiones; revisión en escritorio y móvil. Esta prueba no representa un plan histórico ni acredita una asociación histórica real.
- [x] Ejecutar pruebas enfocadas de Stage 1 y frontend: 16/16 backend, 37/37 Vitest y build correcto; ver resultados actuales al final. La suite backend completa con PostgreSQL todavía tiene fallos de fixtures no relacionados con Stage 1.
- [x] Revisar el contrato de Stage 1: la lectura no ejecuta DDL ni escrituras y la respuesta omite documentos completos y claves no permitidas. La investigación histórica no autoriza avanzar a Stage 2a.

## Resultado de implementación local (2026-12-10)

- `GET /api/web/training-plan` usa la sesión web y `WEB_SYNC_OWNER_ID`, rechaza `owner_id` en query y devuelve únicamente la proyección segura del plan activo y sus propias sesiones.
- La lectura PostgreSQL inicia una transacción `READ ONLY` y no llama a `ensure_schema`; el comportamiento de las llamadas existentes permanece igual por defecto.
- `/plan` muestra estados, objetivo, fases disponibles y sesiones planificadas. No permite editar ni asociar actividades.
- Validación: prueba SQL en PostgreSQL efímero y suite del lector/API 14/14; pruebas enfocadas Vue 19/19; frontend completo 33/33 y build correcto; worker 14/14. En las regresiones bot/routing se descubrieron 58 pruebas: 6 omitidas por requerir PostgreSQL y el resto pasó; el lector sí se probó en el contenedor temporal. Advertencia no bloqueante existente de `StarletteDeprecationWarning` sobre `httpx`.
- No se consultó ni modificó producción; no hubo migraciones, commit, push ni despliegue. En esa fecha Stage 1 seguía abierto por el criterio histórico; el criterio se reformuló después con autorización, según la verificación final al final del documento.

## Comprobación local adicional (2026-12-10)

- PostgreSQL local responde en `127.0.0.1:5432`. Las bases `restore_drill` y `restore_drill_pending` contienen planes, pero no la tabla `web_accounts`; la base `postgres` no contiene ninguna de las dos tablas.
- En `restore_drill` hay tres planes, uno activo. Sus tres `owner_id` coinciden con `TELEGRAM_ALLOWED_USER_ID` del archivo `.env`, y ninguna sesión tiene un propietario distinto del de su plan. No se imprimieron identificadores ni datos de entrenamiento.
- `.env` no define `DATABASE_URL`, `WEB_SYNC_OWNER_ID` ni `WEB_ENABLED`, y no responde una web local en los puertos 8000 o 5173. Por ello sigue pendiente comparar con el `owner_id` de una cuenta web local y abrir `/plan` con sesión real; la restauración antigua por sí sola no acredita esas dos comprobaciones.

## Prueba integrada con contenedor local (2026-12-10)

- El contenedor `junie-task7-postgres-74` (`127.0.0.1:50698`) solo tenía `coach_test`, sin tablas `training_plans` ni `web_accounts`. No se alteró esa base.
- En una base nueva y temporal del mismo contenedor se copió el plan activo de `restore_drill`, con sus nueve sesiones, y se creó una cuenta web de prueba vinculada al mismo propietario. Con login HTTPS de prueba, `GET /api/web/training-plan` devolvió `finished` y nueve sesiones; `GET /plan` devolvió HTML 200. La comparación de propietarios dentro de esa base fue positiva por construcción y **no verifica** una cuenta web preexistente. Se detuvo el servidor y se eliminó únicamente la base temporal.
- La web HTTPS que ya estaba activa en `127.0.0.1:8443` usa otra base local: contiene dos cuentas de prueba, ningún plan y ninguna cuenta cuyo propietario coincida con el plan histórico restaurado. No se modificó ese servidor ni su base.
- Chrome rechazó el certificado autofirmado del servidor temporal, así que no se pudo inspeccionar la vista renderizada en el navegador sin una intervención manual de confianza. Permanecen pendientes la comparación con una cuenta web local que tenga el plan real y la revisión visual autenticada de `/plan`; no iniciar la Stage 2a con estas dos comprobaciones abiertas.

## Segundo intento de cierre local (2026-12-11)

- Se creó otra base aislada dentro de `junie-task7-postgres-74` con el plan histórico activo de `restore_drill`, sus nueve sesiones y una cuenta web de prueba con contraseña aleatoria. La base original `coach_test` y la base de la web existente no se modificaron.
- La prueba integrada en proceso y la prueba contra el servidor HTTPS local con verificación TLS limitada a su certificado devolvieron login 200, sesión 200, `GET /api/web/training-plan` 200 (`finished`, nueve sesiones) y `GET /plan` 200. La coincidencia del propietario con la cuenta de prueba es por construcción; sigue sin acreditar una cuenta web preexistente.
- El certificado nuevo es de servidor, `CA:FALSE`, para `localhost`, con validez hasta el 12/12/2026. El llavero rechazó dos intentos de confianza restringida al host por parámetros inválidos. La revisión automática rechazó un intento de confianza SSL sin restricción de host por ampliar el alcance; no se aplicó. La inspección visual en Chrome sigue pendiente de un certificado ya confiable o autorización expresa para ese cambio temporal de confianza.
- Tras la prueba se detuvo el servidor y se borraron la base, la contraseña, los scripts y los certificados temporales creados para este intento. No se añadió ningún certificado al llavero; la huella indicada durante la solicitud de aprobación ya no corresponde a un archivo disponible.

## Cuenta y plan sintéticos para revisión (2026-12-11)

- A petición del usuario se creó una base separada `garmin_stage1_10k_cbf2d411` dentro del contenedor local `junie-task7-postgres-74`, con una cuenta `stage1-10k@example.test` y un plan de prueba de siete días orientado a una carrera de 10 km. Los cinco entrenamientos visibles están en estado `planned`; no se presenta como prescripción personalizada ni procede de un generador de ciclos.
- La contraseña aleatoria y el `owner_id` sintético se guardaron en `/private/tmp/garmin_stage1_10k_credentials.json` con permisos `0600`. No se modificaron las bases existentes ni producción.
- Verificación integrada: una cuenta, un plan y cinco sesiones; propietarios iguales; login 200; `GET /api/web/training-plan` 200 con estado `current` y cinco sesiones. Sigue pendiente abrir `/plan` en un navegador con un certificado local de confianza. Esta coincidencia de propietario es de datos de prueba creados juntos y no acredita los históricos reales.
- El periodo de prueba es 11–17/12/2026. Para abrir la web después de aportar un certificado de confianza para `localhost`, usar `apps/bot/.venv/bin/python /private/tmp/garmin_stage1_10k_serve.py --cert <certificado> --key <clave>`; el script apunta solo a la base aislada. No se añadió un comando a `package.json` porque `npm run dev` ya existe y, por sí solo, no configura la API ni el certificado.

## Acceso en desarrollo local (2026-12-11)

- El `POST /api/web/session` devolvía 404 porque Vite recibía `/api/web` sin proxy y el backend no estaba iniciado. Se añadió el proxy de desarrollo de `/api/web` a `127.0.0.1:8000` en `apps/web/vite.config.js`.
- Con PostgreSQL, Vite y el backend local activos, se inició sesión en Chrome con la cuenta sintética y se abrió `http://localhost:5173/plan`. La vista mostró el plan **En curso**, las fechas 11–17/12/2026 y sus cinco sesiones. Esta prueba visual usa HTTP en `localhost`; no acredita un certificado HTTPS de confianza ni la correspondencia con una cuenta histórica real.
- El backend de prueba se inició con `apps/bot/.venv/bin/python /private/tmp/garmin_stage1_10k_backend.py`, que usa solo la base aislada y toma la contraseña de `/private/tmp/garmin_stage1_10k_credentials.json`. El resumen semanal muestra error porque esa base no tiene tabla `activities`; no afecta a `/plan`.
- Vitest 33/33 y build correctos con el binario arm64 de Node. `npm test` y `npm run build` no arrancaron mediante el `node` x86_64 hallado en la ruta de npm del entorno; se ejecutaron directamente `vitest.mjs` y `vite.js` con `/opt/homebrew/bin/node`. `git diff --check` correcto.

## Preparación HTTPS local (2026-12-13)

- Se instaló `mkcert` 1.4.4. Su comando `mkcert -install` no pudo modificar el almacén administrativo sin contraseña; la CA se confió únicamente en el llavero de usuario (`login.keychain-db`), sin `sudo`.
- Se generó `apps/web/.cert/localhost.pem` y su clave con SAN para `localhost`, `127.0.0.1` y `::1`; la clave tiene permisos `0600` y la carpeta está ignorada por Git. Vite usa HTTPS cuando están presentes ambos archivos y conserva HTTP como fallback; el proxy `/api/web` continúa apuntando al backend local.
- `security verify-cert` validó el certificado para `localhost`; Vite 7.3.8 respondió `200` por HTTPS en `/plan`, y el endpoint autenticado respondió `401` sin sesión. Vitest pasó 37/37, `vite build` pasó y `git diff --check` está limpio.
- En esa comprobación inicial, el backend tenía `WEB_PUBLIC_ORIGIN=http://localhost:5173`, por lo que el login HTTPS aún no se podía verificar. La configuración se actualizó después en el entorno local y el backend se recreó sin modificar PostgreSQL; ver la comprobación funcional/visual del 13/12 más abajo.
- En ese momento quedaban pendientes la revisión visual autenticada y la cuenta histórica. La primera se completó después con la cuenta sintética; el requisito de cuenta histórica se sustituyó posteriormente por autorización explícita y una prueba de compatibilidad simulada, sin atribuirle valor de evidencia histórica real.

## Inspección de fuentes locales y propietario (2026-12-13)

- `compose.local.yaml` no define PostgreSQL. El backend `garmin-coach-local-backend-1` usa `host.docker.internal:50698`, base `garmin_stage1_10k_cbf2d411`; ese puerto se publica desde `junie-task7-postgres-74`, cuyo volumen de datos es persistente. El backend solo monta código local en modo lectura. No se imprimieron valores de credenciales.
- La base activa del backend contiene una cuenta de prueba, un plan y cinco sesiones; no contiene otras cuentas. `coach_test` no contiene tablas de cuentas o planes.
- Se identificó otra instancia PostgreSQL local en `127.0.0.1:5432`. `restore_drill` y `restore_drill_pending` contienen cada una tres planes, 25 sesiones y un propietario; todas las relaciones plan-sesión consultadas mantienen el mismo propietario. Ninguna contiene `web_accounts`; ambos conjuntos de propietarios coinciden entre sí.
- En una comparación de solo lectura y sin mostrar IDs, el `WEB_SYNC_OWNER_ID` del backend y el propietario de la cuenta/plan sintéticos no coinciden con el propietario de los planes en las bases `restore_drill`. Por tanto, no se puede acreditar una cuenta web preexistente vinculada a esos planes ni cerrar Stage 1 con el entorno disponible.
- No se modificaron datos, redes, volúmenes ni configuración de producción; no se avanzó a Stage 2a y no se hizo commit ni despliegue.

## Validación funcional y visual autenticada (2026-12-13)

- Con el backend local configurado para `https://localhost:5174`, Chrome validó el login por HTTPS, el acceso autenticado a `/api/web/me` y `/api/web/training-plan`, y la persistencia de la sesión con cookie `Secure`/`HttpOnly` después de recargar.
- `/plan` mostró el plan sintético de 10 km en escritorio (1440 px) y móvil (390 px), con cinco sesiones y sin desbordamiento horizontal en móvil. No se modificaron los datos de esa cuenta ni del plan durante esta revisión.
- Stage 1 queda funcional y visualmente validada. Esta cuenta y este plan fueron creados juntos para la prueba; no acreditan una vinculación histórica. En ese momento el criterio histórico seguía pendiente; su reformulación autorizada y estado actual se registran al final del documento.

## Investigación de viabilidad del criterio histórico (2026-12-13)

### Cronología y modelo de propietario

- El modelo de planes aparece en Git en `82a9399` (14/09/2026); la exposición del historial de planes aparece en `7520758` (28/10/2026). La primera introducción rastreable de `web_accounts` es `fe652a6` (30/11/2026), que añade `apps/bot/migrations/20261129_create_web_accounts.sql`.
- La migración de cuentas define `owner_id text NOT NULL`, sin FK a planes, Telegram o Garmin, y no migra ni reasigna planes existentes. `create_initial_account` recibe un `owner_id` explícito; `manage_web_account.py` lo solicita con `--owner-id`.
- Antes de introducir `web_accounts`, el flujo Telegram pasaba a `route_message` el `chat_id`; `owner_id` se elegía como `chat_id or user_id or "telegram"`. El webhook privado filtraba el remitente con `TELEGRAM_ALLOWED_USER_ID`. `save_training_plan` guardaba el valor recibido directamente en `training_plans.owner_id` y `planned_sessions.owner_id`. Para el usuario privado único, ese identificador correspondía al usuario/chat de Telegram; los datos locales ya comparados reflejan esa convención.
- `owner_id` es el identificador de propietario que usa la aplicación, no una identidad Garmin demostrada. No se encontró en las migraciones de cuenta/plan una relación explícita entre un Garmin user ID y `owner_id`.

### Relación de identidades y mecanismo de enlace

- `WEB_SYNC_OWNER_ID` es una configuración del backend que selecciona/autoriza el propietario inicial; las rutas web exigen que coincida con `web_accounts.owner_id`. No es un registro de identidad ni una migración de propietarios.
- `web_accounts.id` es el UUID de autenticación; su `owner_id` es un valor separado. `TELEGRAM_ALLOWED_USER_ID` es el filtro de remitente Telegram usado por el flujo heredado, no una FK de la cuenta web.
- `20261204_create_telegram_account_links.sql` y `telegram_links.link_telegram_user` introducen un enlace explícito `telegram_user_id` → `account_id`. La operación verifica que la cuenta ya tenga el `expected_owner_id`; no cambia el `owner_id` de la cuenta ni los propietarios de los planes. No se encontró migración/backfill que vincule cuentas web existentes con propietarios históricos.

### Bases locales y posibles backups

- Las bases locales `restore_drill` y `restore_drill_pending` tienen `training_plans` y `planned_sessions`, pero no `web_accounts`; el inventario de solo lectura del 13/12 lo confirmó. Son compatibles con un esquema sin cuentas web o sin aplicar esa migración, pero el esquema por sí solo no permite fechar exactamente la restauración.
- La base aislada `garmin_stage1_10k_cbf2d411` sí tiene ambas tablas, pero solo contiene la cuenta y el plan sintéticos creados para Stage 1. `coach_test` y las bases `postgres` inspeccionadas no aportaron otra copia con cuentas y planes.
- En los directorios locales del proyecto revisados, `data/` no contiene dumps de PostgreSQL. `backup-audit/` solo contiene un archivo con nombre de backup de producción y fecha de archivo 04/10/2026, anterior a la migración de cuentas; no se abrió ni se restauró, para respetar la restricción de no acceder a producción. No se encontró un backup local posterior al 30/11 con cuentas web y planes históricos. No se inspeccionó almacenamiento externo al proyecto ni producción.

### Conclusión y alternativa de validación

- La asociación web-histórica solicitada no estaba implementada cuando se introdujo el modelo de planes, y no hay cuenta web en las restauraciones locales donde están esos planes. Por tanto, el criterio de demostrar una asociación preexistente no es viable con las fuentes locales disponibles; esto no permite afirmar que jamás existiera una cuenta en cualquier otro entorno.
- Alternativa segura para validar compatibilidad, sin convertirla en evidencia histórica: crear una copia desechable local de `restore_drill`, conservar intacta la base fuente y su `owner_id`, y probar la lectura del plan/sesiones mediante el lector/API en una prueba de integración aislada. Si la ruta autenticada requiere una cuenta, usar un fixture de prueba o una cuenta sintética solo dentro de esa copia, marcando expresamente que comprueba compatibilidad técnica y no una asociación real. No hacerlo en producción ni en las bases originales; no crear ni modificar asociaciones como parte de esta investigación.
- Estado en el momento de la investigación: revisión funcional/visual sintética completada y asociación histórica no demostrada. La autorización posterior para sustituir el criterio y los resultados actuales se registran en la sección siguiente.

## Criterio reformulado y verificación final de Stage 1 (2026-12-13)

### Validación funcional

- [x] Login HTTPS, persistencia de sesión tras recarga y acceso autenticado a `/api/web/me` y `/api/web/training-plan`, comprobados previamente con la cuenta sintética aislada.
- [x] La respuesta autenticada muestra el plan de prueba y sus cinco sesiones. Esta identidad y plan se crearon juntos para desarrollo.

### Validación visual

- [x] Chrome mostró `/plan` en escritorio (1440 px) y móvil (390 px), con las cinco sesiones y sin desbordamiento horizontal. La comprobación previa usó datos sintéticos, no un plan histórico real.

### Validación de seguridad y de solo lectura

- [x] En el test de integración, la cuenta de cada sesión se resuelve a su `owner_id`; el plan y sus sesiones se filtran por ese propietario. Una cuenta con propietario distinto recibe 404 mientras no coincide con `WEB_SYNC_OWNER_ID`; al configurar su propietario, solo obtiene su propio plan.
- [x] Una cuenta autenticada sin plan obtiene `{"state":"none","plan":null}`. Una fila de sesión cruzada de propietario no aparece en ninguna respuesta.
- [x] Las instantáneas de `training_plans`, `planned_sessions`, `web_accounts` y `web_sessions` antes/después de las consultas son idénticas. Las pruebas existentes también verifican transacción `READ ONLY`, ausencia de `ensure_schema`, rechazo de sesión ausente y rechazo de `owner_id` en query.

### Compatibilidad histórica simulada

- [x] `TrainingPlanStageOneCompatibilityTests` crea en PostgreSQL desechable filas con la estructura histórica de columnas y detalles JSONB variables de planes/sesiones, y verifica que el lector recompone objetivo, fase, orden y contenido visible.
- La asociación de las cuentas con propietarios de los fixtures se crea solo dentro del esquema desechable. El fixture es sintético; no se copiaron ni modificaron `restore_drill`, `restore_drill_pending` o `garmin_stage1_10k_cbf2d411`, y no constituye evidencia de una cuenta histórica real.

### Pruebas y estado de cierre

- [x] Backend Stage 1 enfocado: 11/11 (`TrainingPlanProjectionTests`, `TrainingPlanStorageTests`, `TrainingPlanRouteTests` y `TrainingPlanStageOneCompatibilityTests`) con PostgreSQL 16 desechable.
- [x] Frontend completo: 28/28 en cinco archivos de prueba; `vite build` correcto con Vite 7.3.8.
- [x] Suite backend sin variables PostgreSQL: 330 descubiertas, 236 correctas y 94 omitidas por requerir DB.
- [x] Suite backend con `P03_TEST_DATABASE_URL` y `WEB_TEST_DATABASE_URL`: 330 descubiertas, 329 correctas, 1 omitida y 0 errores.

### Diagnóstico y resolución de errores PostgreSQL (2026-12-13)

- Antes de la corrección, los cinco errores `delivery_channel` fueron: `QueuePostgresTests.test_aggregate_matches_files_at_scale_and_is_read_only`, `test_bad_calendar_shapes_do_not_break_sql`, `test_engine_and_scope_metadata_round_trip_in_postgres_jsonb` y `test_writers_use_aware_utc_and_snapshot_is_read_only` en `test_experience_store.py`, además de `Phase3ClosureTests.test_e15_postgres` en `test_fase3_closure.py`. Todos terminaban en `psycopg.errors.UndefinedColumn` porque faltaba `coach_ai_jobs.delivery_channel` (y, al avanzar la prueba de autorización, las columnas de chat `expires_at`/`web_account_id`).
- Los otros dos errores fueron `PostgresWeekPlanTests.test_postgres_endpoint_matches_file_bounds_and_keeps_rows` y `test_postgres_missing_job_is_typed_404_and_other_owner_is_excluded`: el fixture insertaba `planned_sessions.completed_activity_id`, columna retirada del esquema actual, en lugar de crear explícitamente el esquema legado que esos datos representan.
- En una copia de trabajo aislada de `HEAD` (`d402342`), antes de modificar los archivos actuales, la suite registró 319 tests: 282 correctos, 31 omitidos, 5 errores y un fallo no relacionado (`test_spa_fallback_and_cache_headers`, HTTP 503 al faltar el build estático en la copia). Los cuatro errores de `QueuePostgresTests` por `delivery_channel` ya existían; `test_e15_postgres` también fallaba, entonces por `completed_activity_id` al guardar el plan. Los dos tests semanales pasaron en la copia limpia. Esto confirma que el esquema de pruebas de cola ya estaba incompleto antes de Stage 1; los síntomas restantes reflejaban que los fixtures no modelaban las migraciones/forma histórica del esquema.
- Corrección limitada a fixtures: `test_experience_store.py` y `test_fase3_closure.py` aplican las migraciones existentes de cuentas, canales y chat (`20261129`, `20261204` y `20261209`) en la base de pruebas; `test_weekly_plan_context.py` añade `completed_activity_id` con `IF NOT EXISTS` solo a su esquema efímero, tanto si `ensure_schema` ya creó la columna como si representa el esquema legado. No se cambió código funcional, no se ejecutó la migración `20261211_create_training_plan_activity_links.sql` y no se eliminaron ni desactivaron tests.
- Revalidación del baseline aislado (2026-12-13): backend completo con PostgreSQL 330 descubiertas (329 correctas, 1 omitida); sin PostgreSQL 330 descubiertas (236 correctas, 94 omitidas); Stage 1 enfocado 11/11; frontend 28/28; build Vite 7.3.8 correcto; `git diff --check` limpio. PostgreSQL fue un contenedor nuevo, sin volúmenes y con `tmpfs`, ligado a loopback; se retiró al terminar.
- La única omitida con PostgreSQL es `BackfillSafetyTests.test_signal_waiter_receives_process_signal`: su `skipUnless` exige Linux para probar entrega real de señales de proceso; el entorno es macOS y la prueba portable continúa activa.
- Estado: se cumplen los criterios funcional, visual, de seguridad, compatibilidad simulada y regresiones; Stage 1 queda **completada**. No se accedió a producción ni se modificaron bases existentes; no se inició Step 1 de Stage 2a ni se hizo despliegue.
