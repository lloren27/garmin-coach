---
sessionId: session-261204-111119-x0sd
---

# Requirements

### Objetivo

Roadmap incremental para consultar, vincular resultados, editar y generar ciclos de entrenamiento multisemana según el objetivo que elija la persona.

### Alcance funcional y decisiones de producto

- Entregar primero una vista web de solo lectura del plan vigente.
- En la web, distinguir `sin plan`, `aún no empezado`, `vigente` y `terminado` según las fechas del plan y el día en `Europe/Madrid`. Mostrar el plan terminado con un aviso claro para poder consultar y, desde la Stage 2a, confirmar sus resultados.
- Dividir la vinculación en 2a (vincular/desvincular, confirmar resultado, parcial y manual) y 2b (sustituciones, sesiones partidas y bricks).
- Vincular una actividad no significa cumplir la sesión: la persona confirma el resultado después de ver la evidencia.
- La tabla de vínculos registra actividades; `planned_sessions.status` registra el resultado confirmado. Una sesión con vínculos y estado `planned` está pendiente de confirmar. Solo se puede modificar una sesión en `planned` y sin vínculos.
- Estados: `planned`, `completed_as_planned`, `partially_completed`, `substituted`, `manually_completed`, `skipped` y `superseded`. `skipped` es una decisión explícita de que no se hizo; `superseded` indica que un ciclo nuevo reemplazó la sesión.
- El objetivo elegido decide el plan: prueba de running (5K, 10K, media, maratón), prueba ciclista o Hyrox. Se entregan en ese orden.
- Un solo objetivo principal por ciclo.
- La generación parte del historial de la persona, que puede revisar y corregir.
- Generación determinista en Python dentro de la API. Ollama queda fuera; solo se consideraría en un experimento posterior, con evaluación ciega y métricas definidas de antemano.
- Al activar un ciclo nuevo, preservar el anterior y sus resultados.

### Fuera de alcance

- Registro web público, datos de otros propietarios, conexión Garmin individual o nuevas fuentes de actividad.
- Triatlón y varios objetivos simultáneos.
- Ajustes automáticos del plan, activación automática de borradores, ejecución de entrenamientos o prescripción clínica.
- Aplicar propuestas de `/ajustar` al plan.
- Producción, migraciones productivas, push o despliegues sin autorización expresa.

### Criterios de aceptación

- La primera entrega consulta el plan vigente sin escrituras.
- Asociar actividades no asigna un estado. La persona lo confirma y puede corregirlo o desvincular de forma auditable.
- Una sesión admite varias actividades ordenadas; cada actividad pertenece a una sola sesión.
- Se pueden abrir planes anteriores y confirmar sus resultados.
- Antes del primer cambio de un plan heredado se guarda una instantánea, de forma transaccional e idempotente. No se reconstruyen revisiones anteriores a ella.
- Toda escritura de sesiones pasa por un único servicio con revisión esperada. Las revisiones obsoletas se rechazan.
- Las propuestas de `/ajustar` sobre sesiones vinculadas o con resultado se marcan como inválidas.
- `/plan nuevo` no reemplaza un ciclo multisemana activo.
- Ningún generador se programa sin su especificación de reglas aprobada.
- Si faltan datos o falla una regla, se explica la limitación y no se genera el plan.

# Technical Design

### Implementación actual relevante

Revisado de nuevo en el commit `d402342`.

