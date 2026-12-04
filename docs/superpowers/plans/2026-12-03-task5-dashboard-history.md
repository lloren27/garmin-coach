# Tarea 5: dashboard persistente e histórico mensual — plan de implementación

> **Para la ejecución:** seguir `superpowers:executing-plans`, paso a paso. Las casillas indican trabajo pendiente. Este documento es para revisión; no autoriza implementación, commit, push ni activación en producción.

**Goal:** consultar resumen semanal, histórico mensual y detalle de actividad desde los datos persistidos del deportista autenticado.

**Architecture:** PostgreSQL `activities` será la fuente de las actividades de ambas vistas. Una capa de lectura filtrará siempre por propietario; una proyección compartida calculará campos visibles y totales. La última sincronización aportará únicamente metadatos de recepción y estado de proveedores para el propietario al que pertenece.

**Tech Stack:** FastAPI, psycopg, PostgreSQL, Vue 3, Vite, unittest y Vitest. Sin dependencias nuevas previstas.

**Spec:** `docs/superpowers/specs/2026-11-29-web-coach-design.md`. Plan general: `docs/superpowers/plans/2026-11-29-web-coach.md`, Tarea 5.

## Estado de partida y alcance

- Completado: backfill, escritura incremental tras guardar `/sync`, despliegue y comprobación con sincronizaciones reales. No repetir el backfill ni reimplementar el upsert.
- Verificado el 03/12/2026: 272 actividades, 381 identidades y un conflicto persistido. Son evidencias históricas, no constantes para las pruebas.
- Existe login y dashboard Vue. Los bloques 5.1, 5.2 y 5.3 están implementados; la validación SQL y la revisión visual integrada se completaron localmente en 5.4.
- Los bloques 5.1 y 5.2 tienen validación SQL y de autenticación completada; 5.3 tiene revisión visual desktop/móvil completada.
- Esta entrega no incluye chat, edición de entrenos, resolución de conflictos, gráficos avanzados ni cambios del plan del coach.
- La discrepancia de propietario de bienestar no se corrige aquí. No se mostrarán métricas de bienestar de otro propietario.

## Restricciones generales

- Semana de lunes a domingo y día actual calculados en la API con `Europe/Madrid`.
- `activity_date` asigna día y mes; `started_at_utc` ordena dentro del día. No reconstruir la fecha local desde el navegador.
- El propietario procede de `require_web_account`; ningún endpoint acepta un propietario elegido por el cliente.
- Consultas de lectura parametrizadas; ningún GET crea tablas ni ejecuta migraciones.
- Mantener el aislamiento entre sesión web y `SYNC_SECRET`, las cookies existentes, CSP y mismo origen.
- `WEB_ENABLED=false` sigue cerrando las rutas web sin detener el upsert incremental.
- Conservar registros en conflicto, sin fusión ni borrado automáticos. Los totales que los incluyan se etiquetan como provisionales.
- Conservar los cambios locales existentes. Los datos de producción no se exportan para pruebas.
- No se cambia el build, las dependencias, el worker ni la cola de Telegram.

## Riesgos que deben quedar probados

1. Entreno cerca de medianoche o de un cambio de mes: se incluye según `activity_date`, aunque su instante UTC caiga en otro día (5.1 y 5.2).
2. Cuenta ajena o UUID conocido de otro deportista: nunca revela la actividad ni sus orígenes (5.2).
3. Último sync reciente pero persistencia incompleta: no presentar la recepción del sync como prueba de actualización de todas las actividades (5.1).
4. Dos actividades conservadas por conflicto: ambas se identifican y los totales avisan de posible duplicación (5.1–5.3).
5. Respuestas HTTP que llegan fuera de orden al cambiar mes/filtro: la interfaz no mezcla periodos ni conserva datos tras cerrar sesión (5.3).

## Archivos y responsabilidades

