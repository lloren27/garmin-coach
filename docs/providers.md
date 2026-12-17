# Proveedores de datos

El sistema no depende de un dispositivo. Cada proveedor declara qué ofrece y el usuario elige
cuáles tiene y en qué orden (`garmin_sync/provider_registry.py`).

| Proveedor | Actividades | Bienestar | Vueltas / potencia segundo a segundo |
|---|---|---|---|
| Garmin Connect | sí | sueño, pulso en reposo, pasos, VO2max | sí |
| Zepp (Amazfit) | sí | sueño, pulso en reposo, pasos, estrés, ATL/CTL/TSB, TRIMP | no |
| intervals.icu | sí | sueño (duración y nota), pulso en reposo, VFC, pasos, ATL/CTL/TSB | sí (API) |
| Strava | resumen | no | no |

## Orden de prioridad

- `ACTIVITY_PROVIDERS`: cuando dos proveedores tienen la misma sesión, se queda la del primero y las
  demás se guardan en `source_records`.
- `WELLNESS_PROVIDERS`: para cada métrica se usa el primer proveedor de la lista que la ofrezca con un
  valor válido. ATL/CTL/TSB solo se aceptan de Zepp e intervals.icu.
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
