# Proveedores de datos

El sistema no depende de un dispositivo. Cada proveedor declara qué ofrece y el usuario elige
cuáles tiene y en qué orden (`garmin_sync/provider_registry.py`).

| Proveedor | Actividades | Bienestar | Vueltas / potencia segundo a segundo |
|---|---|---|---|
| Garmin Connect | sí | sueño, pulso en reposo, pasos, VO2max | sí |
| Zepp (Amazfit) | sí | sueño, pulso en reposo, pasos, estrés, ATL/CTL/TSB, TRIMP | no |
| intervals.icu | sí, con carga en todos los deportes | sueño (duración, nota, FC dormido), pulso en reposo, VFC, pasos, ATL/CTL/TSB, VO2max | sí (API) |
| Strava | resumen | no | no |

## Orden de prioridad

- `ACTIVITY_PROVIDERS`: cuando dos proveedores tienen la misma sesión, se queda la del primero y las
  demás se guardan en `source_records`.
- `WELLNESS_PROVIDERS`: para cada métrica se usa el primer proveedor de la lista que la ofrezca con un
  valor válido.
- ATL/CTL/TSB tienen su propio orden (`LOAD_METRICS_PROVIDERS`, por defecto `intervals,zepp`): cada
  proveedor los calcula en una escala distinta (intervals.icu con todas las actividades, CTL ≈ 63 en la prueba
  real; Zepp solo con lo que ve la pulsera, CTL ≈ 5), así que no se mezclan.
- El orden por defecto reproduce el comportamiento anterior (Zepp antes que Garmin en bienestar).

Cambiar una Helio Strap por una Whoop sería añadir un `ProviderSpec` con sus métricas, un cliente con
`fetch_activities` y/o `fetch_wellness`, y ponerlo en el orden. El resto del sistema no cambia.

## intervals.icu

- Autenticación con la clave personal (usuario `API_KEY`), atleta `0` = el dueño de la clave.
- Endpoints: `/api/v1/athlete/0/activities?oldest=&newest=` y `/api/v1/athlete/0/wellness?oldest=&newest=`.
- **Las actividades que llegan a intervals.icu desde Strava no se pueden leer por la API** (restricción de
  Strava) y además no se deben analizar con IA. El proveedor las descarta y lo cuenta en
  `skipped_strava_sourced`. Para que las sesiones del reloj Nothing/CMF lleguen por intervals.icu tienen
  que entrar sin pasar por Strava (por ejemplo, subiendo el FIT o con una sincronización directa).
- El sueño de intervals.icu trae duración y nota pero no hora de inicio y fin; se marca
  `times_unavailable`.

### Prueba real (17-12-2026)

- 137 actividades en 120 días (Garmin 120, MyWhoosh 11, Zepp 6), ninguna desde Strava; carga en 135.
- Bienestar en los 30 últimos días: pulso en reposo 30, VFC 29, sueño 29, CTL/ATL/TSB 30.
- Las 119 actividades de Garmin del backend tienen pareja en intervals.icu el mismo día y deporte.
- Campos de actividad que se guardan además: `rolling_ftp`, `ftp_at_activity`, `decoupling_pct`,
  `efficiency_factor`, `lap_count`, `race`.
- `stress` de intervals.icu es una escala subjetiva distinta del estrés de Zepp/Garmin: no se usa.