| Archivo | Cambio previsto |
| --- | --- |
| `apps/bot/app/activity_repository.py` | Añadir lecturas por propietario, fechas e ID; no modificar la escritura ya desplegada. |
| `apps/bot/app/web_activities.py` (nuevo) | Proyección segura, validación de mes/filtro, agregados compartidos y servicios de listado/detalle. |
| `apps/bot/app/web_dashboard.py` | Calcular la semana desde filas persistidas y separar metadatos del sync. |
| `apps/bot/app/main.py` | Conectar dashboard y añadir rutas de histórico/detalle con autenticación. |
| `apps/bot/tests/test_activity_repository.py` | Pruebas SQL de lectura en PostgreSQL desechable. |
| `apps/bot/tests/test_web_dashboard.py` | Contrato semanal, fechas, metadatos e integración de dashboard. |
| `apps/bot/tests/test_web_activities.py` (nuevo) | Contrato mensual/detalle, aislamiento y paridad. |
| `apps/web/src/App.vue`, `App.test.js`, `style.css` | Navegación autenticada y enlace entre resumen, histórico y detalle. |
| `apps/web/src/ActivityHistory.vue`, `ActivityDetail.vue` (nuevos) | Vistas y estados de carga/vacío/error. Tests junto a cada componente. |
| `docs/web-dashboard-local.md` | Instrucciones de prueba, revisión y estado real de despliegue. |

## Contrato de lectura compartido

Decisiones propuestas para esta entrega:

- ID público: UUID de `activities.id`, nunca el ID de Garmin, Strava o Zepp. Los enlaces del dashboard usarán este UUID.
- Lectura base: `read_activity_range(owner_id: str, start: date, end_exclusive: date) -> list[dict]`. Incluye ID, fecha, inicio UTC, deporte, documento, `last_seen_at` y `has_conflict`. El rango usa `>= start AND < end_exclusive`.
- Lectura individual: `read_activity_detail(owner_id: str, activity_id: UUID) -> dict | None`. Actividad y fuentes se consultan con el mismo propietario.
- Orden: `activity_date DESC, started_at_utc DESC NULLS LAST, id DESC`. El UUID resuelve empates; el inicio ausente se conserva como `null`.
- `has_conflict` usa `EXISTS` sobre `activity_conflicts` del mismo propietario y pertenencia a `activity_ids`. No hacer un JOIN que multiplique filas por conflicto/origen.
- Proyección: `project_activity(row: dict) -> dict`; agregación: `aggregate_activities(rows: list[dict]) -> dict`, en `web_activities.py`. Ambas vistas usan estas funciones.
- Listado visible: `id`, `date`, `started_at`, `sport`, `duration_minutes`, `distance_km`, `has_conflict`. `started_at` será UTC normalizado o `null`; fecha y deporte provienen de las columnas persistidas.
- Mantener inicialmente la regla de redondeo del dashboard: minutos redondeados por sesión y distancia a dos decimales por sesión; sumar esos valores para que las tarjetas coincidan con las filas. Fuerza no suma distancia. No introducir una nueva medida de carga entre deportes.
- Valores no numéricos, infinitos, NaN, booleanos o negativos no aportan tiempo/distancia a los totales. El detalle conserva ausencia como `null`, no inventa mediciones. Añadir casos de prueba para estos valores.
- El dashboard mantiene carrera, bici y fuerza. Histórico añade `swimming` y `other` para no ocultar actividades existentes; los deportes desconocidos se etiquetan como «Otro» en la interfaz sin modificar el dato guardado.
- Los totales incluyen cada fila persistida una vez. Si hay filas conflictivas, devolver `conflicted_activities` y `totals_provisional=true`; mostrar «Hay actividades con coincidencias pendientes; los totales pueden incluir duplicados». No descontar ni elegir una de las filas sin revisión.

## 5.1 — Punto 1: conectar el dashboard con `activities`

**Resultado:** el resumen de una semana antigua sigue disponible aunque esa semana haya salido de la última instantánea de sync.

