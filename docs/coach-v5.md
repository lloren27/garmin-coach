# Coach V5 (Ollama local con paquete de análisis; apagado por defecto)

## Por qué

V3 y V4.1 entienden la pregunta con reglas fijas y responden con plantillas, así que no llegan a conclusiones
(ver el diagnóstico del 17/12/2026). V5 separa los dos trabajos:

1. **Python calcula** todas las cifras (`garmin_sync/coach_analytics.py`).
2. **El modelo local redacta** la valoración en campos separados (respuesta directa, interpretación, puntuación si se
   pide, conclusión y recomendación) a partir de esas cifras (`garmin_sync/coach_v5.py`).
3. **Se comprueba** que cada cifra de la respuesta está en el paquete, que no describe parciales que no existen y que
   no presenta sus propias sesiones como «compañeros». Si no, se reintenta una vez con la lista
   de cifras inventadas; si vuelve a fallar, el worker usa la ruta existente (V3, y V4.1 si está activo).

Solo usa Ollama local (`OLLAMA_MODEL`); no hay coste por consulta. La interfaz del modelo es una función
inyectada, así que cambiar de proveedor en el futuro no toca el análisis.

## Paquete de análisis

| Bloque | Contenido |
| --- | --- |
| `question_scope` | Fechas (con `resolve_dates`, relativo a la hora de encolado) y deporte detectado |
| `activities` | Hechos por actividad: distancia, duración, pulso, potencia media/máxima/normalizada, ritmo o velocidad, carga, TE, vatios o metros por latido, factor de intensidad (NP/FTP de Garmin) |
| `comparison_with_similar_sessions` | Mediana de hasta 6 sesiones previas del mismo deporte y duración ±35 %, con diferencia en % |
| `best_power` | Mejor potencia media de 1, 5, 20 y 60 min desde el detalle de Garmin (solo con `COACH_V5_GARMIN_DETAILS_ENABLED=1`) |
| `recovery` | Pulso en reposo, sueño, puntuación de sueño, estrés y VFC frente a su mediana y rango p25–p75 de 28 días; mínimo 7 días previos |
| `load` | Carga 7 días frente a media semanal de 28 días por deporte, ratio agudo/crónico y ATL/CTL/TSB de Zepp |
| `plan_sessions` | Sesiones del plan en esas fechas (solo lectura) |
| `data_notes` | Lo que falta y por qué, para que la respuesta lo diga |

Valores inválidos (por ejemplo, una puntuación de sueño de Garmin de 0 o 2) se descartan.

## Enrutado

- `COACH_V5_ENABLED=1`: V5 responde primero. Se omite si el trabajo exige un motor (`required_engine`), si es un
  flujo de propuesta de cambio, si la pregunta pide cambiar el plan o, con V4 activo, si pregunta por parciales o vueltas.
- Cualquier fallo de V5 (modelo, JSON, cifras sin respaldo, presupuesto) cae a la ruta existente y se registra un
  evento `coach_v5` en el log del worker.
- `output_source` es `v5`. **El backend debe desplegarse antes de activar el flag**, porque hasta entonces rechaza ese origen.

## Presupuesto

`COACH_V5_BUDGET_SECONDS` (100 s por defecto) menos lo que el trabajo lleve en cola. Una llamada al modelo y, si hace
falta, un reintento. El prompt ronda 3.000–4.500 caracteres.

## Evaluación con preguntas reales

`tests/fixtures/coach_v5_real_questions.json` recoge las 8 preguntas reales de las capturas de diciembre de 2026.
En el Mac, con el `.env` del worker:

```bash
cd apps/sync-local
python -m tests.run_coach_v5_eval --packets-only   # paquetes, sin modelo
python -m tests.run_coach_v5_eval                  # respuestas con Ollama
```

Solo lee `/status` y `/history`; no completa trabajos ni modifica nada. Los resultados quedan en
`tests/results/` (ignorado por git).

## Límites conocidos

- La línea base necesita al menos 7 días de bienestar. El backend añade al contexto del trabajo `wellness_days`
  (60 días de la tabla `wellness_daily`, solo la vista efectiva); el script de evaluación los lee de
  `GET /wellness/history`. Esa tabla solo tiene datos desde que se activó su guardado.
- V5 no lee vueltas; las preguntas de parciales siguen en V4.1.
- La VFC solo entra si el proveedor la incluye en la vista de bienestar resuelta.

## Primera evaluación real (17/12/2026, `garmin-coach:9b`)

