# Servidor del Mac: especificación y plan de migración a un servicio 24 h

_trAIner / garmin-coach · 18 de diciembre de 2026 · referencia de código: `main` en `9482354`_

## 1. Resumen

Hoy trAIner tiene dos mitades:

- **En la nube (Railway, 24 h):** backend FastAPI (`apps/bot`), web Vue (`apps/web`), bot de Telegram (webhook) y la base de datos Postgres 18.
- **En el Mac de Carlos (solo cuando está encendido, despierto y con red):** la sincronización de datos (Garmin, Zepp, Strava, intervals.icu), el cálculo de carga propia, el envío de entrenos al calendario de intervals.icu, la sincronización de objetivos y **el coach** (Coach V5 con Ollama local, modelo `garmin-coach:9b`), más la voz de Telegram (Whisper + Piper).

Si el Mac se apaga, se duerme o se queda sin red: no hay sincronización, las preguntas al coach se quedan en «pensando…» y los audios de Telegram no se contestan. Eso es lo que hay que resolver.

**Recomendación:** migrar en dos fases. Primero llevar a Railway todo lo que no necesita GPU ni la IP de casa (es la mayor parte y cuesta poco). Después decidir dónde corre el modelo: la opción más barata y coherente con la decisión de «solo Ollama local, sin API de pago» es **una máquina pequeña siempre encendida en casa** (p. ej. un Mac mini M4) que haga solo de «nodo de IA»; la alternativa en la nube es una **GPU serverless que se paga por segundo**. Un servidor con GPU dedicada (~232 €/mes) no compensa con el volumen actual.

## 2. Qué corre hoy en el Mac

### 2.1 Ubicación y arranque

| Elemento | Valor |
|---|---|
| Código en ejecución | `/Users/lloren27/Projects/garmin-coach-runtime` (copia de ficheros de `main`, **no es un repo git**). ~371 MB, de los que 362 MB son el `.venv` |
| Configuración | `~/Library/Application Support/Garmin Coach/runtime-operativo/runtime.env` (enlazado como `.env` del runtime) |
| Python | venv en `apps/sync-local/.venv` (Homebrew `python3.13`) |
| Planificador | 3 LaunchAgents de launchd |
| Logs | `~/Library/Logs/` |
| Locks | `~/Library/Application Support/Garmin Coach/sync.lock` y `ai-worker.lock` |
| Actualización | rsync desde `git archive` de `main`, conservando `.env`, `data`, `.venv` y los 3 scripts adaptados (`run_sync.sh`, `run_requested_sync.sh`, `run_ai_worker.sh`). Copias de seguridad `garmin-coach-runtime.bak-AAAAMMDD-*` |

### 2.2 Los tres procesos programados

| LaunchAgent | Script | Cuándo | Qué hace |
|---|---|---|---|
| `com.lloren27.garmin-coach.sync` | `run_sync.sh` → `python -m garmin_sync.sync` | Al arrancar, cada 4 h y a las 8:20, 8:50, 18:30, 21:15 y 21:45 (Europe/Madrid). Límite de 15 min | Sincronización completa (ver 2.3) |
| `com.lloren27.garmin-coach.sync-watch` | `run_requested_sync.sh` → `python -m garmin_sync.requested_sync` | Cada 5 min (ThrottleInterval 300 s) | Mira si la web o Telegram (`/sync`) pidieron una sincronización (`GET /sync/request`) y la ejecuta |
| `com.lloren27.garmin-coach.ai-worker` | `run_ai_worker.sh` → `python -m garmin_sync.ai_worker` | Cada 60 s | Recoge hasta 3 trabajos de IA del backend (`/ai/jobs/...`), los resuelve con Ollama y devuelve la respuesta |

**Punto clave para migrar:** todo funciona «hacia fuera». El Mac **no recibe conexiones**: consulta al backend de Railway y le envía resultados con `SYNC_SECRET`. No hay puertos abiertos ni túneles, así que cualquier sitio con salida a Internet puede sustituir al Mac.

### 2.3 Qué hace la sincronización