**Interfaces:** mantener `GET /api/web/dashboard?week=YYYY-MM-DD`; cambiar el constructor a `build_dashboard(activities: list[dict], sync_metadata: dict | None, week_start: str | None, now: datetime | None = None) -> dict`. Añadir `week_bounds(week_start, now)` para obtener lunes e inicio del lunes siguiente antes de consultar.

- [x] Escribir y ejecutar prueba SQL: dos propietarios con actividades en el mismo día; `read_activity_range` devuelve solo las del solicitado y excluye el límite superior. Añadida a `tests.test_activity_repository`; ejecutada en PostgreSQL desechable durante 5.4.
- [x] Escribir prueba de regresión: la instantánea contiene una actividad de 99 km, pero `activities` contiene otra de 10 km en esa semana; el dashboard informa únicamente los 10 km persistidos.
- [x] Escribir prueba histórica: actividad fuera de los 120 días de la instantánea, pero dentro de la semana pedida; aparece en el dashboard.
- [x] Escribir pruebas de lunes/domingo, cambio de año, febrero bisiesto y medianoche UTC frente a fecha local. Una fecha `week` que no sea lunes devuelve 422. Una semana futura válida devuelve vacío.
- [x] Ejecutar las pruebas nuevas; antes de implementar faltaban la interfaz `week_bounds` y el módulo de proyección, y tras el cambio las pruebas HTTP/cálculo pasan.
- [x] Implementar `read_activity_range` con filtro de propietario, rango semiabierto, `EXISTS` de conflicto del mismo propietario y orden estable. La ejecución SQL contra esquema desechable pasó en 5.4.
- [x] Implementar la proyección y agregación compartidas. Las pruebas verifican métricas inválidas, fecha local, conflicto y totales provisionales.
- [x] Adaptar `web_dashboard.py` y la ruta para consultar el rango persistido; conservar los campos existentes y añadir los campos de advertencia de conflictos.
- [x] Separar frescura: `last_sync_at` y `data_status` describen recepción del sync. `latest_activity_seen_at` es el máximo de `last_seen_at` del rango o `null`; Vue etiqueta «Última sincronización recibida».
- [x] Mantener la vinculación actual `WEB_SYNC_OWNER_ID`: 503 si falta configuración, 404 para otra cuenta, y no cargar `load_sync` para una cuenta no vinculada. Las actividades no se leen desde ese documento ni se usan como fallback SQL.
- [x] Probar falta de sync con actividades persistidas, rango vacío (200) y error de BD sanitizado (503). La prueba explícita de tabla `activities` inexistente pasó con PostgreSQL desechable: la ruta devolvió 503 con detalle sanitizado.
- [x] Ejecutar `tests.test_web_dashboard` y `tests.test_web_activities`.
- [x] Ejecutar las pruebas SQL de `tests.test_activity_repository` con PostgreSQL desechable; el 04/12 pasaron usando `WEB_TEST_DATABASE_URL`.

**Criterio de aceptación:** semana antigua consultable, totales provenientes únicamente de `activities`, fechas coherentes con Madrid, conflicto visible y ausencia de accesos ajenos.

## 5.2 — Histórico mensual y detalle autenticados

**Avance local (04/12/2026):** las funciones de listado mensual/detalle y ambas rutas ya están implementadas con el propietario de `require_web_account`, DTOs allowlist y acceso SQL de solo lectura. En la revisión inicial, las pruebas SQL estaban pendientes; se ejecutaron con `WEB_TEST_DATABASE_URL` en la validación integrada 5.4. No se aplicaron migraciones en producción, no se cambió Railway y `WEB_ENABLED` sigue apagado.

**Interfaces nuevas:**

