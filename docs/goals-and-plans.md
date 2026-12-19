# Objetivos, buscador de eventos y planes (paso 4)

## Qué hay
- **Catálogo de eventos (`sport_events`)**: compartido entre usuarios.
  - La búsqueda no distingue acentos y filtra por deporte, fechas y país.
  - Antes de crear un evento se avisa de posibles duplicados (`force=true` para crearlo igualmente).
  - Los eventos pueden ser privados.
- **Objetivos (`athlete_goals`)**: evento, prioridad A/B/C, recorrido, meta (terminar, tiempo, puesto, potencia u otra) y estado.
- **intervals.icu** (lo hace la sync del Mac, porque la clave no sale del Mac):
  - **Export:** solo los objetivos confirmados (`export_to_intervals: true`) se escriben como RACE_A/B/C. Se hace un upsert por `uid=trainer-goal-<id>`, así que no se duplican.
  - **Import:** las carreras RACE_A/B/C del calendario se convierten en objetivos, y se completan con el directorio de la comunidad cuando tienen `shared_event_id`.
  - Un objetivo exportado no se duplica al volver a importarlo.
- **Coach V5**: el calendario de carreras usa los objetivos antes que el perfil y que las carreras recordadas.
- **Planificador (`app/goal_planner.py`)**: es determinista. Calcula:
  - bloques base, construcción, específico, afinado y carrera hasta cada objetivo A;
  - una semana de recuperación cada 4 semanas de construcción y otra después de cada carrera;
  - el aumento de carga semanal, limitado (8 % y 40 TSS por semana);
  - las sesiones de 7 días con la potencia según el FTP;
  - el estado de forma (normal, controlada o descarga) a partir de TSB, VFC, pulso en reposo y el cansancio que indiques.
- **Ciclismo (Stage 6, `app/planning/cycling.py`)**: reglas de `docs/superpowers/specs/2026-12-18-cycling-training-rules.md`.
  - Lee distancia y desnivel del recorrido del objetivo, estima la duración de la carrera y adapta la carga de carrera, el fondo y las series al terreno.
  - FTP de trabajo: el indicado al crear el plan; si no, el del perfil, salvo que supere en más de un 8 % la evidencia reciente (eFTP de intervals.icu o mejor 20 min × 0,95). En ese caso avisa y programa un test de 20 min.
  - Intensidad por potencia, pulso o sensaciones (`intensity_mode`), automática por defecto.
  - Afinado del bloque doble: con 3 o más semanas entre las dos carreras A, la semana antes de la segunda es de afinado.
  - La sync del Mac guarda `best_20min_power` (Garmin `maxAvgPower_1200`) en cada actividad.
- **Running (Stage 5, `app/planning/running.py`)**: reglas de `docs/superpowers/specs/2026-12-19-running-training-rules.md`.
  - Nada fijo por persona: ritmos, tiempos y volúmenes salen de los datos de quien crea el plan.
  - Ritmo umbral de trabajo: el indicado al crear el plan; si no, el del perfil (o el umbral de lactato de Garmin), salvo que difiera más de un 5 % de la evidencia (predicciones de Garmin o resultados de carreras propias). Un entreno nunca corrige el perfil: sin otra fuente es solo una estimación.
  - Zonas por ritmo, pulso o sensaciones (`intensity_mode` `pace`, `hr`, `rpe`); ritmos de carrera desde la meta o la predicción (Riegel), con aviso si la meta es ambiciosa.
  - Plantillas por distancia (5K, 10K, media, maratón, trail) y fase; fondo desde el más largo de 8 semanas, +10 min por semana, techo por distancia y como mucho el 30–35 % del tiempo semanal; el tiempo corriendo sube como mucho un 10 % sobre las últimas 4 semanas.
  - Afinado y días sin calidad según la distancia; descanso de carrera después de la prueba.
  - Prueba de calibración (30 min, 5 km o 30 min de conversación) cuando faltan datos, son viejos o no cuadran: `calibration` `first` o `provisional`. `GET /api/web/goals/calibration` calcula el resultado cuando se sincroniza la carrera; la web lo guarda en el perfil solo si el atleta confirma.
  - Dolor (`pain_reported`, motivo de ajuste `pain`): las carreras pasan a bici o elíptica suave 7 días. Límites: `run_limits` (`max_run_days`, `max_long_min`).
  - En un plan de bici, las carreras secundarias llevan ritmo, una con rectas, nunca el día antes del fondo o de una carrera.
- **Ajustes**: `/api/web/goals/plan/adjust` propone (antes y después) y solo aplica con `confirm: true`. El plan anterior queda en el historial.

## Endpoints
| Ruta | Uso |
| --- | --- |
| `GET/POST /api/web/events` | Buscar y crear eventos |
| `GET/POST /api/web/goals`, `PATCH /api/web/goals/{id}` | Objetivos |
| `GET /api/web/goals/calibration` | Estado y resultado de la prueba de calibración (no guarda nada) |
| `POST /api/web/goals/plan/preview` | Propuesta de plan, sin guardar |
| `POST /api/web/goals/plan` (`confirm: true`) | Guardar como plan activo |
| `POST /api/web/goals/plan/adjust` | Proponer un ajuste o aplicarlo (`confirm: true`) |
| `GET /goals`, `GET /goals/intervals-exports`, `POST /goals/{id}/intervals-export`, `POST /goals/import-intervals` | Sync del Mac (`X-Sync-Secret`) |

## Despliegue
1. **Migración:** aplicar `apps/bot/migrations/20261217_create_events_and_goals.sql` en la base. Solo añade tablas y se puede repetir. No se aplica sola al arrancar.
2. **Backend:** `GOALS_ENABLED=true`. Mientras esté desactivado, las rutas responden 404 y la web no muestra «Objetivos».
3. **Mac:** `GOALS_SYNC_ENABLED=1` en `runtime.env`, junto con `INTERVALS_ICU_API_KEY`, que ya está.

## Evaluación con datos reales (solo lectura)
```
cd apps/bot && INTERVALS_ICU_API_KEY=... python -m scripts.preview_goal_plan \
  --goal "Castellón Gravel Race|2027-02-21|gravel|A" --goal "Millars UCI Gran Fondo|2027-03-14|cycling|A" --ftp 281
```