- **Garmin Connect** con `garminconnect` (login con tokens en `~/.garminconnect`, variable `GARMINTOKENS`): actividades, bienestar, mejor potencia de 20 min (`maxAvgPower_1200`).
- **Zepp** (Amazfit Helio Strap): bienestar y actividades (`ZEPP_TOKEN`, `ZEPP_USER_ID`).
- **Strava** (reloj Nothing/CMF): actividades vía OAuth (token guardado en fichero, `STRAVA_CLIENT_ID/SECRET`).
- **intervals.icu**: actividades, bienestar con VFC, CTL/ATL (`INTERVALS_ICU_API_KEY`).
- **Carga propia** (`training_load.py`): TSS por potencia/pulso, CTL/ATL/TSB, proveedor `trainer`.
- **Objetivos** (`goals_sync.py`, flag `GOALS_SYNC_ENABLED=1`).
- **Entrenos a intervals.icu** (`workouts_sync.py`, flag `WORKOUTS_SYNC_ENABLED=1`): sube las sesiones de ciclismo de los próximos 14 días y borra las caducadas.
- Fusiona todo y lo envía al backend (`POST /sync`).

### 2.4 Qué hace el worker de IA

- **Coach V5** (`COACH_V5_ENABLED=true`): analítica en Python + Ollama redacta la conclusión. También consulta Garmin en vivo para detalles y vueltas (`COACH_V5_GARMIN_DETAILS_ENABLED=1`), y lee el plan activo.
- **Ollama nativo** en `http://127.0.0.1:11434`, modelo `garmin-coach:9b` (Qwen 3.5 9.2B Q4_K_M, ~6 GB). Parámetros: `OLLAMA_NUM_CTX` 32768 por defecto, `num_predict` 900 (1400 en planes), timeout 600 s.
- **Voz de Telegram:** descarga el audio, lo transcribe con faster-whisper, responde y sintetiza con Piper (`TELEGRAM_BOT_TOKEN`, voces en `~/Library/Application Support/Garmin Coach/voice`).
- **Pruebas de esfuerzo** subidas por Telegram (PDF/DOCX, `lab_tests.py`).
- Latencia medida en el Mac (evaluación V4.1, máquina compartida): p50 ~10–17 s, máximo ~35 s por respuesta. La latencia real de producción de V5 no está medida.

### 2.5 Estado y secretos que viven en el Mac

| Dato | Dónde | Sensibilidad |
|---|---|---|
| Tokens de Garmin | `~/.garminconnect` | Alta: dan acceso a la cuenta Garmin |
| Token de Strava | fichero del `StravaTokenStore` | Alta |
| `runtime.env` | Application Support | Alta: `SYNC_SECRET`, `TELEGRAM_BOT_TOKEN`, `INTERVALS_ICU_API_KEY`, `ZEPP_TOKEN`, `STRAVA_CLIENT_SECRET` |
| Carreras del coach | `races.json` en Application Support | Baja |
| Modelo Ollama | `~/.ollama` | Ninguna, pero hay que llevar el Modelfile de `garmin-coach:9b` |
| Copias de la BD | `~/Library/Application Support/Garmin Coach/backups/` | Alta (datos personales) |

### 2.6 Restos que no forman parte del servidor

- Docker: stack `garmin-coach-v41-dev` (entorno de pruebas V4.1, sin uso) y contenedor `garmin-coach-wattwise` (parado, ya no se usa). No se migran.

## 3. Requisitos del servicio 24 h

1. **Disponible siempre:** sincronizaciones programadas y peticiones de la web atendidas sin depender del Mac personal.
2. **Coach con latencia aceptable:** objetivo p95 < 60 s desde que se pregunta hasta que llega la respuesta (hoy el límite de diseño es 150 s).
3. **Coste controlado y previsible** (requisito duro): nada que pueda dispararse con más usuarios sin un tope.
4. **Solo Ollama / modelo propio** (decisión del 17-12-2026), manteniendo la interfaz del modelo intercambiable.
5. **Seguridad:** secretos fuera del código, tokens de terceros cifrados, sin puertos expuestos innecesarios.
6. **Multiusuario a futuro:** hoy los tokens de Garmin/Zepp/Strava son de una sola persona; el diseño no debe impedir guardar credenciales por usuario.
7. **Actualizar sin rsync manual:** desplegar desde git como ya hace Railway con `main`.