- `GET /api/web/activities?month=YYYY-MM&sport=running&limit=50&offset=0`.
- `month` obligatorio y estricto; mes inválido, deporte fuera de `running/cycling/strength/swimming/other`, `limit` fuera de 1–100 u offset negativo devuelven 422. Sin `sport`, incluir todos.
- Respuesta mensual: `month`, `range:{start,end_exclusive}`, `sport`, `items`, `total`, `limit`, `offset`, `has_more`, `sports`, `conflicted_activities`, `totals_provisional`.
- `total` y `sports` corresponden al mes y filtro completos, no solo a la página. Obtener página, conteos y totales en una misma transacción `REPEATABLE READ READ ONLY`, configurada en la conexión antes de la primera consulta, para que compartan snapshot aunque haya una sincronización concurrente. Cerrar la transacción al terminar la petición.
- `GET /api/web/activities/{id}`: UUID inválido 422; inexistente o ajeno 404 con el mismo cuerpo. Devuelve la proyección base, `last_seen_at`, `sources` (nombres de proveedores únicos) y métricas opcionales `duration_s`, `distance_km`, `avg_hr`, `max_hr`, solo si están presentes y son válidas. Fuerza conserva distancia `null`.
- Nunca devolver `document` bruto, IDs de proveedor, tokens, errores internos ni el contenido completo del conflicto.

**Funciones:** `read_activity_month(owner_id, start, end_exclusive, sport, limit, offset) -> dict` en repositorio; `get_activity_month(owner_id, month, sport, limit, offset) -> dict` y `get_activity_detail(owner_id, activity_id) -> dict | None` en `web_activities.py`.

- [x] Añadir y ejecutar en PostgreSQL desechable pruebas mensuales para meses de 28/29/30/31 días, año nuevo, inicios UTC nulos y empates de fecha/hora; añadir la prueba unitaria de límites mensuales.
- [x] Añadir y ejecutar en PostgreSQL desechable la prueba de paginación con 51 filas: orden estable, páginas sin solaparse en una BD estable y agregados invariantes.
- [x] Añadir y ejecutar en PostgreSQL desechable la prueba que inserta desde una segunda conexión entre página y agregados, y consulta de nuevo.
- [x] Añadir pruebas de filtros/deporte no soportado y «Todos» con natación/otros; comparar semana con actividades de dos meses, los mismos tres deportes, IDs, métricas y conflicto.
- [x] Añadir pruebas de aislamiento de dos propietarios para listado, conteos, conflicto y detalle; las rutas rechazan `owner_id` en query con 422. La verificación SQL pasó en 5.4.
- [x] Ejecutar las pruebas SQL nuevas con `WEB_TEST_DATABASE_URL` desechable y confirmar el snapshot compartido. No se registró un resultado rojo de línea base antes de implementar; el 04/12 las pruebas PostgreSQL pasaron.
- [x] Añadir consultas y DTOs de lista blanca. Las rutas usan `asyncio.to_thread`; los errores se traducen a respuestas genéricas.
- [x] Aplicar `require_web_account` a las rutas y conservar el cierre de `WEB_ENABLED`; las pruebas PostgreSQL de sesión/SYNC_SECRET pasaron en 5.4.
- [x] Histórico y detalle usan el propietario autenticado y no cargan el sync global; pruebas de rutas verifican el owner de sesión y que `load_sync` no se invoca.
- [x] Probar paridad semanal con datos de dos meses: IDs, agregados para carrera/bici/fuerza y advertencia de conflicto coinciden con el dashboard.
- [x] Probar errores de BD sanitizados, UUID inválido, 404 y que documentos/IDs externos no salen en respuestas.
- [x] Ejecutar pruebas de autenticación con PostgreSQL (sin sesión, `SYNC_SECRET` aislado y `WEB_ENABLED=false`) y las pruebas SQL omitidas; el 04/12 pasaron con la base desechable.

Validación local inicial del 04/12/2026: `.venv/bin/python -m unittest tests.test_web_activities tests.test_web_dashboard tests.test_activity_repository tests.test_web_routes_auth` terminó `OK` (63 pruebas, 28 omitidas porque en esa ejecución no se configuró `WEB_TEST_DATABASE_URL`). La suite completa, `.venv/bin/python -m unittest discover -s tests`, terminó `OK` (272 pruebas, 61 omitidas); `git diff --check` pasó. La validación posterior con PostgreSQL desechable queda registrada en 5.4.