8/8 respondidas en 10–21 s, pero en una sola frase, con dos errores (pulso máximo leído como potencia y un parcial
inventado a partir del ritmo medio), «compañeros» por sesiones propias y 0 días de línea base (el historial leía mal
las instantáneas y solo cubría 24 h). Corregido después: salida por campos, notas y validación de parciales y potencia
máxima, nombres `own_*`, lectura de `payload.wellness` y `wellness_days` persistidos. La mejor potencia de 20 min
(199 W el 9/12) salió bien con la lectura de detalle de Garmin.

## Segunda evaluación real (17/12/2026) y cambios

Las respuestas ya tenían estructura completa, pero 4/8 cayeron al respaldo (cifras como «14» o «20» sin respaldo y
parciales descritos) y hubo conclusiones que contradecían las cifras. Cambios:

- Preguntas de una sola métrica (potencia máxima, media o normalizada, pulso, distancia, duración, desnivel, potencia
  sostenida N min, parciales) se responden con plantilla desde el paquete, sin modelo.
- Tras el reintento, se eliminan solo las frases con cifras sin respaldo si la respuesta, la conclusión y la
  recomendación sobreviven; si no, se usa la plantilla factual cuando existe.
- `comparison_with_similar_sessions.verdict` da etiquetas (`load_vs_own`, `intensity_vs_own`, `efficiency_vs_own`)
  con las que la conclusión debe concordar.

## Tercera evaluación real (17/12/2026) y cambios

7/8 contestadas: las plantillas resolvieron potencia máxima, 20 min (199 W) y parciales al instante; las respuestas del
modelo tardaron 32–59 s. Quedaban: un respaldo por «70» (redondeo de 70,6), notas 1–5 no pedidas, mezcla del coste
de la sesión con el acumulado semanal y semanas de recuperación incompletas. Cambios:

- Se aceptan redondeos a entero de cifras del paquete (≥ 10).
- La puntuación se elimina si la pregunta no la pide; si pide una semana, se exige el plan de 7 días.
- `session_intensity` (por factor de intensidad) y regla explícita: sesión frente a semana.
- La plantilla de parciales nombra la fuente (Strava no envía parciales) y no usa jerga interna.
- Si falta la potencia máxima puntual y hay detalle de Garmin, se ofrece el mejor minuto.

## Cuarta evaluación real (17/12/2026) y cambios

8/8 contestadas; 5 bien, 2 aceptables y el prompt largo de analista incoherente («coste muy alto» con una sesión
suave). Cambios: `assessment` calculado en Python (`session_cost`, `effort_score_1_5`, `week_load`,
`recommended_focus`) que el modelo solo redacta; el validador rechaza descripciones que lo contradigan y semanas
pedidas sin 7 días; en análisis de ciclismo se calcula `best_power`; si el modelo falla dos veces, se responde con una
valoración determinista construida con esas etiquetas.

## Rondas 6-9 (17-12-2026): tipos de pregunta e historial

- 28 preguntas: las 8 reales (`coach_v5_real_questions.json`) y 20 de Carlos (`coach_v5_extended_questions.json`).
  Ejecutar con `--history-limit 120`.
- `question_kind` decide el paquete: `activity` (una sesión), `history` (agregados de `history_summary`),
  `wellness` (`wellness_trend`, 7 frente a 28 días) y `planning` (historial, bienestar, carreras y plan).
- Se deciden en código: coste de la sesión, carga semanal (solo con los deportes que traen carga, y como cota
  inferior si faltan cargas), carreras (pasadas o próximas, semanas entre ellas, tiempo frente al objetivo),
  zonas de FTP, cansancio indicado en la pregunta y respuestas con plantilla para vueltas/mitades sin parciales,
  FTP y bienestar con menos de 14 días.
- El validador rechaza también afirmaciones sin cifra que contradicen las etiquetas (carga alta o baja,
  «rango habitual», «estable», tendencias de bienestar, CTL bajo descrito como sólido, semanas entre carreras).
- Las carreras citadas en una pregunta se guardan en `COACH_RACES_FILE` para las siguientes.
- Resultado en 02fba83: 17 correctas, 8 limitadas y 3 incorrectas de 28. Las 3 incorrectas (mitades del maratón,
  tiempo frente al objetivo y semanas entre carreras) se corrigieron en 16a07d1.
- Pendiente: `/wellness/history` en el backend (sin él solo hay unos 4 días de bienestar); carreras y objetivos
  en el perfil (paso 4); lectura de vueltas de Garmin dentro de V5.
