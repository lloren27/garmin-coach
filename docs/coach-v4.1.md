# Coach V4.1 (implementación aislada; aún no activar)

## Estado y alcance

- Código y pruebas viven en la rama/worktree `coach/v4.1`; no se ha desplegado ni modificado el runtime operativo.
- `COACH_V4_ENABLED` y `COACH_V4_GARMIN_ENABLED` son independientes y están desactivados por defecto.
- V4 interpreta solicitudes factuales de actividades y vueltas; no genera planes, recomendaciones deportivas nuevas ni memoria conversacional.
- No se añade caché persistente ni tablas. Las respuestas Garmin se reutilizan solo en memoria durante el mismo trabajo.
- V3 sigue siendo la ruta prioritaria. El predicado `can_v3_answer_completely()` exige intención, deporte, fecha, métrica y evidencia estructurada; reconocer solo una fecha/categoría no basta.

## Enrutamiento y combinaciones

| `COACH_ANALYSIS_V3_ENABLED` | `COACH_V4_ENABLED` | Comportamiento |
| --- | --- | --- |
| `0` | `0` | Se conserva el comportamiento anterior del worker. |
| `1` | `0` | V3 determinista; V4 no se invoca. |
| `1` | `1` | V3 primero; V4 solo para consultas elegibles que V3 no resuelve completamente; errores técnicos V4 entregan la respuesta original V3. |
| `0` | `1` | V4 no reemplaza la ruta anterior: se omite porque no existe una respuesta V3 original para fallback. |

- Cualquier trabajo con `required_engine` explícito conserva ese contrato y no se reemplaza por V4.
- `COACH_ALIAS_ROUTING_ENABLED` sigue siendo independiente: cuando crea un trabajo alias, conserva `required_engine="v3"` y `factual_scope`; ese requisito impide que V4 lo sustituya.
- El catálogo factual `build_catalog()` de V3 no se duplica ni se desactiva. Si V3 resuelve completamente la pregunta con evidencia, V4 no se invoca.
- `COACH_DELAY_NOTICE_SECONDS` conserva el comportamiento del notificador; V4 lo usa solo como límite de presupuesto cuando es válido y no lo modifica. `web_chat.FACTUAL_AFTER_SECONDS=150` continúa regulando exclusivamente la disponibilidad factual del chat web.
- Para detalles básicos basta con la identidad interna de la actividad. Para parciales Garmin se requiere exactamente una identidad `garmin` vinculada; la fuente primaria puede ser `strava` o `zepp`.
- Cero identidades Garmin produce una limitación específica; múltiples identidades o conflictos impiden la selección. No hay búsquedas aproximadas por fecha, distancia o duración.

## Endpoint interno de actividades

`GET /ai/jobs/{job_id}/activities` requiere `X-Sync-Secret`, toma el propietario del trabajo autorizado (nunca de un parámetro), acepta solo deporte carrera/ciclismo y un intervalo de hasta 31 días. El backend consulta en una transacción `REPEATABLE READ READ ONLY`, limita a 100 candidatos e incluye todas las filas `activity_source_records` junto con la marca de conflicto y una proyección mínima de métricas. El worker no se conecta a PostgreSQL y el modelo no recibe IDs Garmin.

El propietario se deriva con el mismo patrón de autorización de trabajos Telegram/web. Si falta `SYNC_SECRET`, el endpoint queda indisponible y falla cerrado. La única consulta puntual de Railway intentada en esta fase falló con `OperationalError` antes de devolver filas; no se reintentó. Se comprobó el alcance del propietario autorizado, pero no se verificó ninguna correspondencia; ausencias y conflictos quedan indeterminados. Hasta completar esa verificación, `COACH_V4_GARMIN_ENABLED` debe permanecer `0`.

## Normalización, integridad y semántica