**Criterio de aceptación:** navegación mensual y detalle completos, paginación consistente dentro de cada respuesta y 404 indistinguible para actividades ajenas/inexistentes.

## 5.3 — Vistas Vue y navegación

**Decisión propuesta:** mantener Vue sin añadir un router para tres vistas. `App.vue` controla `/`, `/history/YYYY-MM` y `/activities/<uuid>` con History API y `popstate`; extraer solo las vistas nuevas, sin reorganizar el resto de la aplicación.

**Avance local (04/12/2026):** están implementadas las vistas y la navegación con History API; el estado de mes/deporte/página queda en la URL para volver del detalle y recargar enlaces. El cambio de mes/filtro reinicia `offset`, las respuestas antiguas se ignoran, los 401 y logout limpian la vista privada, y una recarga completa de una página histórica vuelve a `offset=0`. Las pruebas Vue y la compilación pasan; la revisión visual que estaba pendiente se completó en 5.4. No se activó `WEB_ENABLED`, ni se cambió Railway.

- [x] Añadir tests de navegación «Resumen» / «Histórico», selección de mes, filtro, páginas, abrir detalle y volver conservando mes/filtro/página.
- [x] Añadir tests de rutas directas y `popstate`; comprobar el shell SPA y el 404 de `/api/web/*` con `DashboardRouteTests.test_spa_fallback_and_cache_headers`.
- [x] Implementar `ActivityHistory.vue`: el mes inicial procede de la fecha actual de Madrid, selector de mes y deporte, resumen mensual, lista paginada y estados carga/vacío/error. La API proporciona los límites del rango.
- [x] Implementar `ActivityDetail.vue`: deporte, fecha, hora si existe, tiempo, distancia cuando procede, métricas disponibles, proveedores y conflicto. Las métricas ausentes se muestran como «Sin dato».
- [x] Enlazar cada fila del dashboard al UUID persistido del detalle.
- [x] Al cambiar mes o filtro, volver a la primera página e ignorar respuestas anteriores; al recargar la vista histórica, usar `offset=0` porque el offset no promete estabilidad entre peticiones.
- [x] Si una petición devuelve 401, volver al login y limpiar datos; el logout limpia dashboard, histórico y detalle, y las respuestas tardías no repueblan la interfaz.
- [x] Añadir tests de conflicto visible, datos opcionales ausentes, detalle 404, error de red y respuesta tardía tras cambiar mes o cerrar sesión.
- [x] Completar revisión visual en navegador móvil. Revisión integrada en Chrome headless para escritorio y viewport móvil; se añadieron estilos responsive, etiquetas accesibles, foco en el título al navegar y renderizado escapado sin `v-html`.
- [x] Ejecutar `npm test` y `npm run build` en `apps/web`.

Validación local del 04/12/2026: `npm test` terminó OK (13 pruebas); `npm run build` terminó OK. `DashboardRouteTests.test_spa_fallback_and_cache_headers` terminó OK y confirmó que `/history/2026-11` sirve el shell mientras `/api/web/unknown` conserva el 404. `git diff --check` pasó.

**Criterio de aceptación:** se puede recorrer resumen → mes → actividad → mes sin perder el contexto, tanto en móvil como en escritorio.

## 5.4 — Validación integrada y preparación de entrega

