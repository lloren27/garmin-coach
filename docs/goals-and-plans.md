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
- **Ajustes**: `/api/web/goals/plan/adjust` propone (antes y después) y solo aplica con `confirm: true`. El plan anterior queda en el historial.

## Endpoints
| Ruta | Uso |
| --- | --- |
| `GET/POST /api/web/events` | Buscar y crear eventos |
| `GET/POST /api/web/goals`, `PATCH /api/web/goals/{id}` | Objetivos |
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