- `lapDTOs` se procesa aunque `hasSplits=false`; `eventDTOs` se conserva como recuento separado y no se interpreta como intervalos.
- Se valida `lapCount`, índices sin duplicados/huecos, distancia acumulada, cada duración acumulada por separado, valores inválidos y unidades.
- Tolerancias iniciales explícitas: `1.0 m` para distancia y `1.0 s` para cada suma temporal. Son márgenes conservadores para redondeos/subsegundos del proveedor; los tests cubren valores dentro y fuera del margen.
- La evidencia de duración compara `distance / duration`, `distance / movingDuration` y `distance / elapsedDuration` contra `averageSpeed` de Garmin; tolerancia de velocidad `max(0.002 m/s, 0.05 %)`. Solo una coincidencia única establece la base de cálculo. La velocidad Garmin y la calculada por Python permanecen separadas.
- `duration`, `movingDuration` y `elapsedDuration` no se mezclan. Si se pide duración de una vuelta, se pueden presentar las tres por separado.
- Una bandera de parcial explícita permite clasificar `complete`/`incomplete`; un patrón de última distancia corta solo marca `candidate_incomplete` y deja el estado `indeterminate`. Se excluyen `incomplete` e `indeterminate` de clasificaciones de vueltas completas.
- Las clasificaciones requieren integridad verificada, al menos dos vueltas confirmadas completas y la misma base temporal. Con discrepancias solo se permite una consulta individual validable por índice/distancia.
- Carrera se compara por ritmo normalizado y ciclismo por velocidad; la potencia media/máxima/normalizada son campos distintos y no sirven como sustituto de velocidad.
- `fastestSplit_*` se presenta solo como mejor marca por distancia informada por Garmin, con metodología no verificada y sin posición. Se contrasta contra vueltas completas equivalentes si la base temporal coincide; contradicciones se exponen. No se infiere un tramo continuo más rápido desde vueltas registradas.

## Presupuesto y fallback

El worker usa `COACH_DELAY_NOTICE_SECONDS` (validado por el mismo parser del aviso de demora) y calcula con la antigüedad real desde `created_at`. Si ese umbral falta o es inválido, el presupuesto V4 cae de forma conservadora a 150 s:

```text
restante = max(0, umbral efectivo - antigüedad real)
presupuesto V4 = max(0, restante - 15 s de entrega)
inferencia = max(0, min(45 s, presupuesto V4 - 30 s de recuperación/validación/fallback))
```

Con umbral de 150 s y cola de 60 s quedan 75 s para V4 y hasta 45 s para inferencia; con edad de 105 s no queda margen de inferencia y se omite. Se permiten como máximo dos llamadas al modelo (interpretación y, solo si hay varias actividades, selección entre candidatas autorizadas). La consulta de actividades limita su timeout a 8 s; las dos llamadas Garmin comparten un deadline, cada petición tiene timeout acotado y el cliente usa `retry_attempts=0`.

La lectura local de `.env` no encontró `COACH_DELAY_NOTICE_SECONDS` y `launchctl getenv` devolvió una salida vacía; por tanto, el sweeper de avisos queda desactivado localmente y el worker de desarrollo usaría el fallback de 150 s. `web_chat.FACTUAL_AFTER_SECONDS=150` es otro umbral, para disponibilidad factual en el chat web; no se usa como sustituto del aviso de demora. El valor específico del runtime operativo no se verificó porque esta tarea no autoriza consultar Railway para configuración.

Fallos de modelo, JSON, validación, endpoint o Garmin generan un código técnico estructurado y recuperan el objeto original de V3; no se ejecutan herramientas inválidas ni se reintenta Garmin ante límites. La ausencia legítima de actividad/identidad o una solicitud ambigua produce una aclaración/limitación específica, no se etiqueta como fallo técnico.

## Observabilidad y privacidad

Se emite una línea JSON `coach_v4_execution` con ID técnico del trabajo, modelo/engine, ruta, decisión, herramientas, validación, llamadas, uso de caché por trabajo, tiempos, presupuesto y código de fallback. No registra pregunta, prompt, propietario, IDs de actividad, argumentos, métricas privadas ni respuestas Garmin. El ID de actividad se conserva únicamente en memoria y no se incluye en el evento.

El evento en memoria contiene además `evaluation_trace` (salida del modelo, argumentos interpretados, argumentos derivados de la pregunta, argumentos validados y resultado de la validación). Solo lo consume el evaluador local, que sustituye el emisor; `_emit_coach_v4_event` lo filtra por lista blanca y nunca llega a los registros operativos, porque puede contener fragmentos de la pregunta.

## Contrato de argumentos (revisión 16/12/2026)

Cada argumento del modelo se compara con el valor que Python deriva de la pregunta; una discrepancia es un fallo técnico y recupera la respuesta V3. Las correcciones y su evidencia constan en [correcciones y reevaluación](coach-v41-correcciones-y-reevaluacion.md).

- `requested_metrics`: vocabulario `distance`, `duration`, `speed`, `pace`, `avg_hr`, `max_hr`, `avg_power`, `max_power`, `normalized_power`; solo las métricas nombradas, igual para actividades y vueltas. Una petición genérica («detalle», «datos») no nombra métricas.
- `lap_index`: solo con `lap_detail`; un ordinal de la actividad («la segunda carrera») no es un número de vuelta.
- `activity_start_time`: hora de inicio literal (`HH:MM`); filtra las actividades del día de forma determinista. Una franja («por la mañana/tarde/noche») se extrae solo en Python (05–14, 14–21 y 21–05 h) y no forma parte de la fecha.
- `include_all_durations`: con `lap_detail`, verdadero exactamente cuando se pide la duración.
- `fastest_lap`/`slowest_lap` exigen una clasificación por velocidad en la pregunta; las clasificaciones por pulso responden como capacidad no disponible.
- Si ninguna actividad del propietario autorizado corresponde, la respuesta lo indica expresamente sin consultar vueltas. Una métrica pedida y ausente se nombra; cero es un valor registrado y un valor no válido se declara como tal.