- `apps/bot/app/coach.py:build_week_plan` genera siete días con plantillas de maratón; el nombre de la carrera solo cambia el título.
- `apps/bot/app/main.py` lo guarda con `save_training_plan` en `/plan nuevo`, sustituyendo el plan activo.
- `apps/bot/app/store.py` persiste `training_plans` (con `revision`) y `planned_sessions`. `completed_activity_id` es texto sin FK; `activities.id` es UUID.
- `completed_activity_id` también se lee en el análisis, la valoración semanal, el contexto y el resolvedor de generación, y la validación de propuestas. No se ha encontrado un flujo que lo rellene; comprobar su presencia real en los datos antes de migrar o retirarlo.
- `/ajustar` encola una consulta y `apps/bot/app/pending_changes.py` guarda una propuesta validada. No se ha encontrado ninguna ruta que modifique sesiones guardadas.
- `apps/bot/app/activity_repository.py` lee actividades por `owner_id`; `apps/bot/app/web_activities.py:project_activity` limita los campos expuestos y marca duplicados.
- `apps/bot/app/main.py` protege los endpoints web con `require_web_account`; `apps/web/src/App.vue` implementa las rutas SPA.

### Decisiones de diseño

- Orden: lectura; 2a; 2b; edición e historial; objetivo y reglas de running; generador de running; ciclismo; Hyrox.
- La API autenticada deriva `owner_id` de la sesión y es la autoridad para leer y escribir.
- Un motor común (fases, descargas, disponibilidad, frenos por fatiga y dolor) y un módulo por disciplina con `baseline`, `phases`, `week` y `validate`.
- El código de generación va en `apps/bot/app/planning/`. `/plan nuevo` mantiene su comportamiento mientras no pise un ciclo multisemana.

### Flujo y componentes

```mermaid
graph LR
U[Vue Plan UI] --> A[FastAPI Plan API]
A --> P[Plan and Revision Store]
A --> R[Activity Repository]
A --> G[Planning Engine]
G --> M[Discipline Module]
M --> V[Rules Validator]
P --> DB[(PostgreSQL)]
R --> DB
```

### Contratos y datos

- `TrainingPlanRequest`: `discipline`, `event_type`, `event_date`, meta (terminar o marca), disponibilidad por día y limitaciones. En ciclismo, distancia y desnivel; en Hyrox, categoría y material.
- Punto de partida: volumen, días, sesión más larga, marcas o ritmos recientes y carga de otros deportes de las últimas 6 a 8 semanas.
- `TrainingPlanDraft`: rango, fases, semanas, sesiones y componentes. Se guarda separado del plan activo; no se activa si el plan activo cambió desde que se creó.
- En la Stage 2a, `planned_session_activities(session_id, activity_id, owner_id, position)`, con FK `(owner_id, session_id)` hacia la sesión y FK `(owner_id, activity_id)` hacia `activities(owner_id, id)`; añadir las claves únicas necesarias en las tablas referenciadas. Imponer `UNIQUE (owner_id, activity_id)` y `UNIQUE (session_id, position)`.
- En Step 1, mantener `completed_activity_id` intacto y añadir vínculos, snapshots y auditoría sin reescribir estados. Tratar nulos o cadenas vacías/blancas como ausencia; normalizar UUID y `activity:<uuid>` y abortar atómicamente ante formato, existencia, propietario, deporte o duplicidad inválidos. Retirar la columna solo mediante una migración posterior, tras adaptar e integrar todos sus lectores y obtener aprobación.
- En la Stage 2b, añadir `component_id` junto con la tabla de componentes y su FK.
- `training_plan_revisions(plan_id, revision, snapshot, created_at, actor, change_summary)`, única por `(plan_id, revision)` e inmutable. Cada cambio de contenido crea su instantánea en la misma transacción.
- Vincular y desvincular se registra en una auditoría aparte.
- Los ciclos multisemana llevan un campo explícito que los distingue de los planes semanales.
- Servicio de plan en `apps/bot/app/web_training_plans.py`. Si más adelante se aplican propuestas de `/ajustar`, deben pasar por él.

### UI

- Ruta `/plan` y `TrainingPlan.vue`.
- 2a: evidencia de actividad, vincular, desvincular y confirmar; acceso a planes anteriores.
- 2b: componentes ordenados y sustituciones diferenciadas de coincidencias.
- Edición: sesiones futuras, comparación de revisiones y activación con aviso de lo que ocurre con el plan anterior.
- Generación: objetivo, punto de partida corregible, borrador revisable y activación explícita.

