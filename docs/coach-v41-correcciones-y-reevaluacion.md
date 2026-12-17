# Coach V4.1: correcciones y reevaluación (16/12/2026)

Alcance: correcciones autorizadas dentro de Coach V4.1 tras la primera evaluación local (`a25a666`, registros intactos en `data/coach-v41-eval-20261216-195759`). Sin push, despliegue ni activación de flags operativos. Stage 2b no se ha modificado. U01–U20 no se han evaluado y no se les atribuye ningún resultado.

## Causas raíz

| Caso | Herramienta y argumentos del modelo | Esperado por Python | Rechazo y punto del flujo | Causa |
| --- | --- | --- | --- | --- |
| P04 | `lap_detail`, `lap_index=2`, `requested_metrics=[]` | `["distance"]` | `METRIC_ARGUMENT_MISMATCH` en `_validate_call` | Contrato incoherente: el prompt decía «[] salvo métricas concretas» y no explicaba que, en una vuelta, «distancia» también es una métrica nombrada. |
| P05 | `lap_detail`, `lap_index=1`, `["avg_hr"]` | `[]` | `METRIC_ARGUMENT_MISMATCH` | El esquema no tenía métrica de velocidad ni de ritmo y el modelo eligió la más cercana. |
| A03 | `activity_detail`, `["duration"]` | `[]` | `METRIC_ARGUMENT_MISMATCH` | Ningún ejemplo cubría las peticiones genéricas («detalle») y un ejemplo de duración sesgaba al modelo. |
| A04 | `fastest_lap`, `lap_index=2` | `null` | `UNEXPECTED_LAP_INDEX` | No existía ningún campo para designar la actividad, así que «la segunda carrera» acabó en `lap_index` y la hora 18:00 no tenía dónde ir. |
| P06 | `fastest_lap` válido | — | `assert selected is not None` dentro de `_format_tool_result`, convertido en `V4_UNEXPECTED_ERROR` | Sin actividades del propietario solo existía mensaje de ausencia para `search_activities`. |
| P07 | `lap_detail`, `["avg_power"]` válido | — | Ninguno: respuesta incompleta | `_lap_summary` omitía en silencio las métricas ausentes. |
| A01 | V4 no invocado (`NO_V4_CAPABILITY_FOR_QUERY`) | `search_activities` | Filtro `is_v4_eligible` | La expresión regular `actividad\b` no reconoce el plural «actividades». |

**Causa común de P04, P05, A03 y A04:** Python valida estrictamente cada argumento del modelo contra lo que deriva de la pregunta, pero el contrato que recibía el modelo estaba incompleto (sin velocidad, ritmo ni hora de inicio) o era ambiguo (semántica de métricas en vueltas y peticiones genéricas). La corrección se hizo en el esquema y el prompt, alineados con la derivación de Python. No se ha relajado ningún validador.

**Hallazgo adicional bloqueante:** `ai_worker.py` importaba `app.delay_notices`, que arrastra `psycopg`. El venv real del worker en el Mac no lo tiene, así que el worker de esta rama no habría arrancado ni con los flags apagados. La primera evaluación no lo detectó porque se ejecutó en Docker.

## Correcciones (commits `3caa751`…`30fcce2`)

- `delay_notice_threshold.py`: parser sin dependencias; `delay_notices` lo reexporta sin cambiar el bot.
- Nuevas métricas `speed` y `pace`, nuevo argumento `activity_start_time` y prompt con reglas por campo. Los ejemplos usan fechas y formulaciones distintas de las de los casos evaluados.
- Selección determinista de actividad por hora exacta o por franja del día. La franja se retira de la expresión de fecha, porque «de la mañana» añadía el día siguiente.
- Respuesta explícita cuando no hay actividad del propietario autorizado, para cualquier herramienta y sin llamar a Garmin.
- Cada métrica pedida se nombra con su valor o su ausencia. Se distinguen el campo no enviado o nulo («no proporciona este dato»), el cero (valor registrado) y el valor no válido. Un error de recuperación sigue siendo un fallback técnico.
- `fastest_lap` y `slowest_lap` exigen una clasificación por velocidad en la pregunta. Clasificar vueltas por pulso responde como capacidad no disponible.
- Detección de la duración con una sola fuente; el prompt vincula `include_all_durations` con la duración pedida.
- Filtro de elegibilidad ampliado al plural y a peticiones de búsqueda («busca mis carreras»). Las preguntas generales siguen en V3, comprobado en K09 y L09.
- `evaluation_trace` registra la salida del modelo y los argumentos interpretados, derivados y validados, junto con el resultado de la validación. Se filtra de los registros operativos.

## Pruebas de regresión

`tests/test_coach_v41_regressions.py` contiene 24 pruebas (algunas con subcasos) que reproducen las salidas reales del modelo y los fallos detectados. Suite del worker: 532/532 con el intérprete real del Mac. Bot sin PostgreSQL: 404 pruebas, 153 omitidas por entorno y 1 fallo previo ajeno a estos cambios (`test_spa_fallback_and_cache_headers`, que necesita el build web; falla igual sin las modificaciones).

## Resultados

Modelo `garmin-coach:9b`, digest `17a5b58e…686de623`, Q4_K_M, `num_ctx` 8192, temperatura 0. Ejecución en el Mac con el venv del worker, proveedor sintético y cero llamadas reales a Garmin. Registros completos en `data/coach-v41-eval-*`.