- [x] Levantar PostgreSQL desechable con migraciones y dos cuentas sintéticas; no reutilizar la base de producción.
- [x] Ejecutar `npm test` y `npm run build` en `apps/web` antes de las pruebas Python de fallback SPA que esperan `apps/web/dist`. Resultado esperado: tests correctos y build generado sin errores.
- [x] Ejecutar en `apps/bot`, con `WEB_TEST_DATABASE_URL` apuntando a esa base: `.venv/bin/python -m unittest tests.test_activity_repository tests.test_web_dashboard tests.test_web_activities tests.test_web_auth`.
- [x] Ejecutar las regresiones de sincronización: `.venv/bin/python -m unittest tests.test_fase1_storage tests.test_sync_request tests.test_wellness_persistence`. Configurar también `P03_TEST_DATABASE_URL` desechable para no omitir su integración.
- [x] Confirmar que las suites anteriores terminan con `OK`, sin omitir pruebas de integración por falta de conexión. Reutilizar resultados previos si el código, el build y los fixtures no han cambiado.
- [x] Comprobar login, semana antigua, mes, detalle, filtros, retorno, logout y conflictos en preview con HTTPS local; alternativamente usar el navegador compatible previsto en el runbook sin relajar `Secure`.
- [x] Comprobar `WEB_ENABLED=false`: rutas web 404 y sincronización/upsert operativos, incluido fallo controlado del upsert que no invalida el sync guardado.
- [x] Registrar pruebas, omisiones, capturas de la interfaz con datos sintéticos y límites conocidos; ejecutar `git diff --check`.
- [x] Revisar el diff y preparar un commit acotado autorizado por el usuario. Excluir `docs/guia-plan-nuevo.md` y los artefactos temporales de `apps/bot/.step54-postgres.z1Ss6i/`.

**Resultado integrado (04/12/2026):** `npm test` pasó (13/13) y `npm run build` terminó correctamente; el fallback SPA pasó después del build. Las pruebas Python con PostgreSQL desechable sumaron 79 casos: 77 pasaron en la primera ejecución y las 2 pruebas de `test_delay_notice_migration` pasaron al repetirlas tras añadir el fixture sintético que faltaba únicamente en `garmin_coach_step54`. La validación no usó producción. El preview HTTPS confirmó login, aislamiento por propietario, dashboard, histórico, detalle, filtros, retorno y logout; `WEB_ENABLED=false`, rutas 404 y persistencia del sync ante fallo de upsert quedaron cubiertos por pruebas. Chrome headless generó capturas desktop/móvil en `apps/bot/.step54-postgres.z1Ss6i/` (`dashboard-desktop.png`, `dashboard-mobile.png`, `history-desktop.png`, `history-mobile.png`, `detail-desktop.png`, `logout-desktop.png`); no hizo falta conceder permiso macOS de grabación de pantalla. La prueba explícita de tabla inexistente pasó en PostgreSQL desechable con 503 sanitizado. Safari nativo no se revisó; el despliegue y las pruebas de producción quedan para una fase posterior.

## Entrega y puerta de activación

Orden propuesto de revisión: **5.1 dashboard persistente → 5.2 API de histórico → 5.3 interfaz → 5.4 validación**. Cada bloque puede revisarse sin esperar a los siguientes; publicar código requiere autorización.

El cierre técnico de la Tarea 5 exige todos los criterios anteriores y build correcto. No exige activar `WEB_ENABLED` en esta misma ejecución.

Para estrenar dashboard e histórico antes del chat habrá que aprobar expresamente esa entrega anticipada y actualizar la condición del plan general, que actualmente espera al chat. Antes de activar: revisar migraciones de autenticación realmente aplicadas, crear/vincular la cuenta inicial mediante el comando existente, fijar `WEB_SYNC_OWNER_ID`, comprobar origen/proxy/sesiones y preparar rollback. No crear otro servicio Railway: se mantiene el mismo origen y servicio.

El conflicto existente se presenta como pendiente y sus totales como provisionales. Resolverlo o corregir la titularidad de bienestar son trabajos separados que no deben introducirse como cambios implícitos en esta entrega.

## Decisiones para revisión

Este plan propone totales provisionales con conflictos incluidos, paginación de 50 elementos, detalle con lista blanca de métricas y navegación sin dependencia nueva. Son decisiones de implementación revisables antes de ejecutar. No se han modificado código, configuración ni datos de producción al redactarlo.