## Ollama y activación

- Modelo inicial: `garmin-coach:9b` (Qwen 3.5 9.2B Q4_K_M). `COACH_V4_NUM_CTX` acepta `4096` o `8192`; valor inicial `8192`.
- `COACH_V4_ENABLED=1` solo debe probarse con V3 habilitado; para leer vueltas Garmin hace falta además `COACH_V4_GARMIN_ENABLED=1`, un `SYNC_SECRET` válido y correspondencia interna verificada.
- Reversión inmediata: establecer `COACH_V4_ENABLED=0`; conservar V3 y no cambiar datos persistentes. Para pausar solo Garmin, establecer también `COACH_V4_GARMIN_ENABLED=0`.
- No se descargó, borró ni reconstruyó ningún modelo. La etiqueta `qwen3.5:4b-16k` no aparece en la lista operativa; `qwen3.5:4b` sí. No hay evidencia suficiente para atribuir la desaparición a blobs concretos.
- La instancia experimental usó un directorio `OLLAMA_MODELS` temporal independiente, mostró cero blobs/modelos, no alteró la lista operativa y se detuvo; el directorio temporal creado para esa prueba se retiró.

## Evaluación

- `coach_v4_dev_v1.jsonl`: 30 preguntas sintéticas de desarrollo.
- `coach_v4_reserve_proposal_v1.jsonl`: 30 preguntas sintéticas propuestas; no congeladas y no ejecutadas.
- Procedencia disponible: Telegram `0`, chat web `0`, sintéticas `30/30` en desarrollo y `30/30` en la propuesta reservada. No se ha encontrado un archivo local de histórico de preguntas; no se consultó un histórico autorizado de Railway ni Telegram. No se inventan consultas reales.
- El banco de 42 preguntas del prototipo anterior tampoco está disponible en esta rama/historial. Por ello, la exclusión de duplicados/paráfrasis no está verificada y la reserva no puede congelarse ni usarse para evaluación final hasta que se contraste y el usuario revise preguntas y resultados esperados.
- `run_coach_v4_dev_eval.py` usa Qwen real contra proveedor simulado; informa recuentos/denominadores y cero llamadas reales Garmin. No acepta el conjunto reservado.
- Resultados desarrollo (`coach_v4_dev_results_v1.json`): en `4096`, herramienta `23/23 (100 %)`, argumentos `58/58 (100 %)`, resultados completos `30/30 (100 %)`, exactitud numérica `13/13 (100 %)`, aclaraciones `7/7`; en `8192`, mismos recuentos. Cada pasada realizó `28` llamadas Qwen, `23` búsquedas de actividad y `15` recuperaciones simuladas de parciales; llamadas Garmin reales `0`.
- Tiempos sintéticos medidos: `4096` inferencia media/máxima `8.675/17.220 s`, total worker `8.679/17.222 s`; `8192` `8.848/14.991 s`, total `8.853/15.011 s`. La cola se fijó en `0 s`, la entrega final no se midió y el primer caso se separa pero no se garantizó caché fría.
- Verificación final: `350` tests de `test_coach_*.py`, `5` tests del endpoint/repositorio y `38` tests del flujo del worker pasaron (`393` en esos grupos). Los resultados de desarrollo no sustituyen los umbrales reservados ni autorizan activar V4.
- Las suites unitarias simulan fallos de Ollama/Garmin. La evaluación E2E no llamó Garmin real; la única llamada real de esta fase fue el listado mínimo necesario para intentar resolver una identidad. No se consultaron detalles ni parciales reales después del error de PostgreSQL.

## Prueba real Garmin y pendientes de activación

La lectura real previa de carrera y ciclismo recuperó `lapDTOs` y permitió cálculos Python, pero sus IDs se redactaron antes de comprobar `activity_sources`. En esta fase se hizo una nueva llamada de listado para una carrera y un intento de consulta de identidad de solo lectura; el segundo falló con `OperationalError`, así que hay `0` correspondencias verificadas y no se pueden calcular los conteos de ausencias/conflictos. La llamada de esta fase no recuperó parciales y no se considera validación de la integración.

La implementación puede consolidarse localmente y Stage 2b puede continuar; V4 permanece apagado hasta disponer de verificación de identidad, revisión de reserva y resultados de pruebas/evaluación suficientes.