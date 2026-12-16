> Nota histórica: este documento describe principalmente V3 y la ruta anterior a V4.1. No refleja el enrutamiento V4.1; véase `coach-v4.1.md` para su estado y limitaciones.

# Funcionamiento y archivos del coach

Documento basado en el código del repositorio. Describe las rutas implementadas; la configuración efectiva de un worker en ejecución puede ser distinta y debe comprobarse en ese proceso. Las rutas de archivos de este documento son relativas a la raíz del proyecto.

## Respuesta: ¿Qwen o Python?

Depende del motor configurado en el worker local:

| Configuración | Interpretación y respuesta |
| --- | --- |
| `COACH_ANALYSIS_V3_ENABLED=1`, `true` o `on` | V3 determinista: Python identifica la intención, analiza hechos, aplica reglas y compone la respuesta mediante textos y plantillas. Esta ruta no llama a Ollama ni a Qwen. |
| Variable ausente o con otro valor | Ruta anterior: Python prepara los datos y Ollama ejecuta el modelo indicado por `OLLAMA_MODEL`; el modelo devuelve decisiones estructuradas, que Python valida y convierte en texto. Si falla, existe una respuesta básica determinista de reserva. |

Por defecto el modelo configurado se llama `garmin-coach:9b`, pero ese nombre es una etiqueta de Ollama: **el código no demuestra qué modelo base contiene**. Podría estar construido sobre Qwen u otro modelo. Para comprobarlo en el Mac que ejecuta Ollama, consultar `ollama show garmin-coach:9b --modelfile` y sustituir el nombre si `OLLAMA_MODEL` es otro. Los resultados históricos de `docs/coach-validation.md` mencionan una prueba con Qwen 3.5 2B, pero esa prueba no demuestra que sea el modelo actualmente utilizado.

La palabra «interpolación» puede referirse a insertar valores en texto o a estimar valores entre puntos numéricos. Aquí lo relevante es **cálculo determinista, reglas y plantillas en Python**, no una interpolación numérica general como motor de interpretación. Incluso en la ruta Ollama, Python calcula y valida parte de los hechos y redacta el texto final. La configuración por defecto del código no prueba qué variable está activa ahora en el Mac. Existe evidencia histórica de activación de V3 en `docs/restructuring/fase4_evaluacion/entregable3.md`, que tampoco garantiza el estado actual. `/estado` puede mostrar el origen de respuesta; hay que verificar además el entorno efectivo del proceso local.

## Recorrido de una consulta

1. El usuario escribe en Telegram o en la web. El backend recibe la petición y crea un trabajo en cola con su canal, texto y contexto. Algunos comandos deportivos se atienden directamente en el bot y no pasan por el worker conversacional.
2. El worker del Mac reclama el trabajo, comprueba los requisitos de motor y obtiene el contexto disponible: sincronización, perfil, actividad, recuperación, planes y datos auxiliares. Para una nota de voz, descarga y transcribe el audio con `faster-whisper`.
3. `ai_worker.call_coach` selecciona V3 o la ruta Ollama según la variable leída al arrancar. Se usa la fecha de creación del trabajo como referencia temporal; el contexto semanal puede necesitar una consulta adicional al backend.
4. El motor genera una respuesta estructurada con su origen y evidencias. La ruta Ollama valida su JSON y puede intentar una corrección; V3 selecciona hallazgos producidos por código.
5. El worker completa el trabajo y entrega el resultado por el canal correspondiente. En Telegram puede sintetizar audio con Piper; si falla, utiliza texto. Una respuesta tardía incorpora una advertencia temporal.

Un trabajo que exige V3 falla si el worker no puede cumplir ese requisito: no cambia silenciosamente a Ollama. Una propuesta de modificación del plan no equivale a aplicar cambios; existe un flujo separado de propuesta y aprobación.

## Ruta determinista V3

1. `coach_generation_context.py` construye una instantánea del contexto y referencias de evidencia; `coach_intent.py` resuelve intención, fechas y ámbito mediante patrones y reglas.
2. `coach_analysis.py` obtiene hechos y comparaciones, y relaciona actividades con sesiones del plan. `coach_findings.py` construye un catálogo de hallazgos y selecciona los relevantes según reglas y el selector V2.
3. `coach_deterministic.py` valida la selección y monta texto, decisiones y referencias de evidencia. Para la valoración semanal delega en `coach_weekly_assessment.py`.
4. Si el contexto no se puede resolver, puede responder solicitando información adicional. No se pasa al respaldo prescriptivo de la ruta antigua. Algunos errores, incluido el contexto semanal inválido, pueden hacer fallar el trabajo.

