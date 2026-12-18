# Exportar entrenos de ciclismo y rodillo / exterior

Módulo: `apps/bot/app/planning/workouts.py`. Determinista, sin migración.

- Cada sesión de ciclismo del plan (menos la carrera) se convierte en pasos estructurados en % del FTP
  (calentamiento, bloque principal según el título, relleno en zona 2 y vuelta a la calma).
- Ficheros: ZWO (Zwift, MyWhoosh, intervals.icu), FIT de entreno (Garmin) y MRC (intervals.icu y apps ERG).
  `GET /api/web/training-plan/{plan}/sessions/{id}/workout.{zwo|fit|mrc}?environment=outdoor|indoor`.
- Rodillo o exterior: `PATCH .../sessions/{id}/environment`. Las dos versiones tienen la misma carga
  estimada. En rodillo el tiempo suave es un 20 % más corto (fuera, ~20 % del tiempo no se pedalea) y el
  bloque de series no cambia; el test de FTP dura lo mismo. Más de 3 h en rodillo genera un aviso.
- Una salida en rodillo (`virtual_ride`, `indoor_cycling`) o en exterior cuenta para la misma sesión.
- La web dibuja el perfil del entreno (altura = % FTP, color por zona) y ofrece las descargas.

## Envío al calendario de intervals.icu

- La sync del Mac (`apps/sync-local/garmin_sync/workouts_sync.py`, flag `WORKOUTS_SYNC_ENABLED`) pide al
  backend `GET /training-plan/intervals-workouts` y escribe en intervals.icu con
  `POST /athlete/0/events/bulk?upsert=true` (categoría WORKOUT, `external_id = trainer-session-<id>`, ZWO en
  `file_contents_base64`; `Ride` en exterior y `VirtualRide` en rodillo). intervals.icu lo envía a Garmin
  Connect y Zwift si están conectados.
- Ventana: sesiones de ciclismo pendientes del plan activo de hoy a 14 días. Solo se reenvía lo que cambia
  (hash del evento guardado en la sesión).
- Se borran (`PUT /events/bulk-delete`) las sesiones enviadas que se omiten o dejan de estar en el plan
  activo, de hoy en adelante. Las pasadas y completadas no se tocan.
- La sync informa con `POST /training-plan/intervals-workouts` y el backend guarda `intervals_event_id`.