### Seguridad y límites

- Sesión web, CSRF, origen permitido y aislamiento por propietario en cada endpoint.
- Proyecciones seguras, nunca el documento bruto de Garmin.
- Cuenta inicial y propietario configurado; sin acceso multicuenta.
- El chat y la entrega por Telegram mantienen su comportamiento, salvo que `/plan nuevo` rechaza reemplazar un ciclo multisemana activo.

### Reglas de trabajo

- Una etapa cada vez, con su plan de implementación revisado antes de programar.
- Rama local aislada con `git worktree`; el checkout del LaunchAgent permanece en `main`.
- Interruptores nuevos apagados por defecto.
- Al terminar una etapa, mostrar pruebas y diff y esperar aprobación.
- Si el código no coincide con este documento, avisar antes de continuar.

# Testing

- Etapa 1: sin plan, aún no empezado, vigente, terminado visible con aviso, error, autenticación, aislamiento y ausencia de escrituras.
- Etapa 2a: instantánea inicial, vínculo y deshacer, parcial, manual, `skipped`, confirmación no inferida, propietario cruzado, duplicados, concurrencia, planes anteriores y propuestas rechazadas; compatibilidad del análisis, valoración semanal, contexto y resolvedor de generación con los vínculos nuevos.
- Etapa 2b: sustitución, sesión partida, brick incompleto, orden y deshacer.
- Etapa 3: inmutabilidad, revisión obsoleta, `/plan nuevo` sin sobrescritura y conservación de resultados al archivar.
- Generación: una prueba determinista por regla, entradas límite, historial insuficiente y borrador obsoleto.
- En cada etapa: regresiones de dashboard, histórico, autenticación, chat y worker; `npm test` y `npm run build`. SQL solo en PostgreSQL desechable.

# Delivery Steps

### Stage 1: Ver el plan vigente en web

- Lectura autenticada y proyección segura.
- `TrainingPlan.vue` y ruta; fechas, objetivo, sesiones y estados. Fases solo si el plan las tiene. Distinguir los cuatro casos temporales; un plan terminado permanece visible con aviso.
- La nueva consulta del plan no ejecuta `ensure_schema`, DDL ni escrituras; la lectura actual de `load_active_training_plan_postgres` sí llama a `ensure_schema` y no se reutiliza sin resolver ese punto.
- Validar en una base PostgreSQL desechable la compatibilidad con la estructura histórica de planes y sesiones, el aislamiento entre propietarios, la cuenta sin plan y la ausencia de escrituras. La asociación sintética entre cuenta y propietario solo acredita compatibilidad técnica; no es evidencia de una cuenta histórica real.

**Hecho cuando:** la vista autenticada muestra las sesiones de los fixtures de compatibilidad y las comprobaciones de aislamiento y solo lectura pasan. No se requiere ni se afirma haber verificado un plan histórico real.

### Stage 2a: Vincular y confirmar resultados

- Tabla de vínculos y migración segura.
- Migrar `completed_activity_id` con prevalidación transaccional e idempotente, conservando la columna y los estados legacy durante Step 1. Adaptar y validar todos sus consumidores antes de proponer una migración separada que la retire.
- Instantánea previa al primer cambio, incluida la sustitución por `/plan nuevo`, en la misma transacción que la escritura.
- Sugerencias del mismo deporte y fecha cercana (Europe/Madrid).
- Vincular, deshacer y confirmar `completed_as_planned` o `partially_completed`; marcar `manually_completed` o `skipped`.
- Abrir planes anteriores.
- Servicio único de escritura con revisión esperada.
- `PendingChangeValidator` conserva la protección actual para sesiones completadas y añade el rechazo si existen vínculos nuevos.