El reconocimiento de lenguaje natural es limitado por los patrones implementados; no implica comprensión abierta por un LLM. La salida puede solicitar aclaraciones o ser informativa cuando faltan datos o hay ambigüedad.

## Ruta Ollama

`coach_generation_pipeline.py` prepara un contexto y un esquema JSON, y llama a `ollama_generate` en `ai_worker.py`, que envía la petición a `/api/chat` de Ollama. El prompt solicita decisiones y referencias estructuradas, no la redacción final. `coach_generation_contracts.py` comprueba la estructura; `coach_generation_resolver.py` contrasta decisiones, fechas, permisos y evidencias con la instantánea; `coach_generation_renderer.py` construye el texto español. El pipeline permite hasta dos intentos cuando un error validable admite reparación. La variable `COACH_INTENT_ENFORCEMENT` activa restricciones adicionales de intención en esta ruta.

Si la generación falla con errores contemplados por el worker, este devuelve una lectura básica calculada (`deterministic_fallback`). El contrato del resultado y el origen permiten distinguirla de una respuesta generada. No debe interpretarse como una respuesta de Ollama.

## Archivos directamente implicados

### Motor y contratos locales

| Archivo | Función |
| --- | --- |
| `apps/sync-local/garmin_sync/ai_worker.py` | Orquesta la cola, contexto, selección de motor, Ollama, respaldo, voz y entrega. |
| `apps/sync-local/garmin_sync/ai_contracts.py` | Contratos compartidos de decisiones, evidencias y respuesta estructurada. |
| `apps/sync-local/garmin_sync/coach_engine_contract.py` | Comprueba los requisitos del motor solicitados por el trabajo. |
| `apps/sync-local/garmin_sync/coach_job_time.py` | Determina la fecha de creación usada como referencia del trabajo. |
| `apps/sync-local/garmin_sync/coach_intent.py` | Detecta intención, fechas, deporte, métricas y aclaraciones. |
| `apps/sync-local/garmin_sync/coach_generation_context.py` | Prepara la instantánea, evidencias, contexto semanal y esquema. |
| `apps/sync-local/garmin_sync/coach_analysis.py` | Construye hechos y comparaciones de actividad y plan. |
| `apps/sync-local/garmin_sync/coach_findings.py` | Crea, selecciona, valida y redacta hallazgos deterministas. |
| `apps/sync-local/garmin_sync/coach_deterministic.py` | Servicio V3: combina contexto, hallazgos y respuesta segura. |
| `apps/sync-local/garmin_sync/coach_weekly_assessment.py` | Evalúa y redacta la valoración semanal. |
| `apps/sync-local/garmin_sync/coach_plan_links.py` | Relaciona sesiones planificadas con actividades y sus resultados. |
| `apps/sync-local/garmin_sync/coach_selector_v2.json` | Reglas de selección utilizadas por el catálogo determinista actual. |
| `apps/sync-local/garmin_sync/coach_selector_v1.json` | Versión anterior del selector, conservada en el repositorio. |
| `apps/sync-local/garmin_sync/coach_generation_pipeline.py` | Orquesta la generación Ollama, validación y reparación. |
| `apps/sync-local/garmin_sync/coach_generation_contracts.py` | Esquemas y normalización de la salida generada. |
| `apps/sync-local/garmin_sync/coach_generation_resolver.py` | Comprueba autoridad, ámbito, objetivos y evidencias de la salida. |
| `apps/sync-local/garmin_sync/coach_generation_renderer.py` | Convierte decisiones validadas en respuesta canónica. |
| `apps/sync-local/garmin_sync/coach_validation.py` | Códigos, fases y errores de validación. |

### Entrada, persistencia y presentación