## 4. Riesgos que condicionan la migración

### 4.1 Garmin bloquea IPs de centros de datos (riesgo alto)

Desde el 4-12-2026 hay informes de que Garmin rechaza la obtención de tokens desde IPs de nube y VPN (OVH, Azure, AWS, Render…) y solo funciona desde conexiones residenciales ([foro de Garmin](https://forums.garmin.com/developer/fit-sdk/f/discussion/449469/personal-api-token-endpoint-returns-http-500-empty-body-depending-on-the-client-ip-address-since-dec-4-2026)). También hay quejas de bloqueos 429 de 48 h y de huella TLS contra clientes no oficiales ([foro](https://forums.garmin.com/developer/fit-sdk/f/discussion/435087/persistent-429-on-api-login-account-blocked-for-48-hours), [foro](https://forums.garmin.com/apps-software/mobile-apps-web/f/garmin-connect-web/433892/tls-fingerprinting-blocks-third-party-clients/2031296)). Que `requirements.txt` ya incluya `curl_cffi` (suplantación de huella de navegador) indica lo frágil que es.

**Consecuencia:** mover `garminconnect` tal cual a Railway o a un VPS probablemente falle o ponga en riesgo la cuenta.
**Mitigación:** usar **intervals.icu como vía principal para los datos de Garmin**. Garmin sincroniza con intervals.icu de forma oficial, y la capa de proveedores (`provider_registry`) ya permite priorizarlo. Lo que solo da Garmin (vueltas en vivo, `maxAvgPower_1200`) se recupera desde intervals.icu (que expone intervalos/vueltas y curvas de potencia) o se deja como extra opcional en un nodo con IP residencial.

### 4.2 Strava

intervals.icu no devuelve actividades que le llegan desde Strava, y a Carlos le preocupa que Strava prohíba el análisis con IA. Strava es OAuth normal y funciona desde la nube, pero conviene seguir reduciendo la dependencia (datos del reloj Nothing/CMF directos a intervals.icu si es posible).

### 4.3 El modelo necesita GPU o Apple Silicon

Un modelo de 9B en CPU de servidor es lento: con contextos de 8–32 k tokens, solo procesar la entrada puede llevar minutos. **Estimación sin medir**; antes de descartar o elegir una CPU hay que probarlo (fase 0).

### 4.4 Subida de precios de Hetzner

Hetzner subió precios en abril y de nuevo el 15-06-2026 por la crisis de memoria ([tabla oficial](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/)). Los precios de servidores pueden seguir moviéndose.

## 5. Opciones de destino

### 5.1 Parte sin IA (sincronización, carga, objetivos, entrenos)

| Opción | Coste aprox. | Pros | Contras |
|---|---|---|---|
| **A. Railway, servicio worker/cron en el proyecto actual** (recomendada) | Pocos €/mes de uso dentro del plan actual | Ya se usa, despliegue automático desde `main`, red privada con el backend y Postgres, variables cifradas | IP de centro de datos (Garmin, ver 4.1) |
| B. VPS Hetzner CAX21 (4 vCPU ARM, 8 GB) | 10,49 €/mes + IVA | Barato, control total | Otra máquina que mantener, mismas limitaciones de IP |
| C. Seguir en un nodo de casa | 0 € extra | IP residencial para Garmin | Depende de la casa (luz, red) |
| D. PS4 Slim con Linux + Docker en casa (ver 5.3) | 0 € de hardware + luz | IP residencial para Garmin, reutiliza una consola que ya tienes | Depende de que salga un cargador de Linux para 14.04 y no arranca sola tras un corte |

### 5.2 Parte de IA (Ollama + voz)

| Opción | Coste aprox. | Latencia | Encaja con «solo Ollama» | Comentario |
|---|---|---|---|---|
| **1. Nodo dedicado en casa (Mac mini M4 16 GB/512 GB)** | ~969 € una vez ([Xataka](https://www.xataka.com/ordenadores/apple-se-carga-mac-mini-256gb-plena-crisis-ram-su-ordenador-barato-era-chollo-demasiado-bueno-para-durar)) + luz (~5–10 W en reposo) | Igual o mejor que hoy | Sí | El Mac personal queda libre. IP residencial: puede seguir con `garminconnect`. Un SAI pequeño evita cortes. 16 GB van justos con 32 k de contexto; 24 GB si se quiere margen |
| **2. GPU serverless (RunPod u otro), pago por segundo** | 24 GB (L4/A5000/3090): 0,75 $/h; 16 GB: 0,58 $/h ([RunPod](https://www.runpod.io/serverless/gpu-pricing)). Con ~30 s por respuesta, menos de 1 céntimo por pregunta | 10–30 s en caliente; **arranque en frío** de 30–90 s cuando lleva rato parado | Sí (mismo modelo en Ollama/vLLM) | Se paga el tiempo de carga del modelo en frío y el tiempo ocioso hasta que se apaga ([docs](https://docs.runpod.io/serverless/pricing)). Hay que poner tope mensual de gasto |
| 3. Servidor GPU dedicado (Hetzner GEX44, RTX 4000 Ada 20 GB) | 232,30 €/mes + 114 € alta | Muy buena | Sí | Solo compensa con muchos usuarios |
| 4. VPS solo CPU (Hetzner CAX41, 16 vCPU, 32 GB) | 40,99 €/mes | Probablemente de minutos (sin medir) | Sí | Solo si la prueba de la fase 0 da tiempos aceptables, p. ej. con un modelo más pequeño |
| 5. API de pago (Haiku, etc.) | Por token | Baja | **No** | Descartada por la decisión del 17-12; se cita solo como referencia porque la interfaz sigue siendo intercambiable |
| 6. PS4 Slim con Linux | 0 € | Minutos por respuesta, si cabe (estimación) | En teoría | No recomendable para el coach (ver 5.3) |

### 5.3 Alternativa: PS4 Slim como servidor de casa (Linux + Docker)

**Situación:** la PS4 Slim está en el firmware 14.04 y Carlos espera a que se pueda instalar Linux.

**Estado del jailbreak (diciembre de 2026):** las fuentes no coinciden.
- La tabla de ConsoleMods ya pone 14.04 como el firmware más alto con exploits, uno de navegador (userland) y otro de kernel, y dice que 14.05 no tiene ninguno ([ConsoleMods](https://consolemods.org/wiki/PS4:Exploit_Chart)).
- En el repositorio de GoldHEN, un usuario (no un mantenedor) decía el 5 de diciembre que 14.04 aún no tenía una cadena de exploits pública y que GoldHEN no se podía portar todavía ([GoldHEN #441](https://github.com/GoldHEN/GoldHEN/issues/441)).

Aunque el exploit exista, eso no basta para arrancar Linux. Los cargadores de Linux para PS4 se adaptan a cada versión de firmware, y no he encontrado ninguno confirmado para 14.04.
**Importante: no actualizar la consola.** Pasar a 14.05 cerraría la puerta.

**Hardware (PS4 Slim):** CPU AMD Jaguar de 8 núcleos a 1,6 GHz (x86-64, con AVX pero sin AVX2), GPU AMD GCN integrada, 8 GB de GDDR5 compartidos entre CPU y GPU y disco de 500 GB o 1 TB. Con Linux se reservan de 1 a 3 GB de esos 8 para la GPU ([guía PS4 Linux](https://flyingphantom.github.io/ps4-linux-tutorial/legacy.html)), así que al sistema le quedan unos 5–7 GB.

**Software:** hay kernels mantenidos (5.x y 6.15) y distros actuales como Fedora 42, Debian Trixie/Forky o CachyOS, según el southbridge de la placa (Aeolia, Belize o Baikal; las Slim suelen llevar Belize o Baikal) ([guía PS4 Linux](https://flyingphantom.github.io/ps4-linux-tutorial/files.html)). Al ser x86-64, valen las imágenes Docker `amd64` normales. Falta comprobar que el kernel de PS4 trae lo que Docker necesita (cgroups, overlayfs). Se mira con `docker info` o con el script `check-config.sh` de Docker.

**Para la sincronización: sí encaja.**
- Es poco trabajo para la CPU: unas llamadas HTTP cada pocos minutos, cálculos de carga y un `POST /sync`. Python y el `.venv` actual (sin Whisper ni Piper) caben con holgura en 5 GB.
- **Ventaja clave:** está en casa, con IP residencial. Puede seguir usando `garminconnect` directo (vueltas, potencia de 20 min, detalles en vivo) sin el bloqueo de Garmin a las IPs de nube del punto 4.1. Es la diferencia principal frente a Railway.
- Al ser todo «hacia fuera» (punto 2.2), no hay que abrir puertos en el router.

**Para el coach (Ollama 9B): no sirve.** He comprobado lo que dijo el coordinador y se sostiene, con matices:
- **GPU:** ROCm, la vía de Ollama para GPUs AMD, no soporta una GCN tan antigua. El backend Vulkan de llama.cpp/Ollama podría usarla en teoría con los drivers Mesa, pero la propia guía de Linux para PS4 dice que la GPU no funciona del todo. No cuento con ella.
- **Memoria:** `garmin-coach:9b` (Q4_K_M) ocupa unos 6 GB solo de pesos. Con 5–7 GB libres y el contexto de 8–32 k tokens que usa V5, no cabe o va al límite con swap.
- **CPU:** generar texto depende sobre todo del ancho de banda de memoria, y la GDDR5 de la PS4 es rápida. Pero procesar la entrada (miles de tokens por pregunta) depende del cálculo, y 8 núcleos Jaguar a 1,6 GHz sin AVX2 son muy lentos para eso. **Estimación sin medir:** varios minutos por respuesta con 9B. Un modelo de 3–4B cabría, pero seguiría siendo lento y con peor calidad que el actual.

**Riesgos de fiabilidad para un servicio 24 h:**
- Por lo que describen las guías, Linux se carga con un payload después del jailbreak, que se lanza desde la propia consola. Tras un corte de luz o un reinicio, la PS4 arranca en su sistema normal y hay que volver a lanzar el exploit a mano. Así no es un servicio 24 h sin intervención: hace falta un SAI y comprobar si hay un método de arranque persistente para tu modelo.
- Los exploits de navegador no siempre funcionan a la primera.
- Consumo: bastante mayor que un Mac mini (estimación de 30–60 W en reposo con Linux, unos 4–7 €/mes de luz). Conviene medirlo con un enchufe medidor.
- Comunidad pequeña: menos soporte si falla un kernel o una actualización de la distro.

**Cómo encaja en el plan:**
- **Variante PS4 de la fase 1:** el `sync-worker` corre en la PS4 en vez de en Railway, con la misma imagen Docker (es la misma en los dos sitios). Railway queda como respaldo: si la PS4 deja de dar señales de vida, se activa el servicio de Railway con intervals.icu como fuente de Garmin.
- **El coach no va en la PS4.** Sigue en el Mac o en la opción de la fase 2 que se elija (Mac mini o GPU serverless).
- Mientras no haya Linux para 14.04, se hace la fase 1 en Railway (o se deja en el Mac). Cuando haya Linux, se mueve el contenedor a la PS4 si se quiere el acceso directo a Garmin.

## 6. Arquitectura propuesta

```text
Garmin ──(oficial)──► intervals.icu ◄── Zepp / Strava
                          │
                          ▼
        ┌───────────── Railway ─────────────┐
        │ backend FastAPI + web + Telegram   │
        │ Postgres 18                        │
        │ NUEVO: servicio "sync-worker"      │  ← sync, carga, objetivos,
        │   (cron + sync bajo petición)      │    entrenos a intervals
        └──────────────▲─────────────────────┘
                       │ HTTPS (sondeo /ai/jobs, SYNC_SECRET)
        ┌──────────────┴──────────────┐
        │ Nodo de IA                  │  ← Mac mini en casa (opción 1)
        │ ai_worker + Ollama + voz    │     o GPU serverless (opción 2)
        │ (+ Garmin directo opcional) │
        └─────────────────────────────┘
```

El worker de IA sigue sondeando el backend como hoy, así que el cambio de opción 1 a opción 2 (o al revés) no toca el backend.

## 7. Plan de migración

### Fase 0 · Medir y preparar (1–2 días)

- [ ] Medir en el Mac: hardware (`sysctl hw.memsize`, chip), `ollama show garmin-coach:9b --modelfile` (guardar el Modelfile en el repo), tiempo real de V5 por pregunta y tokens de contexto medios.
- [ ] Inventario de variables de `runtime.env` (solo nombres) y cuáles son por usuario.
- [ ] Probar desde una IP de nube (p. ej. un contenedor de Railway de prueba) si el login con los tokens de Garmin funciona. **No** forzar reintentos para no provocar un bloqueo de 48 h.
- [ ] Comprobar qué datos de Garmin no llegan vía intervals.icu (vueltas, potencia de 20 min, bienestar) y si hay equivalente.

### Fase 1 · Sincronización a Railway (2–4 días)

- [ ] Empaquetar `apps/sync-local` en una imagen (Dockerfile propio, sin Whisper/Piper) y crear el servicio `sync-worker` en el proyecto Garmin-coach de Railway.
- [ ] Reproducir la programación de launchd con un bucle o cron (`TZ=Europe/Madrid`, mismos horarios) y la comprobación de `/sync/request` cada 1–5 min. Sustituir los locks de directorio por un lock en Postgres o en el backend.
- [ ] Mover secretos a variables de Railway. Guardar el token de Strava (y los de Garmin, si se usan) en la BD cifrados, no en ficheros, preparando el multiusuario.
- [ ] Orden de proveedores en la nube: `ACTIVITY_PROVIDERS`/`WELLNESS_PROVIDERS` con intervals.icu primero; Garmin directo desactivado en la nube.
- [ ] Periodo en paralelo de 3–7 días: nube en modo «solo lectura» (sin `POST /sync`) comparando resultados con el Mac; después activar la nube y desactivar el LaunchAgent `sync` y `sync-watch` del Mac (`launchctl bootout`), sin borrarlos.
- [ ] Alertas: aviso por Telegram si una sincronización falla o lleva más de X horas sin datos.

### Fase 2 · Nodo de IA (según opción elegida)

**Opción 1, Mac mini en casa (recomendada hoy):**
- [ ] Instalar Ollama + modelo desde el Modelfile, Python 3.13, venv y voces de Piper.
- [ ] Desplegar desde git (clon + `git pull` de una etiqueta), no por rsync; script de actualización con copia de seguridad.
- [ ] Solo el LaunchAgent `ai-worker` (y opcionalmente un sync de Garmin directo con IP residencial). Ajustes de energía: no dormir, arrancar tras corte de luz, inicio de sesión automático.
- [ ] Monitorización: «latido» del worker al backend; la web muestra «coach no disponible» en vez de «pensando…» infinito si el nodo no responde en N minutos.

**Opción 2, GPU serverless:**
- [ ] Imagen con Ollama (o vLLM) y el modelo ya incluido para acortar el arranque en frío.
- [ ] Adaptar el worker: en vez de sondear desde la GPU, el `sync-worker` de Railway hace las partes de Python y llama al endpoint serverless solo para generar el texto (la llamada a Ollama ya está aislada en `ai_worker.py`).
- [ ] Tope de gasto mensual, cuota por usuario y tiempo ocioso corto. Whisper/Piper pueden ir en CPU en Railway.

### Fase 3 · Retirar el Mac (1 día)

- [ ] Con 1–2 semanas estables: desactivar el LaunchAgent `ai-worker` del Mac, archivar `garmin-coach-runtime` y las copias `.bak-*`.
- [ ] Borrar del Mac los secretos que ya no hagan falta (con confirmación) y revocar/rotar `SYNC_SECRET`.
- [ ] Limpiar Docker (stack v41-dev y contenedor wattwise) si Carlos lo aprueba.
- [ ] Actualizar `docs/architecture.md` y el README.

### Vuelta atrás

En cada fase el Mac conserva su runtime y sus LaunchAgents desactivados (no borrados). Volver atrás es `launchctl bootstrap` de los agentes y desactivar el servicio en Railway. Como todo pasa por el backend, no hay migración de datos que deshacer.

## 8. Costes estimados (mensuales, sin IVA)

| Escenario | Nube | Casa | Total aprox. |
|---|---|---|---|
| Hoy | Railway actual | Mac personal encendido | Railway actual |
| **Fase 1 + Mac mini** | Railway + pocos € por el sync-worker | ~1–2 €/mes de luz (+969 € una vez) | Railway + ~3–5 € |
| Fase 1 + GPU serverless | Railway + sync-worker + GPU por uso (con 300 preguntas/mes a ~30 s y arranques en frío: del orden de 5–15 $) | 0 | Railway + ~10–20 € |
| Fase 1 + GPU dedicada | Railway + 232 € | 0 | Railway + ~235 € |
| Sync en PS4 + coach en Mac mini | Railway actual | Luz de la PS4 (~4–7 €, sin medir) + Mac mini (~1–2 €) | Railway + ~5–9 € (+969 € una vez) |

Las cifras de uso de GPU son estimaciones sin medir y dependen sobre todo de cuántos arranques en frío haya.

## 9. Decisiones pendientes para Carlos

1. **¿Dónde va el modelo?** Mac mini en casa (recomendado ahora: coste fijo, sin sorpresas, mantiene la IP residencial para Garmin) o GPU serverless (sin hardware en casa, pago por uso, arranques en frío).
2. **¿Se deja de usar Garmin directo** en favor de intervals.icu, aceptando perder lo que no llegue por esa vía?
3. **¿Cuándo empezar la fase 1?** Se puede hacer ya y no depende de la decisión 1.
4. **¿PS4 para la sincronización cuando haya Linux para 14.04?** Merece la pena si se quiere mantener el acceso directo a Garmin. Mientras tanto, no actualizar el firmware.

## 10. Fuentes

- Código del repositorio `lloren27/garmin-coach` (`main`, `9482354`): `scripts/install_macos_sync_agent.py`, `scripts/run_*.sh`, `apps/sync-local/garmin_sync/*`, `docs/architecture.md`, `docs/coach-v4.1.md`, `docs/coach-v41-correcciones-y-reevaluacion.md`.
- Runtime del Mac (`garmin-coach-runtime`, lectura sin cambios).
- [Hetzner, ajuste de precios (15-06-2026)](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/)
- [RunPod, precios serverless](https://www.runpod.io/serverless/gpu-pricing) y [facturación](https://docs.runpod.io/serverless/pricing)
- [Xataka, Mac mini más barato en España (mayo 2026)](https://www.xataka.com/ordenadores/apple-se-carga-mac-mini-256gb-plena-crisis-ram-su-ordenador-barato-era-chollo-demasiado-bueno-para-durar)
- PS4: [ConsoleMods, tabla de exploits](https://consolemods.org/wiki/PS4:Exploit_Chart), [GoldHEN, issue 14.04](https://github.com/GoldHEN/GoldHEN/issues/441), [guía PS4 Linux: kernels y distros](https://flyingphantom.github.io/ps4-linux-tutorial/files.html), [guía PS4 Linux: reparto de VRAM](https://flyingphantom.github.io/ps4-linux-tutorial/legacy.html)
- Foros de Garmin: [bloqueo por IP de nube](https://forums.garmin.com/developer/fit-sdk/f/discussion/449469/personal-api-token-endpoint-returns-http-500-empty-body-depending-on-the-client-ip-address-since-dec-4-2026), [429 de 48 h](https://forums.garmin.com/developer/fit-sdk/f/discussion/435087/persistent-429-on-api-login-account-blocked-for-48-hours), [huella TLS](https://forums.garmin.com/apps-software/mobile-apps-web/f/garmin-connect-web/433892/tls-fingerprinting-blocks-third-party-clients/2031296)