**Cierre de Stage 2a — 14/12/2026:** completada y validada en entorno aislado con PostgreSQL efímero y datos sintéticos. Se aprobaron Steps 1–4 y se ejecutó el cierre de Step 5: regresiones backend con y sin PostgreSQL, worker, migraciones y concurrencia, Vitest, build y comprobaciones integradas HTTPS en escritorio y móvil. Resultados, mediciones, orden de migraciones y reversión: [registro de validación](2026-12-13-stage2a-test-baseline.md). Se mantiene `completed_activity_id`; los trabajos legacy no disponen de la garantía temporal de las capturas nuevas. Las sugerencias todavía no distinguen visualmente actividades del mismo deporte y fecha. No se ha activado el flag ni aplicado migraciones en entornos persistentes, y Stage 2b no se ha iniciado.

### Stage 2b: Sustituciones, sesiones partidas y bricks

- Componentes deportivos con orden estable.
- Añadir la tabla de componentes y `component_id` con su FK a los vínculos.
- Actividades de otro deporte como `substituted`, solo con confirmación.
- Resultado parcial cuando falte un componente.

**Cierre de Stage 2b — 16/12/2026: CLOSED.** La línea base funcional de producción es `ed625d6e4032cee4a88b8a1b33da2fed0e493fdd`, integrada en `main` y desplegada satisfactoriamente en Railway. El deployment fue `5968be97-1f6a-4bd4-be88-ba8c174da531`. Están activos los flags `TRAINING_PLAN_COMPONENTS_ENABLED`, `TRAINING_PLAN_ACTIVITY_LINKS_ENABLED`, `TRAINING_PLAN_ACTIVITY_WRITES_ENABLED` y `WEB_WELLNESS_ENABLED`. El worker de IA y los sincronizadores quedaron operativos.

Contraste de los criterios obligatorios aplicables a esta etapa:

- Componentes deportivos ordenados y vínculo con FK: migración y pruebas de backfill, aislamiento y compatibilidad superadas. La migración conservó 5 planes, 42 sesiones, 7 vínculos, 14 revisiones y 14 registros de auditoría; creó 42 componentes y no dejó vínculos sin componente. Son recuentos del momento de la migración, no necesariamente los actuales.
- Sustitución solo mediante confirmación, sesión partida, brick incompleto, orden y deshacer: cubiertos con datos sintéticos mediante pruebas de servicio, HTTP, componentes y validación integrada previa en navegador. También se comprobaron cobertura completa sin confirmación automática, confirmación explícita, rechazo de sustitución, reapertura y conflictos de revisión. La actividad multisport nativa queda fuera de alcance.
- Garantías heredadas de vínculo, resultado, propietario, revisiones y auditoría: regresiones de Stage 2a y Stage 2b superadas, incluido el rechazo de revisiones obsoletas, planes históricos y funcionamiento con el flag de componentes apagado. Los contextos semanales nuevos conservan la captura original; los históricos no se reconstruyen con el plan actual.
- La persona usuaria comunicó la validación directa en producción de consulta de su plan existente, registro y vinculación de actividades reales, guardado y persistencia tras recargar. Esta evidencia satisface la validación de escritura y persistencia de vínculos; no acredita sustituciones, bricks u otros flujos en producción.

Las pruebas locales y sus límites constan en [validación local](2026-12-15-stage2b-validation.md) y el procedimiento de migración en [migración y reversión](2026-12-15-stage2b-migration.md). Las pruebas sintéticas posteriores y la validación de usuario complementan, sin modificar, el carácter histórico de ese registro local. Los criterios de edición y generación de planes de las etapas posteriores no son requisitos pendientes de Stage 2b.

Antes del despliegue se restauró y verificó en PostgreSQL aislado el [backup cifrado](</Users/lloren27/Backups/garmin-coach/railway-stage2b-20261216-102440/postgres.dump.enc>), se ensayó la migración y se comprobó el timeout de bloqueos. El [registro de verificación](</Users/lloren27/Backups/garmin-coach/railway-stage2b-20261216-102440/verification.json>) documenta el resultado; SHA-256 del archivo cifrado: `3bb43f6ad87d0482282089ba3665058929bc006293f5af68b6b149850b6320cf`. Apagar el flag no hace compatible el backend anterior con el esquema migrado; una recuperación debe preservar datos y priorizar código compatible.