| Conjunto | Uso | Antes (`a25a666`) | Final (`ec63425`) |
| --- | --- | --- | --- |
| P01–P10, A01–A05 | Regresión | 8/15 correctos; argumentos 10/15 | 15/15; 15/15 |
| I01–I12 | Independiente 1, después regresión | 10/12 en su primera ejecución | 12/12 |
| J01–J10 | Independiente 2, después regresión | 8/10 en su primera ejecución | 10/10 |
| K01–K10 | Independiente 3, después regresión | 9/10; argumentos 8/9 | 10/10 |
| **L01–L11** | **Independiente final, sin ajustes** | — | **9/11 (82 %); argumentos 8/10 (80 %)** |
| Desarrollo (30) | Regresión del conjunto previo | 30/30; herramienta 23/23 | 30/30; herramienta 22/23 |

Cada conjunto I, J y K se usó para dirigir correcciones después de ejecutarlo, por lo que sus resultados finales son de regresión. Solo L mide generalización sin ajustes.

Fallos en L, sin errores críticos ni datos inventados:

- **L04** «última vuelta»: el ordinal relativo no está soportado y se pide el número de vuelta. Es una aclaración segura, pero no responde.
- **L10** «la carrera… de las 7:00»: el modelo omitió `activity_start_time`, se rechazó y se recuperó V3, que no responde a la pregunta.
- **L11** «más potencia»: el modelo eligió `fastest_lap`. La nueva comprobación de clasificación lo rechazó y no hubo sustitución, pero la herramienta elegida fue incorrecta.
- **dev-29**: elige `search_activities` en lugar de `activity_detail`. El resultado es correcto, pero la herramienta no es la esperada.

**Errores críticos: 0. Datos inventados: 0.** El fallback por fallo inyectado (`MODEL_TIMEOUT` y una excepción inesperada) devolvió en ambos casos la respuesta V3 idéntica. Ningún caso intentó leer actividades de otro propietario.

**Latencia local**, con la máquina compartida (carga media entre 10 y 60 durante las ejecuciones), sin cola y sin medir la entrega:

- Regresión: p50 9,5 s, p95 25,1 s y máximo 27,8 s.
- L: p50 16,7 s y máximo 28,4 s.
- Desarrollo: media 14,6 s y máximo 18,1 s.

Todo queda por debajo del presupuesto de 150 s, pero no son tiempos de producción.

## Recomendación

**No desplegar todavía.** Las regresiones y la seguridad cumplen los umbrales, pero en el conjunto independiente final la precisión es del 82 % (umbral: 90 %) y herramientas y argumentos del 80 % (umbral: 95 %). Los fallos restantes son de comprensión de formulaciones nuevas (ordinales relativos, hora escrita de otra forma, clasificaciones por otra métrica). El diseño falla de forma segura, sin inventar ni cruzar propietarios, pero responde menos de lo exigido. Siguen pendientes además, del documento anterior, la verificación de identidades Garmin reales y `COACH_V4_GARMIN_ENABLED=0`.

Siguiente iteración propuesta:

1. Soportar «última» y «penúltima» vuelta de forma determinista.
2. Derivar en Python la hora de inicio también cuando el modelo la omite. Ahora se rechaza por discrepancia; habría que decidir si la hora explícita se toma solo de la pregunta, que es la fuente de autoridad.
3. Responder como no disponible a las clasificaciones por potencia formuladas como «más potencia».
4. Evaluar con un conjunto independiente nuevo, mayor (30 casos o más) y redactado por otra persona.

## Segunda iteración (16/12/2026, commit `db0b219`)

Sustituye a la recomendación anterior. Correcciones:

- «Última» y «penúltima» vuelta: Python calcula el número, solo si la lista de vueltas está completa.
- Hora de inicio omitida por el modelo: se toma de la pregunta. **Es una relajación deliberada** de la validación anterior; una hora distinta o no escrita en la pregunta se sigue rechazando.
- Horas seguidas de punto o dos puntos: antes no se reconocían.
- Clasificar vueltas por potencia o pulso responde como no disponible. La potencia máxima de una sola vuelta o actividad ya no se confunde con una clasificación.

Suite del worker: 538/538.

| Conjunto | Resultado |
| --- | --- |
| **M01–M36, nuevo** | **36/36** |
| P/A, I, J, K, L (regresión) | 15/15, 12/12, 10/10, 10/10, 11/11 |
| Desarrollo (30) | 30/30; herramienta 22/23; argumentos 58/58 |

Cero errores críticos, cero datos inventados y fallback inyectado idéntico a V3. Latencia local: M p50 9,6 s y máximo 35,1 s; regresiones p50 15–16 s y máximo 24 s. Registros en `data/coach-v41-eval-20261216-230138-release2`.

**Validez del conjunto M.** Se fijó en commit (`63778ec`) antes de modificar el código, pero lo redactó el mismo autor de las correcciones y contiene las funciones que iba a implementar. M08 y M11 no son prueba limpia: al redactarlos se detectó el fallo de la puntuación tras la hora. El 36/36 es una estimación optimista, no una medida de generalización sobre preguntas reales.

**Límites que siguen:** «anteayer» no se resuelve; dev-29 elige búsqueda en vez de detalle; V4.1 solo cubre actividades y vueltas (Bienestar, planes y preguntas generales siguen en V3); identidades Garmin reales sin verificar; latencia de producción sin medir.

## Recomendación actualizada

Los umbrales se cumplen en las pruebas locales con datos sintéticos. Antes de desplegar, validar con preguntas redactadas por el usuario, fijando los resultados esperados antes de ejecutarlas. No se ha desplegado ni activado nada.