| Archivo | Función |
| --- | --- |
| `apps/bot/app/main.py` | API y entrada de Telegram; recepción y finalización de trabajos. |
| `apps/bot/app/coach.py` | Comandos y cálculos deportivos del bot, incluidos resúmenes y planes locales. |
| `apps/bot/app/coach_alias_adapter.py` | Adaptación de alias de comandos al flujo del coach, bajo configuración. |
| `apps/bot/app/store.py` | Persistencia y acceso a trabajos y datos del bot. |
| `apps/bot/app/ai_contracts.py` | Contratos de la API del bot para respuestas y decisiones. |
| `apps/bot/app/web_chat.py` | Cola y consultas de trabajos del chat web. |
| `apps/bot/app/experience.py`, `delay_notices.py`, `queue_status.py` | Presentación del estado, respuestas factuales y avisos de demora. |
| `apps/bot/app/training_plan_job_context.py` | Contexto de planes asociado a trabajos. |
| `apps/bot/app/pending_changes.py` | Propuestas pendientes y flujo de cambios del plan. |
| `apps/web/src/WebChat.vue`, `apps/web/src/App.vue` | Interfaz web del chat y su integración en la aplicación. |
| `apps/bot/migrations/20261209_create_web_chat.sql`, `20261211_create_training_plan_activity_links.sql`, `20261213_create_training_plan_job_contexts.sql` | Esquema de chat y relaciones/contextos de planes en `apps/bot/migrations/`. |

### Datos y ejecución

| Archivo | Función |
| --- | --- |
| `apps/sync-local/garmin_sync/sync.py` | Recoge y prepara datos sincronizados de Garmin y otras fuentes. |
| `apps/sync-local/garmin_sync/running_analytics.py` | Calcula métricas de carga de carrera. |
| `apps/sync-local/garmin_sync/activity_merge.py` | Combina y reconcilia actividades de proveedores. |
| `apps/sync-local/garmin_sync/zepp_provider.py`, `zepp_activity_provider.py`, `strava_activity_provider.py` | Acceso a datos complementarios de bienestar y actividad. |
| `apps/sync-local/garmin_sync/wellness_models.py`, `wellness_resolver.py`, `provider_state.py` | Modelos, resolución de datos de bienestar y estado de fuentes. |
| `apps/sync-local/garmin_sync/wattwise_context.py`, `wattwise_bridge.py` | Integración y contexto de métricas de ciclismo Wattwise. |
| `apps/sync-local/garmin_sync/lab_tests.py` | Procesamiento de pruebas de laboratorio enviadas al worker. |
| `scripts/run_ai_worker.sh` | Arranque del worker local. |
| `scripts/run_sync.sh`, `scripts/run_requested_sync.sh` | Ejecución de sincronizaciones que alimentan los datos. |

Esta relación incluye los archivos directamente vinculados al flujo y sus fuentes principales; las dependencias generales de la aplicación, configuración de infraestructura y bibliotecas de terceros no se enumeran exhaustivamente.

## Configuración y comprobaciones

- `COACH_ANALYSIS_V3_ENABLED`: selecciona V3; se lee al cargar `ai_worker.py`. Cambiarla exige reiniciar el proceso que ejecuta el worker.
- `COACH_INTENT_ENFORCEMENT`: restricciones adicionales de intención de la ruta Ollama.
- `OLLAMA_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX`, `OLLAMA_NUM_PREDICT`, `OLLAMA_PLAN_NUM_PREDICT`, `OLLAMA_TIMEOUT_SECONDS`: endpoint, modelo y límites de Ollama. El valor predeterminado del modelo es `garmin-coach:9b`.
- `COACH_ALIAS_ROUTING_ENABLED`: controla el enrutamiento opcional de alias; es independiente de V3.
- `GARMIN_COACH_ANSWER_MAX_CHARS`: límite de longitud de respuesta.

No basta con leer un `.env` aislado: hay que comprobar qué entorno recibió realmente el proceso local, ya que las variables pueden proceder del lanzador o del servicio. Evita publicar el contenido completo del entorno, que puede contener credenciales.

## Pruebas y documentación existente

Las pruebas principales están en `apps/sync-local/tests/test_coach_*.py`, `test_ai_response_flow.py`, `test_ai_contracts.py`, `test_change_proposal_flow.py` y `test_running_analytics.py`; los flujos del bot se prueban en `apps/bot/tests/test_coach_routing.py`, `test_coach_alias_e14.py`, `test_daily_week_coach.py`, `test_running_coach.py`, `test_wattwise_coach.py` y `test_web_chat.py`. La web incluye `apps/web/src/WebChat.test.js`. Las entradas compartidas de pruebas están en `tests/fixtures/coach_*.json`. Los scripts `manual_coach_generation_smoke.py` y `manual_daily_analysis_smoke.py` son comprobaciones manuales, no garantía del estado de producción.

Para más contexto consultar `README.md`, `docs/coach-daily-analysis.md`, `docs/coach-validation.md` y los diseños bajo `docs/superpowers/specs/`. Los documentos históricos pueden describir versiones o decisiones anteriores; el código y la configuración efectiva prevalecen para conocer el comportamiento actual.