Limitaciones no bloqueantes para revisar durante Coach V4.1: la creación de planes nuevos desde la web todavía no está disponible y el selector puede mostrar «Actual» para un plan finalizado. Los flujos no ejecutados en producción conservan únicamente su evidencia de validación previa. La valoración automática de sesiones con varios componentes declara evidencia insuficiente en vez de comparar el conjunto con un único tramo. No se inició Coach V4.1 como parte de este cierre.

### Stage 3: Editar sesiones y versionar

- Editar sesiones futuras sin vínculo ni resultado.
- Instantánea por revisión y consulta histórica por fecha.
- Proteger los ciclos multisemana frente a `/plan nuevo`.
- Activación: archivar el anterior, conservar resultados y vínculos, y marcar `superseded` las sesiones futuras sin resultado salvo mapeo confirmado.

### Stage 4: Objetivo, punto de partida y reglas de running

- Modelo y formulario de objetivo; cálculo corregible del punto de partida.
- Interfaz común de disciplina.
- Especificación `docs/superpowers/specs/<fecha>-running-training-rules.md`, **aprobada antes de la Stage 5**.
- Para cada distancia: duración del ciclo, progresión, descargas, sesión larga, días duros, recuperación, tapering, mínimo de historial y casos no admitidos, con valores, justificación y casos de prueba.

### Stage 5: Generar ciclos de running

- Plantillas Python por distancia y fase.
- Validador conforme a la especificación; respetar disponibilidad, limitaciones, dolor y fatiga.
- Previsualización, ajustes y activación confirmada.

**Stage 5 — 19/12/2026:** especificación aprobada ([reglas de running](superpowers/specs/2026-12-19-running-training-rules.md)), con prueba de calibración y todo adaptado a cada atleta. El módulo es `apps/bot/app/planning/running.py`, con sus pruebas en `apps/bot/tests/test_running_rules.py` (atletas sintéticos de varios niveles). Pendiente: guardar las vueltas de Garmin en las actividades de carrera (cambio en el Mac) para calcular la prueba de 30 min con los últimos 20 min aunque se grabe con el calentamiento.

### Stage 6: Ciclismo

- Especificación propia aprobada: horas, FTP, intensidad, desnivel, fondo y tapering.
- Punto de partida con actividades y Wattwise; resolver discrepancias de FTP con el perfil.
- Alternativa sin potencia, por pulso o sensaciones.
- Módulo y pruebas.

**Stage 6 — 18/12/2026:** especificación aprobada ([reglas de ciclismo](superpowers/specs/2026-12-18-cycling-training-rules.md)). Las partes de Wattwise se descartan: Wattwise se retiró en el PR 23 y la carga se calcula en casa. El módulo es `apps/bot/app/planning/cycling.py`, con sus pruebas en `apps/bot/tests/test_cycling_rules.py`.

### Stage 7: fuerza según el objetivo

Cambio de orden del 19-12-2026: la fuerza orientada al objetivo (running o ciclismo), integrada en el perfil y el plan semanal, pasa a ser la Stage 7 ([reglas de fuerza](superpowers/specs/2026-12-19-strength-training-rules.md)). Hyrox pasa a la Stage 8.

### Stage 8: Hyrox

- Con un Hyrox como objetivo, todo el plan de la semana gira en torno a la prueba.

- Especificación propia aprobada, comprobando el reglamento vigente.
- Ocho tramos de 1 km, cada uno seguido de una estación: SkiErg, empuje de trineo, arrastre de trineo, burpees con salto, remo, farmer's carry, zancadas con saco y wall balls.
- Entrada manual de tiempos y cargas; alternativas cuando falte material.
- Módulo y pruebas.

# Primer encargo

> Lee este documento y el código. Prepara el plan de implementación de la Stage 1, sin escribir código todavía. Señala cualquier diferencia entre el documento y el repositorio.
